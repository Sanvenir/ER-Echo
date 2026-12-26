#requires -Version 5.1
<#
.SYNOPSIS
  生成 Nexus 和 GitHub 共用的三个发布 ZIP 及校验清单。

.DESCRIPTION
  和 package_release.ps1 的区别：
    * **不含** config_eldenring.toml（那是 Mod Engine 2 的配置，覆盖会破坏别人的设置）；
    * **含** 两个启动 bat：它们带 -p（绕开 ME2 2.1.0 的 0xC0000409 启动器崩溃）和 admin 变体
      （绕开「Steam 覆盖层 × ME2 钩子」导致的 10 秒闪退）；
    * **含** `mod\script\talk` 的 ESD（赐福菜单必需，实测不挂载时注入失败），
      但不含 `config_eldenring.toml`（ME2 配置，覆盖会破坏别人的设置）；
    * 附带 THIRD-PARTY-LICENSES.txt + LICENSES\（fromsoftware-rs 的 NON-AI 许可要求随包分发）；
    * 附带 er-echo\install\（配置片段 + 安装说明）；
    * 另外打一个可选的 root 菜单 ESD fallback 包。

.PARAMETER Version
  版本号，默认 0.5.0（要和 Cargo.toml / Nexus 页面一致）。

.PARAMETER SkipBuild
  不重新编译，直接用 mod\target\release\er_echo.dll。

.PARAMETER OutDir
  输出目录，默认 dist\nexus\<Version>。

.PARAMETER LocalOnly
  本地验收包使用单独的暂存目录和输出目录，不更新仓库的发版校验清单。
