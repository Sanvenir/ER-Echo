#requires -Version 5.1
<#
.SYNOPSIS
  Build the ER Echo installer + profile exporter (PySide6/Qt6, onedir) and embed the mod payload.

.DESCRIPTION
  Output:
      dist\tools\ER-Echo-Setup\ER-Echo-Setup.exe
      dist\tools\ER-Echo-Setup\_internal\payload\...   <- mod files used by the installer
      dist\tools\ER-Echo-Setup-<Version>.zip

  The release packager copies that zip unchanged into dist\nexus\<Version>.

  Dependencies go to er-echo\build\pydeps (does not touch the system Python).

.PARAMETER CodeOnly
  Create and check the unsigned CI ZIP in dist\ci. Requires an already built DLL and
  installed Python dependencies. This artifact cannot install the mod.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\build_gui_exe.ps1
  powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\build_gui_exe.ps1 -SkipInstall -SkipPayload
#>
[CmdletBinding()]
param(
    [switch]$SkipInstall,
    [switch]$SkipIcon,
    [switch]$SkipPayload,
    [switch]$Onefile,
    [ValidatePattern('^\d+\.\d+\.\d+(-preview\.[1-9]\d*)?$')]
    [string]$Version = '0.6.0-preview.1',
    [switch]$CodeOnly,
    [switch]$WithSenseVoice
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$deps = Join-Path $repo 'build\pydeps'
$cache = Join-Path $repo 'build\pipcache'
$tools = Join-Path $repo 'tools'
$dist = Join-Path $repo 'dist\tools'
$payload = Join-Path $repo 'build\payload'
$work = Join-Path $repo 'build'
if ($WithSenseVoice -and ($CodeOnly -or $Onefile)) { throw 'SenseVoice requires the full onedir Setup.' }
if ($CodeOnly) {
    if ($Onefile -or $SkipPayload) { throw '-CodeOnly requires a fresh onedir payload' }
    $dist = Join-Path $repo 'dist\ci'
    $payload = Join-Path $repo 'build\payload-code-only'
    $work = Join-Path $repo 'build\ci'
}
New-Item -ItemType Directory -Force -Path $deps, $cache, $dist, $work | Out-Null

$env:PIP_CACHE_DIR = $cache
$env:PYTHONPATH = "$tools;$deps"
$env:PYTHONIOENCODING = 'utf-8'

function Has-Module([string]$name) {
    & python -c "import $name" 2>$null
    return $LASTEXITCODE -eq 0
}

# ---------------------------------------------------------------- deps
if (-not $SkipInstall -and -not $CodeOnly) {
    $need = @()
    # GUI 用 PySide6（LGPLv3）。**不要**再用 PyQt5：它是 GPLv3/商业双许可，
    # 打包进安装器会让整个 exe 变成 GPL 作品（2026-11-23 迁移，见 nexus/credits-and-licenses.md）。
    if (-not (Has-Module 'PySide6')) { $need += 'PySide6' }
    if (-not (Has-Module 'PyInstaller')) { $need += 'pyinstaller' }
    if (-not (Has-Module 'PIL')) { $need += 'pillow' }
    if (-not (Has-Module 'zstandard')) { $need += 'zstandard' }
    if ($need.Count -gt 0) {
        Write-Host ("[..] install deps: " + ($need -join ', ')) -ForegroundColor Cyan
        & python -m pip install --disable-pip-version-check --no-input --target $deps @need `
            -i https://pypi.tuna.tsinghua.edu.cn/simple
        if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
    } else {
        Write-Host '[ok] deps already present' -ForegroundColor Green
    }
}

# ---------------------------------------------------------------- payload
if (-not $SkipPayload) {
    Write-Host '[..] building payload ...' -ForegroundColor Cyan
    $payloadArgs = @('-SkipBuild', '-Version', $Version)
    if ($CodeOnly) { $payloadArgs += '-CodeOnly' }
    if ($WithSenseVoice) { $payloadArgs += '-WithSenseVoice' }
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $tools 'package_payload.ps1') @payloadArgs
    if ($LASTEXITCODE -ne 0) { throw "payload build failed (exit $LASTEXITCODE)" }
}
if (-not (Test-Path (Join-Path $payload 'shared\er_echo.dll'))) {
    throw "missing payload: $payload (run package_payload.ps1 first)"
}

# A cached payload built before the local tools exclusion must not be reused.
if (Test-Path -LiteralPath (Join-Path $payload 'shared\tools\mambo_obs')) {
    throw 'Local tools found in payload. Rebuild without -SkipPayload.'
}
if ([bool]$WithSenseVoice -ne (Test-Path -LiteralPath (Join-Path $payload 'shared\voice_runtime'))) {
    throw 'SenseVoice selection differs from cached payload. Rebuild without -SkipPayload.'
}

# ---------------------------------------------------------------- icon
$icon = Join-Path $tools 'setup_art\echo.ico'
if (-not $SkipIcon) {
    Write-Host '[..] building icon ...' -ForegroundColor Cyan
    & python (Join-Path $tools 'make_gui_icon.py')
    if ($LASTEXITCODE -ne 0) { throw 'icon build failed' }
}

$verFile = Join-Path $work 'version_info.txt'
# Windows requires a numeric file tuple. Keep the full label in the product strings.
$v = [version]($Version.Split('-')[0])
$tuple = "($($v.Major), $($v.Minor), $($v.Build), 0)"
$resource = @"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=$tuple, prodvers=$tuple, mask=0x3f, flags=0,
                    OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904b0', [
    StringStruct('ProductName', 'ER Echo'),
    StringStruct('FileDescription', 'ER Echo Setup'),
    StringStruct('FileVersion', '$Version'),
    StringStruct('ProductVersion', '$Version')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])])
"@
[IO.File]::WriteAllText($verFile, $resource)
$script = Join-Path $tools 'profile_export_gui.py'
$name = 'ER-Echo-Setup'

# ---------------------------------------------------------------- onedir (recommended)
Write-Host '[..] packaging onedir ...' -ForegroundColor Cyan
$pyArgs = @(
    '-m', 'PyInstaller', '--noconfirm', '--clean',
    '--onedir', '--windowed', '--noupx',
    '--name', $name,
    '--paths', $tools,
    '--distpath', $dist,
    '--workpath', (Join-Path $work 'pyinstaller-onedir'),
    '--specpath', $work,
    '--add-data', ($payload + ';payload'),
    '--copy-metadata', 'Pillow',
    '--copy-metadata', 'zstandard',
    # Pillow can discover NumPy even though Setup only uses its image APIs.
    '--exclude-module', 'numpy',
    '--hidden-import', 'er_echo_setup',
    '--hidden-import', 'profile_export_gui',
    '--hidden-import', 'export_profile_from_save'
)
if ($CodeOnly) {
    foreach ($asset in @('abbey.jpg', 'caret-disabled.png', 'caret.png', 'checked.png', 'echo.ico')) {
        $pyArgs += @('--add-data', ((Join-Path $tools "setup_art\$asset") + ';setup_art'))
    }
} else {
    $pyArgs += @('--add-data', ((Join-Path $tools 'setup_art') + ';setup_art'))
}
if (Test-Path $icon) { $pyArgs += @('--icon', $icon) }
if (Test-Path $verFile) { $pyArgs += @('--version-file', $verFile) }
$pyArgs += $script
# PyInstaller 6 writes its INFO/progress to stderr. With $ErrorActionPreference = 'Stop',
# Windows PowerShell turns that native stderr into a terminating error and aborts the build,
# so run it under 'Continue' and check the exit code ourselves.
$eap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& python @pyArgs
$rc = $LASTEXITCODE
$ErrorActionPreference = $eap
if ($rc -ne 0) { throw "PyInstaller(onedir) failed (exit $rc)" }

$onedir = Join-Path $dist $name
$exe = Join-Path $onedir ($name + '.exe')
if (-not (Test-Path $exe)) { throw "no artifact: $exe" }

# PySide6 的 PyInstaller hook 会把整个 Qt 都装进来；这个安装器只用 Qt Widgets（raster 渲染），
# Quick/Qml/Pdf 和软件 OpenGL 回退（opengl32sw.dll，约 20 MB）都用不到。
# QtNetwork 提供单例唤醒用的本地命名管道。
# 删完下面的 --selftest-setup 会验证 exe 仍能跑；GUI 不依赖这些。
$trim = @(
    'PySide6\opengl32sw.dll',
    'Qt6Quick.dll', 'Qt6QuickWidgets.dll', 'Qt6QuickControls2.dll', 'Qt6QuickControls2Impl.dll',
    'Qt6Qml.dll', 'Qt6QmlModels.dll', 'Qt6QmlMeta.dll', 'Qt6QmlWorkerScript.dll',
    'Qt6Pdf.dll'
)
$freed = 0
foreach ($rel in $trim) {
    $p = Join-Path $onedir ('_internal\' + $rel)
    if (Test-Path -LiteralPath $p) {
        $freed += (Get-Item -LiteralPath $p).Length
        Remove-Item -LiteralPath $p -Force
    }
}
Write-Host ("[ok] trimmed unused Qt modules: {0} MB" -f [math]::Round($freed / 1MB, 1)) -ForegroundColor Green
Write-Host ("[ok] {0} ({1} MB)" -f $exe, [math]::Round((Get-Item $exe).Length / 1MB, 1)) -ForegroundColor Green

if ($CodeOnly) {
    # Keep the release readme, --selftest-setup and installable ZIP strictly separate.
    & python (Join-Path $repo '.github\scripts\package_windows_ci.py') $Version
    if ($LASTEXITCODE -ne 0) { throw 'CI ZIP verification failed' }
    exit 0
}

$readme = Join-Path $dist 'README-Setup.txt'
Copy-Item -LiteralPath (Join-Path $tools 'setup_agent.py') -Destination (Join-Path $onedir 'ER-Echo-Agent.py')
Copy-Item -LiteralPath (Join-Path $repo 'docs\agent\release.md') -Destination (Join-Path $onedir 'AGENTS.md')
Copy-Item -LiteralPath (Join-Path $payload 'shared\docs\voice\setup.md') -Destination (Join-Path $onedir 'Voice-Setup.md')
foreach ($required in 'setup_diagnostics.py','voice_name.py','setup_voice.py','setup_permissions.py','er_echo_setup.py') {
    if (-not (Test-Path -LiteralPath (Join-Path $onedir "_internal\payload\shared\tools\$required"))) {
        throw "Agent module missing from payload: $required"
    }
}
# Always regenerate: the instructions ship next to the exe and change with the GUI.
$text = @"
艾尔登回响 / ER Echo $Version - installer / profile exporter
============================================

先退出游戏和托盘里的旧 Setup，完整解压 ZIP，保留 _internal 目录。只在离线单人模式使用。
打开 ER-Echo-Setup.exe，选择原版 ELDEN RING\Game 或法魂 Convergence3\ConvergenceER，
点「一键配置」和「启动游戏」。原版支持 ME2 和 me3，法魂用自带 me3。

在「队友档案」选中档案，点「导入角色…」可勾选多名角色，导入后不会切换档案。
Setup 按当前游戏版本和「高级设置 → 额外存档位置」扫描。还没有档案时先点「新建并扫描存档」。
新角色自动勾选「游戏候选」。已登记的角色会跳过，包括未勾选「游戏候选」的队友。
已删除的队友默认恢复原有成长、装备和候选状态。原存档仍有该角色时，可改选「从存档导入」。

赐福显示「战友（0/10）」时
  Setup 版  在「队友档案」勾选「游戏候选」。已有档案但列表为空时点「导入角色…」。
  手动版    在 Setup 选好游戏目录，直接打开「手动版导入」，无需重装或安装 Python。
            读取存档，选角色并导出，确认写入 DLL 旁的 er_echo.ini，重进游戏。
  已有游戏候选但显示 0/10 时，在赐福「战友」调高队伍人数，再点「立即重新召唤」。

换武器后重召可更新武器自带的战技，另装的战灰不会复制。旧档案缺武器时可另建档案核对。
合装其他 DLL 可用「高级设置 → 添加模组 DLL…」。只选可信文件，保留原文件和配套资源。
若进入游戏后无声，请让游戏回到前台，检查 Windows 音量合成器里游戏的音量和输出设备。

Offline single player only. Extract the whole ZIP, including _internal.
Run ER-Echo-Setup.exe, select ELDEN RING\Game or Convergence3\ConvergenceER,
click "Set up ER Echo", then "Launch game". Vanilla supports ME2 or me3.
Setup can download portable me3 for vanilla. Convergence uses its bundled me3.

In "Companion archives", select an archive and click "Import characters…".
Setup scans saves for this edition, including "Advanced settings > Additional saves".
Check one or more characters and confirm. The active archive stays the same.
If you have no archive yet, choose "Scan into new archive".
New characters become in-game candidates. Setup skips existing companions,
including those with "In-game candidate" unchecked. Deleted companions keep
their progress, gear and candidate setting by default. If the original save still
contains the character, choose "Import from save" to use the saved level and gear.

If Comrades shows 0/10, open "Companion archives" and check "In-game candidate".
Use "Import characters…" if the archive is empty.
For manual installs, choose "Manual import" without reinstalling. Load a save,
export selected characters and confirm the er_echo.ini beside the DLL. Restart the game.
For 0/10 with candidates, raise party size at a Site of Grace and choose "Resummon now".
Resummon after changing weapons to refresh their built-in skills. Custom Ashes of War
are not copied. Use "Advanced settings" > "Add mod DLL..." to register a trusted DLL
in the active launch profile. Leave it and its dependencies in place.

Closing the window keeps Setup in the Windows notification area. Click its icon
or run ER-Echo-Setup.exe again to reopen the same window. Use Quit from the tray
menu to exit.
onedir build: copy the whole folder, not just the exe.
"@
if ($WithSenseVoice) {
    Copy-Item -LiteralPath (Join-Path $payload 'shared\Voice-PTT-Test.cmd') -Destination $onedir
    Copy-Item -LiteralPath (Join-Path $payload 'shared\Voice-Role-Test.cmd') -Destination $onedir
    $guide = [IO.File]::ReadAllText((Join-Path $payload 'shared\docs\voice\start.md'))
    $guide = $guide.Replace('](setup.md)', '](Voice-Setup.md)').Replace('](../agent/start.md)', '](_internal/payload/shared/docs/agent/start.md)')
    $guide = $guide.Replace('](input.json)', '](_internal/payload/shared/docs/voice/input.json)')
    $guide = $guide.Replace('](../../voice_contract.py)', '](_internal/payload/shared/voice_contract.py)')
    [IO.File]::WriteAllText((Join-Path $onedir 'Voice-PTT.md'), $guide, [Text.UTF8Encoding]::new($false))
    Copy-Item -LiteralPath (Join-Path $repo 'docs\voice\v33.md') -Destination (Join-Path $onedir 'Voice-V3.3.md')
    Copy-Item -LiteralPath (Join-Path $payload 'shared\docs\voice\v4.md') -Destination (Join-Path $onedir 'Voice-V4.md')
    $text = @"
语音助手 · Voice V4 · Windows x64
从托盘退出旧 Setup，完整解压 ZIP，运行 ER-Echo-Setup.exe。打开「语音助手」。
已内置 Python 3.11 和 SenseVoice CPU 识别模型，不用安装 Python、pip 或申请密钥。
先点「检查环境」和「按键试音」。按住 F3 说「一号回来」，松开看转写，输入 /quit 退出试音。
在安装页选好游戏目录，首次安装请点「一键配置」。勾选「启用语音」后，点「启动游戏」即可。
仅限离线单人。想直接说话，请在语音助手选「DSH 对话」「自由对话」并允许分享转写。
单人对话默认由一号出战，也可在「语音助手」换号位、取称呼。进档并部署所选队友后开始收音。退出游戏会自动关闭本次语音和 Bridge。
按 F2 静音，语音窗口输入 /quit 退出。手动设置和官方下载链接见 Voice-Setup.md。
战术约定与共同经历见 Voice-V4.md。在角色控制台输入 /v4 查看帮助。
保留原话字幕与语音上下文理解，三种识别方案的对照报告见 Voice-V3.3.md。
语音识别仍在本机运行。无需百炼密钥或 MiniCPM，不会自动向云端发送音频。
解压后双击 Voice-PTT-Test.cmd，按住 F3 说话，松开查看本地转写。仅测试，不控制游戏。
双击 Voice-Role-Test.cmd 通过文字或 F3 与本机示例角色试聊，模拟一号队友，仅预览动作。
Voice-PTT-Game.cmd 仅供手动管理 Bridge 的玩家使用。不要同时打开多个控制窗口。详见 Voice-PTT.md。
Voice Assistant includes Python and SenseVoice. Select Check environment, then Mic test. No game required.
Select Enable voice, then Launch game. Deploy your chosen companion (slot 1 by default) in offline single player. Choose DSH chat for hands-free use.
Voice and Bridge close with the game. Type /quit to stop voice early.

$text
"@
}
$text = @"
让 DSH、MiniMax Code、Codex 等助手配置或排查问题
在解压目录打开客户端并告诉它「读取 AGENTS.md，先检查 ER Echo，再按我的要求接入」。
选择让 DSH 和队友对话后，可选自由对话、唤醒续聊、F3 或仅文字，还能选择中文播报和队友称呼。
前三种模式会分享转写。自由对话和唤醒续聊会持续拾音。若没有这些选项，请确认 DSH 打开的是本次解压的新目录。
命令行入口为 ER-Echo-Agent.py。使用 Python 3.11+，无需点击界面。默认排障不授权游戏。
Let your agent read AGENTS.md in this extracted folder. Start with python -I -B ER-Echo-Agent.py verify.

$text
"@
[IO.File]::WriteAllText($readme, $text, [Text.UTF8Encoding]::new($false))
Copy-Item -LiteralPath $readme -Destination $onedir -Force
Copy-Item -LiteralPath (Join-Path $repo "docs\RELEASE-NOTES-$Version.md") -Destination $onedir -Force

# ---------------------------------------------------------------- frozen selftest
Write-Host '[..] frozen selftest (--selftest-setup) ...' -ForegroundColor Cyan
$probe = Join-Path $repo ('build\selftest-setup-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.json')
& $exe --selftest-setup $probe | Out-Null
$rc = $LASTEXITCODE
Write-Host ("[i] selftest exit={0}" -f $rc)
if (Test-Path $probe) {
    $info = Get-Content $probe -Raw -Encoding utf8 | ConvertFrom-Json
    Write-Host ("[i] payload={0} files={1} errors={2}" -f $info.payload, @($info.payload_files).Count, @($info.errors).Count)
    if ($rc -ne 0 -or @($info.errors).Count -gt 0) {
        throw ("Setup self-test failed: " + ($info.errors -join ', '))
    }
    foreach ($t in $info.targets) { Write-Host ("[i] target: {0} {1}" -f $t.kind, $t.path) }
    Remove-Item $probe -Force
} else {
    throw 'Setup self-test produced no report'
}

# Pack the tested onedir with the exe at the archive root and portable entry names.
& python -B -c "import sys,pathlib,setup_agent; setup_agent.write_manifest(pathlib.Path(sys.argv[1]))" $onedir
if ($LASTEXITCODE -ne 0) { throw 'Setup file manifest creation failed' }
& python -I -B -X utf8 (Join-Path $onedir 'ER-Echo-Agent.py') verify
if ($LASTEXITCODE -ne 0) { throw 'Headless package verification failed' }
& python -I -B -X utf8 (Join-Path $onedir 'ER-Echo-Agent.py') detect | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Headless detection failed' }
$archiveBase = Join-Path $dist ($name + '-' + $Version)
if ($WithSenseVoice -and $Version -notlike '*-preview.*') { $archiveBase += '-Voice' }
& python -c "import shutil, sys; shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])" $archiveBase $onedir
if ($LASTEXITCODE -ne 0) { throw 'Setup ZIP creation failed' }
$onedirZip = $archiveBase + '.zip'
Write-Host ("[ok] {0} ({1} MB)" -f $onedirZip, [math]::Round((Get-Item $onedirZip).Length / 1MB, 2)) -ForegroundColor Green

# ---------------------------------------------------------------- onefile (optional)
if ($Onefile) {
    Write-Host '[..] packaging onefile (not recommended) ...' -ForegroundColor Cyan
    $oneArgs = @(
        '-m', 'PyInstaller', '--noconfirm', '--clean',
        '--onefile', '--windowed',
        '--name', ($name + '-onefile'),
        '--paths', $tools,
        '--distpath', (Join-Path $repo 'build\onefile'),
        '--workpath', (Join-Path $repo 'build\pyinstaller-onefile'),
        '--specpath', (Join-Path $repo 'build'),
        '--add-data', ($payload + ';payload'),
        '--add-data', ((Join-Path $tools 'setup_art') + ';setup_art'),
        '--copy-metadata', 'Pillow',
        '--copy-metadata', 'zstandard',
        '--exclude-module', 'numpy'
    )
    if (Test-Path $icon) { $oneArgs += @('--icon', $icon) }
    if (Test-Path $verFile) { $oneArgs += @('--version-file', $verFile) }
    $oneArgs += $script
    $eap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & python @oneArgs
    $rc = $LASTEXITCODE
    $ErrorActionPreference = $eap
    if ($rc -ne 0) { throw "PyInstaller(onefile) failed (exit $rc)" }
    $oneExe = Join-Path $repo ('build\onefile\' + $name + '-onefile.exe')
    Copy-Item $oneExe (Join-Path $dist ($name + '-onefile.exe')) -Force
}

Write-Host ''
Write-Host ("done. run: dist\tools\{0}\{0}.exe" -f $name) -ForegroundColor Green
Write-Host '(onedir: copy the whole folder, not just the exe)'