#>
[CmdletBinding()]
param(
    [ValidatePattern('^\d+\.\d+\.\d+$')]
    [string]$Version = '0.5.0',
    [switch]$SkipBuild,
    [string]$OutDir,
    [switch]$LocalOnly
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot          # er-echo/
. (Join-Path $PSScriptRoot 'gamedir.ps1')
$game = Get-ErEchoGameDir   # 源码已搬出游戏目录，统一走探测（见 gamedir.ps1）
if ($LocalOnly) {
    if (-not $OutDir) { $OutDir = Join-Path $repo "dist\local\$Version" }
    $stageRoot = Join-Path $repo "build\local-stage\$Version"
} else {
    if (-not $OutDir) { $OutDir = Join-Path $repo "dist\nexus\$Version" }
    $stageRoot = Join-Path $repo "build\nexus-stage\$Version"
}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$mainDir = Join-Path $stageRoot "ER-Echo-$Version"
$fallbackDir = Join-Path $stageRoot "ER-Echo-$Version-ESD-fallback"
$mainZip = Join-Path $OutDir "ER-Echo-$Version.zip"
$fallbackZip = Join-Path $OutDir "ER-Echo-$Version-ESD-fallback.zip"

function Say([string]$Text, [string]$Color = 'Gray') { Write-Host $Text -ForegroundColor $Color }

function Copy-One([string]$Source, [string]$DestDir) {
    if (-not (Test-Path -LiteralPath $Source)) { throw "缺少文件: $Source" }
    New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    Copy-Item -LiteralPath $Source -Destination $DestDir -Force
}

function Copy-Tree([string]$SourceDir, [string]$DestDir, [string[]]$Exclude = @()) {
    if (-not (Test-Path -LiteralPath $SourceDir)) { return }
    New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    foreach ($item in Get-ChildItem -LiteralPath $SourceDir -Force) {
        $skip = $false
        foreach ($pattern in $Exclude) {
            if ($item.Name -like $pattern) { $skip = $true; break }
        }
        if ($skip) { continue }
        if ($item.PSIsContainer) {
            Copy-Tree $item.FullName (Join-Path $DestDir $item.Name) $Exclude
        } else {
            Copy-Item -LiteralPath $item.FullName -Destination $DestDir -Force
        }
    }
}

function Reset-Dir([string]$Path, [string]$Root) {
    if (Test-Path -LiteralPath $Path) {
        $full = [IO.Path]::GetFullPath($Path)
        $rootFull = [IO.Path]::GetFullPath($Root).TrimEnd('\') + '\'
        if (-not $full.StartsWith($rootFull, [StringComparison]::OrdinalIgnoreCase)) {
            throw "拒绝删除不在输出目录里的路径: $full"
        }
        Remove-Item -LiteralPath $Path -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $Path | Out-Null
}

# 用 .NET 的 ZipArchive 而不是 Compress-Archive：后者在 Windows 上把条目名写成
# 反斜杠（er-echo\tools\...），部分解压工具会当成文件名而不是目录。这里统一用 /。
function Compress-Dir([string]$Dir, [string]$Zip) {
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force }
    $root = ([IO.Path]::GetFullPath($Dir)).TrimEnd('\')
    $archive = [System.IO.Compression.ZipFile]::Open($Zip, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        Get-ChildItem -LiteralPath $Dir -Recurse -File | ForEach-Object {
            $rel = $_.FullName.Substring($root.Length + 1).Replace('\', '/')
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $archive, $_.FullName, $rel,
                [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
        }
    } finally {
        $archive.Dispose()
    }
}

# ---------------------------------------------------------------- 0) 构建
$builtDll = Join-Path $repo 'mod\target\release\er_echo.dll'
if (-not $SkipBuild) {
    Say '[1/5] cargo build --release ...' 'Cyan'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repo 'mod\build.ps1') -BuildOnly
    if ($LASTEXITCODE -ne 0) { throw "构建失败（exit $LASTEXITCODE）" }
}
if (-not (Test-Path -LiteralPath $builtDll)) { throw "找不到 $builtDll" }
$dllHash = (Get-FileHash -LiteralPath $builtDll -Algorithm SHA256).Hash

# ---------------------------------------------------------------- 1) 主包
Say '[2/5] 主文件（不含游戏文件 / ME2 配置）...' 'Cyan'
Reset-Dir $mainDir $stageRoot
Copy-One $builtDll $mainDir
Copy-One (Join-Path $repo "docs\RELEASE-NOTES-$Version.md") $mainDir
# 启动器：优先用仓库里的模板（发布包可复现，不依赖作者本机游戏目录的改动）
$batMain = Join-Path $repo 'install\launchmod_eldenring.bat.template'
if (-not (Test-Path -LiteralPath $batMain)) { $batMain = Join-Path $game 'launchmod_eldenring.bat' }
$batAdmin = Join-Path $repo 'install\launchmod_eldenring_admin.bat.template'
if (-not (Test-Path -LiteralPath $batAdmin)) { $batAdmin = Join-Path $game 'launchmod_eldenring_admin.bat' }
Copy-Item -LiteralPath $batMain -Destination (Join-Path $mainDir 'launchmod_eldenring.bat') -Force
Copy-Item -LiteralPath $batAdmin -Destination (Join-Path $mainDir 'launchmod_eldenring_admin.bat') -Force
# 赐福菜单必需：ESD 要挂载到 mod/（实测不挂载时 EzState 注入失败）
Copy-One (Join-Path $repo 'ui\out_vanilla\m00_00_00_00.talkesdbnd.dcx') (Join-Path $mainDir 'mod\script\talk')
Copy-One (Join-Path $repo 'ai\096720_logic.luabnd.dcx') (Join-Path $mainDir 'mod\script')
Copy-One (Join-Path $repo 'nexus\THIRD-PARTY-LICENSES.txt') $mainDir
Copy-One (Join-Path $repo 'LICENSE') $mainDir
Copy-One (Join-Path $repo 'LICENSE-MIT') $mainDir
Copy-One (Join-Path $repo 'LICENSE-APACHE') $mainDir
Copy-One (Join-Path $repo 'install\er_echo_i18n.example.ini') $mainDir
Copy-Tree (Join-Path $repo 'install') (Join-Path $mainDir 'er-echo\install')

# 许可证全文（fromsoftware-rs 用 NON-AI 许可，要求随二进制分发）
$licDir = Join-Path $mainDir 'LICENSES'
New-Item -ItemType Directory -Force -Path $licDir | Out-Null
Copy-One (Join-Path $repo 'vendor\fromsoftware-rs-main\LICENSE-MIT-NON-AI') $licDir
Copy-One (Join-Path $repo 'vendor\fromsoftware-rs-main\LICENSE-ASL2-NON-AI') $licDir
# 安装器运行时（Qt6/PySide6/Python/OpenSSL/libffi/PyInstaller）的许可全文与 LGPL 声明；
# 手动包本身不需要它们，但两个包共用同一份 THIRD-PARTY-LICENSES.txt，放齐更省解释。
$thirdParty = Join-Path $repo 'nexus\third-party'
if (Test-Path -LiteralPath $thirdParty) {
    Copy-Item -Path (Join-Path $thirdParty '*') -Destination $licDir -Force
}

# er_echo.ini：沿用默认值，profiles 先指向内置的 Sanvenir；去掉作者存档相关注释
$iniSource = Join-Path $repo 'install\er_echo.ini.template'
if (-not (Test-Path -LiteralPath $iniSource)) { $iniSource = Join-Path $game 'er_echo.ini' }
if (-not (Test-Path -LiteralPath $iniSource)) { throw "找不到 ini 模板（$iniSource）" }
$iniText = [IO.File]::ReadAllText($iniSource)
$iniText = [regex]::Replace($iniText, '(?m)^\s*profiles\s*=.*$', 'profiles=profiles/builtin_sanvenir.json')
$iniText = ($iniText -split "`r?`n" | Where-Object { $_ -notmatch 'from_save_account|ER0000\.sl2|7656|本账号' }) -join "`r`n"
$header = @'
; ============================================================
; ER Echo (Nexus release)
; 1) 在 ME2 的 external_dlls 数组加入 "er_echo.dll"，在 mods 数组挂载随包的 mod 目录。
; 2) 用独立下载的 Setup → 手动版导入，读取存档，导出角色并确认写入本文件。无需重装。
; 3) 也可用 er-echo\tools\export_profile_from_save.py 导出，在 [clone] 的 profiles= 填写路径。
; 默认只带内置角色 Sanvenir（彩蛋 / 备用，Lv1）；profile.example.json 只是格式示例。
; ============================================================

'@
[IO.File]::WriteAllText((Join-Path $mainDir 'er_echo.ini'), ($header + $iniText), [Text.UTF8Encoding]::new($false))

New-Item -ItemType Directory -Force -Path (Join-Path $mainDir 'profiles') | Out-Null
Copy-One (Join-Path $repo 'tools\profile.example.json') (Join-Path $mainDir 'profiles')
Copy-One (Join-Path $repo 'install\profiles\builtin_sanvenir.json') (Join-Path $mainDir 'profiles')

$toolExclude = @(
    'live_*.ps1', 'restart_and_test*.ps1', 'restart_and_probe.ps1', 'restart_with_new_dll.ps1',
    '_probe_magic*.py', 'analyze_dump.py', 'profile.*.json', '_inspect_regulation.mjs',
    'package_release.ps1', 'package_nexus.ps1', 'package_payload.ps1', 'package_plugin.ps1', 'build_all.ps1', 'publish_github_release.ps1', 'verify_release.py',
    'from_save', 'from_save_account', 'mambo_obs', '__pycache__', '*.pyc',
    # 开发/自动化脚本：不随发布包分发（换 DLL、模拟按键、抓图、ESD 构建、打包脚本）。
    # 一部分是杀毒启发式的典型目标（keybd_event / 退出后替换 DLL），发布包里不需要它们；
    # 仓库里保留，docs 会注明「仅在仓库/开发环境」。
    'auto_start.ps1', 'enter_game.ps1', 'focus_game.ps1', 'press_key.ps1', 'sit_grace.ps1',
    'shot.ps1', 'swap_dll_on_exit.ps1', 'watch_state.py', 'verify_after_restart.py',
    'probe_face_memory.py', 'patch_grace_esd.py', 'pack_talk_esd.py', 'pack_command_ai.py', 'extract_game_file.py',
    'make_gui_icon.py', 'install_plugin.ps1', 'ensure_bom.py', 'build_gui_exe.ps1'
)
Copy-Tree (Join-Path $repo 'tools') (Join-Path $mainDir 'er-echo\tools') $toolExclude
Copy-One (Join-Path $repo 'tools\profile.example.json') (Join-Path $mainDir 'er-echo\tools')
Copy-Tree (Join-Path $repo 'bridge') (Join-Path $mainDir 'er-echo\bridge') @('__pycache__', '*.pyc')

New-Item -ItemType Directory -Force -Path (Join-Path $mainDir 'er-echo\docs') | Out-Null
foreach ($doc in @('INSTALL.md', 'INSTALL.en.md', 'i18n.md', 'usage.md')) {
    $src = Join-Path $repo ('docs\' + $doc)
    if (Test-Path -LiteralPath $src) { Copy-One $src (Join-Path $mainDir 'er-echo\docs') }
}

$readme = @'
ER Echo 0.5.0  (Nexus release)
================================

Summon characters from your own save files as Spirit Ash companions.
Offline only. Requires ELDEN RING 1.17.2 and Mod Engine 2.

BEFORE YOU INSTALL
  Confirm the vanilla game reaches the title screen and stays up for a minute
  WITHOUT Mod Engine 2. If it crashes without mods, this mod cannot help -
  verify the game files / repair Easy Anti-Cheat / reinstall the game first.

INSTALL
  1. Extract this folder into  ...\ELDEN RING\Game  (next to eldenring.exe).
  2. In config_eldenring.toml:
       - add "er_echo.dll" to the existing external_dlls array;
       - enable mod_loader and add the bundled mod\ folder:
         [extension.mod_loader]
         enabled = true
         loose_params = false
         mods = [ { enabled = true, name = "er-echo", path = "mod" } ]
     Keep existing entries. The mod folder provides companion AI and the grace menu.
  3. To import a character, download the full Setup ZIP separately. Open Setup, pick
     this Game folder and choose "Manual import". Load a save, export your selection
     and confirm the er_echo.ini beside the DLL. No reinstall or Python required.
     Alternatively, export from the command line with Python:
        python er-echo\tools\export_profile_from_save.py --list
        python er-echo\tools\export_profile_from_save.py --slot 2 -o profiles\slot2.json
     then set  profiles=profiles/slot2.json  under [clone] in er_echo.ini.
     The bundled profiles\builtin_sanvenir.json (Sanvenir, Lv1) already works as a spare
     companion - keep it at the end of profiles= and append your own files.
  4. Launch with launchmod_eldenring.bat (not through Steam).

手动版显示「战友（0/10）」时，可另下完整 Setup 包，选好游戏目录，直接打开「手动版导入」。
读取存档，选中角色并导出，确认写入 er_echo.dll 旁的 er_echo.ini，重新进入游戏。
导入会备份配置，保留已列出的内置队友，另存同名角色的档案。无需再点「一键配置」。
已有游戏候选但显示 0/10 时，到赐福提高队伍人数，再点「立即重新召唤」。
换武器后重召可更新武器自带战技，另装的战灰不会复制。

IF IT DOES NOT START
  * Console flashes, nothing happens; Event Viewer: modengine2_launcher.exe /
    0xC0000409 in ucrtbase.dll
      -> ME2 2.1.0's Steam path auto-detection aborted. The bundled .bat passes
         -p ".\eldenring.exe"; if you use your own .bat, add that argument.
  * Game window appears, then closes after ~10 seconds; WER: eldenring.exe /
    0xc0000005 / offset 0x1EBCEF9; dump says DLUserInputManagerImpl_win32.cpp(98)
      -> Steam in-game overlay colliding with ME2 hooks. Run
         launchmod_eldenring_admin.bat, or disable the Steam overlay
         (Steam > Settings > In Game). Cost: no Steam overlay in game.
  * Crashes even with no mods loaded -> not this mod; verify game files/reinstall.

VERIFY
  powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\doctor.ps1
  Then check er_echo.log for "er_echo attached" and "ui: message hook installed".

CONTENTS
  er_echo.dll                     the mod
  er_echo.ini                     configuration
  er_echo_i18n.example.ini        menu translation override template
  launchmod_eldenring.bat         launcher (carries the -p workaround)
  launchmod_eldenring_admin.bat   self-elevating launcher (10-second crash)
  mod\script\talk\...dcx          grace-menu ESD (must be mounted via mod_loader)
  mod\script\096720_logic.luabnd.dcx   companion commands and gesture AI
  profiles\                       your exported characters
  profiles\builtin_sanvenir.json  built-in Sanvenir (Lv1 easter egg / spare; keep it in profiles=)
  er-echo\docs\                   install (incl. section 3 troubleshooting), usage, i18n
  er-echo\tools\                  profile export, doctor, IPC client
  er-echo\bridge\                 optional LLM battle director (off by default)
  er-echo\install\                config snippet + install notes
  LICENSES\, THIRD-PARTY-LICENSES.txt

NOTES
  * Do not go online with a modded save.
  * A game update breaks the mod until it is rebuilt.
  * This folder overwrites no vanilla files; it only adds the mod\ folder the loader mounts.
    If you already have your own launchmod_eldenring.bat, back it up before extracting;
    merge the -p argument rather than losing your customisations.
'@
# 版本号只在 -Version 参数里改；README 里的标题跟着走
$readme = $readme -replace '(?m)^ER Echo \d+\.\d+\.\d+', ("ER Echo " + $Version)
[IO.File]::WriteAllText((Join-Path $mainDir 'README.txt'), $readme, [Text.UTF8Encoding]::new($false))

# ---------------------------------------------------------------- 2) 可选 ESD fallback
Say '[3/5] 可选 ESD fallback 包 ...' 'Cyan'
Reset-Dir $fallbackDir $stageRoot
Copy-One (Join-Path $repo 'ui\out_rootmenu\m00_00_00_00.talkesdbnd.dcx') (Join-Path $fallbackDir 'mod\script\talk')
Copy-One (Join-Path $repo 'ui\out_vanilla\m00_00_00_00.talkesdbnd.dcx') (Join-Path $fallbackDir 'er-echo\ui\out_vanilla')
Copy-One (Join-Path $repo 'ui\out_rootmenu\m00_00_00_00.talkesdbnd.dcx') (Join-Path $fallbackDir 'er-echo\ui\out_rootmenu')
Copy-One (Join-Path $repo 'tools\switch_menu_mode.ps1') (Join-Path $fallbackDir 'er-echo\tools')

$fbReadme = @'
ER Echo 0.5.0 - root menu ESD fallback (OPTIONAL)
=================================================

You only need this if the runtime-injected "Comrades" entry does not appear in the
Site of Grace menu. The default (nested) mode does NOT use this file.

What it does
  * replaces the talk ESD the loader mounts with a patched vanilla ESD that adds the
    five root-menu options directly (no runtime injection),
  * sets nested_menu=false in er_echo.ini.

Install (two layouts, pick yours)
  A. One-click installer (files under mods\ER-Echo\)
     1. Extract this archive into ...\ELDEN RING\Game (the er-echo\ui\... folder it
        carries is only the source for the switch script - it does not get mounted).
     2. Run:  powershell -NoProfile -ExecutionPolicy Bypass -File mods\ER-Echo\tools\switch_menu_mode.ps1 -Mode root
        It finds the game folder, copies the root-menu ESD into
        mods\ER-Echo\mod\script\talk\ and writes nested_menu=false.
     3. Restart the game.
     (Manual copy: er-echo\ui\out_rootmenu\m00_00_00_00.talkesdbnd.dcx ->
      mods\ER-Echo\mod\script\talk\, then set nested_menu=false in
      mods\ER-Echo\er_echo.ini.)

  B. Manual install (files at the game root)
     1. Extract this archive into ...\ELDEN RING\Game, merging with the main archive.
     2. Run er-echo\tools\switch_menu_mode.ps1 -Mode root (or copy
        er-echo\ui\out_rootmenu\m00_00_00_00.talkesdbnd.dcx over
        mod\script\talk\m00_00_00_00.talkesdbnd.dcx and set nested_menu=false).
     3. Restart the game.

WARNING
  * This file is a modified copy of ELDEN RING game data. Do not redistribute it.
  * It conflicts with any other mod that replaces the same talk ESD; merge instead of overwrite.
  * Switching back to the default mode: switch_menu_mode.ps1 -Mode nested
'@
$fbReadme = $fbReadme -replace '(?m)^ER Echo \d+\.\d+\.\d+', ("ER Echo " + $Version)
[IO.File]::WriteAllText((Join-Path $fallbackDir 'README.txt'), $fbReadme, [Text.UTF8Encoding]::new($false))

# ---------------------------------------------------------------- 2.5) Setup 安装器（Nexus 主文件）
$setupZip = Join-Path $OutDir "ER-Echo-Setup-$Version.zip"
$builtSetupZip = Join-Path $repo "dist\tools\ER-Echo-Setup-$Version.zip"
if (-not (Test-Path -LiteralPath $builtSetupZip -PathType Leaf)) {
    throw 'Missing Setup ZIP. Run tools\build_gui_exe.ps1 first.'
}
$setupExe = Get-Item -LiteralPath (Join-Path $repo 'dist\tools\ER-Echo-Setup\ER-Echo-Setup.exe')
if ($setupExe.VersionInfo.ProductVersion -ne $Version) {
    throw 'Setup version mismatch. Rebuild the installer.'
}
Copy-Item -LiteralPath $builtSetupZip -Destination $setupZip -Force

# ---------------------------------------------------------------- 3) 收尾：BOM + 脱敏
Say '[4/5] 规范化脚本编码 / 脱敏 ...' 'Cyan'
foreach ($stageDir in @($mainDir, $fallbackDir)) {
    Get-ChildItem -Path $stageDir -Recurse -Filter *.ps1 -ErrorAction SilentlyContinue | ForEach-Object {
        $bytes = [IO.File]::ReadAllBytes($_.FullName)
        if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) { return }
        $text = [IO.File]::ReadAllText($_.FullName, [Text.UTF8Encoding]::new($false))
        if ($text -match '[^\x00-\x7F]') {
            [IO.File]::WriteAllText($_.FullName, $text, [Text.UTF8Encoding]::new($true))
        }
    }
    $textExt = @('.md', '.json', '.ini', '.py', '.toml', '.txt', '.bat')
    Get-ChildItem -Path $stageDir -Recurse -File | Where-Object { $textExt -contains $_.Extension } | ForEach-Object {
        $text = [IO.File]::ReadAllText($_.FullName)
        if ($text -match '\b7656\d{13}\b') {
            [IO.File]::WriteAllText($_.FullName, ($text -replace '\b7656\d{13}\b', '<SteamID>'), [Text.UTF8Encoding]::new($false))
        }
    }
}

# ---------------------------------------------------------------- 4) 打包
Say '[5/5] 压缩 ...' 'Cyan'
foreach ($pair in @(@($mainDir, $mainZip), @($fallbackDir, $fallbackZip))) {
    $dir = $pair[0]; $zip = $pair[1]
    Compress-Dir $dir $zip
    $mb = [Math]::Round((Get-Item -LiteralPath $zip).Length / 1MB, 2)
    Say ("[ok] {0} ({1} MB)" -f $zip, $mb) 'Green'
}

& python (Join-Path $PSScriptRoot 'verify_release.py') $OutDir $Version
if ($LASTEXITCODE -ne 0) { throw 'Release ZIP verification failed.' }

$mainFiles = @(Get-ChildItem -LiteralPath $mainDir -Recurse -File).Count
Say ''
Say ("主包(手动): {0}  ({1} 个文件)" -f $mainDir, $mainFiles)
Say ("可选包: {0}" -f $fallbackDir)
if (Test-Path -LiteralPath $setupZip) { Say ("安装器(主文件): {0}" -f $setupZip) }
Say ("DLL SHA256: {0}" -f $dllHash)

# ---------------------------------------------------------------- 5) 校验清单
# 让发布材料能对上「实际传上去的那个文件」：把三个 zip 的 SHA256 / 大小写成文本，
# 发布目录保留本版本的清单，仓库中的副本便于在源码页上核对。
$sumFile = Join-Path $OutDir 'release-checksums.txt'
$lines = @()
$label = if ($LocalOnly) { 'local verification build' } else { 'Nexus release artifacts' }
$lines += ("ER Echo " + $Version + " - " + $label)
$lines += ("generated " + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'))
$lines += ''
$lines += ("er_echo.dll  {0} bytes  SHA256 {1}" -f (Get-Item -LiteralPath $builtDll).Length, $dllHash)
$lines += ''
foreach ($z in @($setupZip, $mainZip, $fallbackZip)) {
    $h = (Get-FileHash -LiteralPath $z -Algorithm SHA256).Hash
    $len = (Get-Item -LiteralPath $z).Length
    $lines += ("{0}  {1} bytes  SHA256 {2}" -f (Split-Path -Leaf $z), $len, $h)
}
[IO.File]::WriteAllText($sumFile, (($lines -join "`r`n") + "`r`n"), [Text.UTF8Encoding]::new($false))
Say ("[ok] 校验清单: {0}" -f $sumFile) 'Green'
if ($LocalOnly) { exit 0 }
Copy-Item -LiteralPath $sumFile -Destination (Join-Path $repo 'nexus\release-checksums.txt') -Force

Say '下一步：按 nexus\checklist.md 上传；游戏内素材见 nexus\shotlist.md。'
exit 0
