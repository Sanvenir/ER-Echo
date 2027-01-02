#requires -Version 5.1
<#
.SYNOPSIS
  生成安装器 payload（随 setup exe 一起发布的文件），输出到 er-echo\build\payload。

.DESCRIPTION
  布局：
      build\payload\
        shared\            装到插件目录的公共文件
          er_echo.dll
          agent\  bridge\  harness\  voice\  docs\agent\  tools\agent_setup.py
          profiles\profile.example.json
          docs\*.md
          LICENSES\*
          README-PLUGIN.txt
        me2\               原版 / Mod Engine 2 目标
          config-er-echo.toml      -> <Game>\config-er-echo.toml
          plugin\                  -> <Game>\mods\ER-Echo\
            launch-er-echo.bat
            launch-er-echo-admin.bat
            mod\script\talk\m00_00_00_00.talkesdbnd.dcx   （赐福菜单必需）
        me3\               原版之外，Convergence 目标才用
          mod\script\096720_logic.luabnd.dcx  （随行 AI 指令）

  tools\build_gui_exe.ps1 会用 --add-data 把它塞进 exe（onedir 的 _internal\payload）。

.PARAMETER CodeOnly
  仅打包本次 DLL 和许可到 build\payload-code-only，用于 CI 验证，不能安装。

.PARAMETER WithSenseVoice
  从 build\voice-asr 校验并打包本地模型和依赖。缺少 python-3.11.9-embed-amd64.zip 时，
  构建机自动下载并核对官方嵌入版，玩家不需要联网、安装 Python 或修改 PATH。

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\package_payload.ps1
#>
[CmdletBinding()]
param(
    [switch]$SkipBuild,
    [string]$OutDir,
    [ValidatePattern('^\d+\.\d+\.\d+(-preview\.[1-9]\d*)?$')]
    [string]$Version = '0.6.0-preview.1',
    [switch]$CodeOnly,
    [switch]$WithSenseVoice
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot          # er-echo/
if ($CodeOnly) {
    if ($WithSenseVoice) { throw 'The offline ASR runtime is only for installable builds.' }
    if ($OutDir) { throw '-CodeOnly uses a dedicated output directory' }
    $OutDir = Join-Path $repo 'build\payload-code-only'
}
if (-not $OutDir) { $OutDir = Join-Path $repo 'build\payload' }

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
        foreach ($pattern in $Exclude) { if ($item.Name -like $pattern) { $skip = $true; break } }
        if ($skip) { continue }
        if ($item.PSIsContainer) {
            Copy-Tree $item.FullName (Join-Path $DestDir $item.Name) $Exclude
        } else {
            Copy-Item -LiteralPath $item.FullName -Destination $DestDir -Force
        }
    }
}

function Write-Crlf([string]$Path, [string]$Text) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Path) | Out-Null
    $normalized = ($Text -split "`r?`n") -join "`r`n"
    [IO.File]::WriteAllText($Path, $normalized, [Text.UTF8Encoding]::new($false))
}

# ---------------------------------------------------------------- 0) DLL
$builtDll = Join-Path $repo 'mod\target\release\er_echo.dll'
if (-not $SkipBuild) {
    Say '[1/4] cargo build --release ...' 'Cyan'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repo 'mod\build.ps1') -BuildOnly
    if ($LASTEXITCODE -ne 0) { throw "构建失败（exit $LASTEXITCODE）" }
}
if (-not (Test-Path -LiteralPath $builtDll)) { throw "找不到 $builtDll" }
$dllHash = (Get-FileHash -LiteralPath $builtDll -Algorithm SHA256).Hash

# ---------------------------------------------------------------- 1) 清空
Say '[2/4] 准备 payload 目录 ...' 'Cyan'
if (Test-Path -LiteralPath $OutDir) {
    $full = (Resolve-Path -LiteralPath $OutDir).ProviderPath.TrimEnd('\')
    $buildRoot = [IO.Path]::GetFullPath((Join-Path $repo 'build')) + '\'
    if (-not $full.StartsWith($buildRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw "拒绝删除不在 build\ 里的路径: $full"
    }
    Remove-Item -LiteralPath $OutDir -Recurse -Force
}
$shared = Join-Path $OutDir 'shared'
$me2 = Join-Path $OutDir 'me2'
$me3 = Join-Path $OutDir 'me3'

# ---------------------------------------------------------------- 2) shared
Say '[3/4] 拷贝公共文件 ...' 'Cyan'
Copy-One $builtDll $shared
$licDir = Join-Path $shared 'LICENSES'
Copy-One (Join-Path $repo 'vendor\fromsoftware-rs-main\LICENSE-MIT-NON-AI') $licDir
Copy-One (Join-Path $repo 'vendor\fromsoftware-rs-main\LICENSE-ASL2-NON-AI') $licDir
Copy-One (Join-Path $repo 'nexus\THIRD-PARTY-LICENSES.txt') $shared
$thirdParty = Join-Path $repo 'nexus\third-party'
if ($CodeOnly) {
    # Explicit inputs only. Never recurse into tools, install, ai or ui in a hosted build.
    foreach ($name in @('Apache-2.0.txt', 'GPL-3.0.txt', 'LGPL-3.0.txt', 'libffi-LICENSE.txt',
                        'PSF-Python-3.11.txt', 'PyInstaller-COPYING.txt', 'Qt-PySide6-NOTICE.txt')) {
        Copy-One (Join-Path $thirdParty $name) $licDir
    }
    Say "[ok] code-only payload: $OutDir (DLL SHA256: $dllHash)" 'Green'
    exit 0
}
if (Test-Path -LiteralPath $thirdParty) {
    Copy-Item -Path (Join-Path $thirdParty '*') -Destination $licDir -Force
}
New-Item -ItemType Directory -Force -Path (Join-Path $me2 'plugin'), $me3 | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $shared 'profiles') | Out-Null
Copy-One (Join-Path $repo 'tools\profile.example.json') (Join-Path $shared 'profiles')
# 菜单文案覆盖模板：docs/i18n.md 让用户复制这个文件；手动包和安装器都要带
Copy-One (Join-Path $repo 'install\er_echo_i18n.example.ini') $shared

# CLI 工具 / bridge：安装器布局（mods\ER-Echo\）下也要有 doctor.ps1、导出工具和 IPC，
# 和插件包保持一致（否则 docs 里的自检 / 导出命令在安装器用户那里找不到文件）。
# 注意工具落在 mods\ER-Echo\tools\，gamedir.ps1 的「老布局」候选是 mods\ER-Echo 的上一级，
# 不是游戏根目录；自动探测仍会走 Steam 注册表，也可以用 -Target / ER_ECHO_GAME_DIR 显式指定。
$toolExclude = @(
    'live_*.ps1', 'restart_and_test*.ps1', 'restart_and_probe.ps1', 'restart_with_new_dll.ps1',
    '_probe_magic*.py', 'analyze_dump.py', 'profile.*.json', '_inspect_regulation.mjs',
    'package_release.ps1', 'package_nexus.ps1', 'package_payload.ps1', 'package_plugin.ps1', 'build_all.ps1', 'publish_github_release.ps1', 'verify_release.py',
    'from_save', 'from_save_account', 'mambo_obs', '__pycache__', '*.pyc', 'Setup',
    'game.key', 'endpoint.json', '.env*', 'agent_setup.py', 'stage_voice_sensevoice.py',
    'voice_check.py', 'voice_session.py', 'voice_game.py', 'setup_agent.py',
    # 开发/自动化脚本：不随发布包分发（换 DLL、模拟按键、抓图、ESD 构建、打包脚本）。
    'auto_start.ps1', 'enter_game.ps1', 'focus_game.ps1', 'press_key.ps1', 'sit_grace.ps1',
    'shot.ps1', 'swap_dll_on_exit.ps1', 'watch_state.py', 'verify_after_restart.py',
    'probe_face_memory.py', 'patch_grace_esd.py', 'pack_talk_esd.py', 'pack_command_ai.py', 'extract_game_file.py',
    'make_gui_icon.py', 'install_plugin.ps1', 'ensure_bom.py', 'build_gui_exe.ps1'
)
Copy-Tree (Join-Path $repo 'tools') (Join-Path $shared 'tools') $toolExclude
Copy-One (Join-Path $repo 'tools\profile.example.json') (Join-Path $shared 'tools')
# 仅分发运行文件和无依赖的评分示例。私有目录、凭据、外部模型、回放和测试样例都不随包拷贝。
foreach ($file in @(
    'bridge\director.py', 'bridge\profile_reader.py', 'bridge\protocol.py',
    'bridge\agent_cli.py', 'bridge\agent_contract.py', 'bridge\agent_local.py',
    'bridge\agent_mcp.py', 'bridge\agent_server.py', 'bridge\agent_state.py',
    'agent\__init__.py', 'agent\__main__.py', 'agent\host.py', 'agent\role.py', 'agent\stdio.py',
    'agent\utility_role.py',
    'agent\skills\er-echo-role\SKILL.md', 'tools\agent_setup.py',
    'docs\agent\v1.schema.json', 'docs\agent\start.md',
    'voice_contract.py', 'echo_voice.py', 'agent\voice_host.py',
    'voice\__init__.py', 'harness\__init__.py', 'harness\_acp.py',
    'harness\_launch.py', 'docs\voice\start.md',
    'voice\capture.py', 'voice\asr.py', 'voice\live.py', 'docs\voice\input.json',
    'agent\voice_context.py', 'agent\voice_semantics.py', 'agent\voice_tactics.py', 'agent\voice_formation.py',
    'agent\voice_scout.py', 'voice\context.py',
    'agent\voice_feedback.py', 'harness\speech.py', 'voice\presentation.py',
    'voice\subtitles.py', 'voice\playback.py', 'voice\render.py', 'voice\echo.py',
    'voice\echo_gate.py', 'voice\action_log.py', 'voice\player.py', 'voice\sensevoice.py',
    'echo_session.py', 'agent\voice_social.py', 'agent\voice_practice.py', 'agent\voice_transcript.py',
    'harness\console.py', 'harness\demo_console.py',
    'voice_store.py', 'agent\voice_pacts.py', 'harness\experience.py', 'docs\voice\v4.md',
    'tools\voice_name.py', 'tools\voice_check.py', 'tools\voice_session.py', 'tools\voice_game.py', 'docs\voice\setup.md'
)) {
    $parent = Split-Path -Parent $file
    $dest = if ($parent) { Join-Path $shared $parent } else { $shared }
    Copy-One (Join-Path $repo $file) $dest
}

if ($WithSenseVoice) {
    Say '[..] 校验并复制本机 SenseVoice、CPU 运行库和嵌入版 Python ...' 'Cyan'
    & python -B -S -X utf8 (Join-Path $repo 'tools\stage_voice_sensevoice.py') --fetch-python (Join-Path $shared 'voice_runtime')
    if ($LASTEXITCODE -ne 0) { throw 'Offline SenseVoice staging failed' }
    # The same test launcher works at the archive root and after installation.
    $launcher = @'
@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if exist "_internal\payload\shared\echo_voice.py" cd /d "_internal\payload\shared"
if not exist "voice_runtime\model\model.int8.onnx" goto missing
if not exist "echo_voice.py" goto missing
if not exist "voice_runtime\python\python.exe" goto missing
"voice_runtime\python\python.exe" -E -B -S -X utf8 -m echo_voice VOICE_ARGS
if not errorlevel 1 exit /b 0
echo Check the messages above. See docs\voice\setup.md.
pause
exit /b 1
:missing
echo Extract the complete ER Echo SenseVoice ZIP before running this launcher.
pause
exit /b 2
'@
    Write-Crlf (Join-Path $shared 'Voice-PTT-Test.cmd') ($launcher.Replace('VOICE_ARGS','--ptt-test --asr sensevoice'))
    Write-Crlf (Join-Path $shared 'Voice-Role-Test.cmd') ($launcher.Replace('VOICE_ARGS','--role-test --listen ptt --asr sensevoice --share-transcript --ptt-diagnostics --player-subtitles console'))
    Write-Crlf (Join-Path $shared 'Voice-PTT-Game.cmd') ($launcher.Replace('VOICE_ARGS','--listen ptt --asr sensevoice --ptt-diagnostics --player-subtitles overlay --subtitles overlay --mode A --slots all --provider local'))
}

# 内置档案（彩蛋 / 备用角色）：install\profiles\builtin_*.json -> payload\shared\profiles\
# 安装器每次都用这份覆盖到 <plugin>\profiles\，并固定追加在 profiles= 名单末尾；
# 导出工具只写 slot<N>_*.json，所以用户导出不会覆盖它。
$builtinDir = Join-Path $repo 'install\profiles'
if (Test-Path -LiteralPath $builtinDir) {
    Get-ChildItem -LiteralPath $builtinDir -Filter 'builtin_*.json' -File | ForEach-Object {
        Copy-One $_.FullName (Join-Path $shared 'profiles')
        Write-Host ("[i] builtin profile: {0}" -f $_.Name)
    }
}

# 参数 id 表（游戏内 dump_equip / dump_magic 导出，按 regulation 分套）：
#   tables\vanilla      原版 / Mod Engine 2 安装用
#   tables\convergence  Convergence（me3）安装用
# 有表时导出器才能硬校验装备 id，混搭套装的角色也不会被误判成「缺装备」。
foreach ($set in @('vanilla', 'convergence')) {
    $tblSrc = Join-Path $repo ('install\tables\' + $set)
    if (Test-Path -LiteralPath $tblSrc) {
        Copy-Tree $tblSrc (Join-Path $OutDir ('tables\' + $set))
        Write-Host ("[i] id tables: {0} ({1} 文件)" -f $set, (Get-ChildItem -LiteralPath $tblSrc -File).Count)
    }
}

New-Item -ItemType Directory -Force -Path (Join-Path $shared 'docs') | Out-Null
foreach ($doc in @('INSTALL.md', 'INSTALL.en.md', 'i18n.md', 'usage.md', 'PLUGIN.md', 'CONVERGENCE.md')) {
    $src = Join-Path $repo ('docs\' + $doc)
    if (Test-Path -LiteralPath $src) { Copy-One $src (Join-Path $shared 'docs') }
}

$readme = @'
艾尔登回响 · ER Echo 0.5.0
========================

只在离线单人模式使用。打开完整解压的 ER-Echo-Setup.exe，选择原版 ELDEN RING\Game
或法魂 Convergence3\ConvergenceER，点「一键配置」，再点「启动游戏」。
  原版可用 ME2 或 me3，法魂使用自带 me3。合装 DLL 请用「高级设置 → 添加模组 DLL…」。
  战友显示 0/10 时，在「队友档案」勾选「游戏候选」。手动版请直接用「手动版导入」。
  已有游戏候选但显示 0/10 时，在赐福调高队伍人数。换武器后重召可更新武器自带战技。

Offline single player only. Open ER-Echo-Setup.exe and select ELDEN RING\Game
or Convergence3\ConvergenceER. Click "Set up ER Echo", then "Launch game".
Vanilla supports ME2 or me3. Convergence uses its bundled me3. To register a trusted
DLL in the current profile, choose "Advanced settings" > "Add mod DLL...".
If Comrades shows 0/10, check "In-game candidate" under "Companion archives".
For manual installs, use "Manual import". For 0/10 with candidates, increase party
size at a Site of Grace. Resummon after changing weapons to refresh built-in skills.

本目录内容 / what is here
  er_echo.dll                mod 本体
  profiles\profile.example.json   示例档案（安装器会用你自己的角色覆盖 profiles=）
  profiles\builtin_sanvenir.json  内置角色 Sanvenir（彩蛋 / 备用）：固定在 profiles= 末尾，
                                  导出自己的角色时不会被覆盖；重装会恢复成发布版
  er_echo_i18n.example.ini   菜单文案覆盖模板（复制成 er_echo_i18n.ini 再改）
  tools\                     doctor.ps1 自检、导出工具、IPC 客户端
  bridge\                    旧版 Director 或本机 Agent Bridge，二选一
  agent\                     可选角色宿主与 Skill，默认关闭
  docs\voice\setup.md        从 Setup「语音助手」开始，默认关闭，语音版已带 Python 3.11
  docs\voice\start.md        Voice V4 角色陪玩与控制台，麦克风和播音默认关闭
  docs\agent\start.md        Agent 本机启停与回退说明
  docs\                      安装 / 插件 / Convergence / 使用说明
  LICENSES\ THIRD-PARTY-LICENSES.txt

注意 / notes
  * 只支持 ELDEN RING 1.17.2（exe 2.7.2.0 / 2.7.2.1），离线模式。
  * 卸载请用 Setup 的「卸载 / Uninstall」。其他模组需自行管理。
'@
# 版本号只从 -Version 参数来（build_gui_exe.ps1 会把它传下来）
$readme = $readme -replace '(?m)ER Echo \d+\.\d+\.\d+(?=\r?$)', ("ER Echo " + $Version)
Write-Crlf (Join-Path $shared 'README-PLUGIN.txt') $readme

# ---------------------------------------------------------------- 3) ME2
Say '[4/4] 生成 ME2 配置和启动器 ...' 'Cyan'
Write-Crlf (Join-Path $me2 'config-er-echo.toml') @'
# ============================================================
# ER Echo - 自带的 Mod Engine 2 配置（可插拔，不改 config_eldenring.toml 也能用）
# 用法：双击 mods\ER-Echo\launch-er-echo.bat
# 卸载：删掉 mods\ER-Echo\ 和本文件。
# ============================================================
[modengine]
debug = false
external_dlls = ["mods/ER-Echo/er_echo.dll"]

[extension.mod_loader]
enabled = true
loose_params = false
mods = [ { enabled = true, name = "er-echo", path = "mods/ER-Echo/mod" } ]
'@

$plugin = Join-Path $me2 'plugin'
Write-Crlf (Join-Path $plugin 'launch-er-echo.bat') @'
@echo off
chcp 65001 >nul
:: ER Echo launcher (non-elevated).
:: cd to the game root (this file lives in mods\ER-Echo\);
:: -c points at our own config so config_eldenring.toml stays untouched;
:: -p skips ME2 2.1.0's Steam path detection (0xC0000409 in ucrtbase.dll).
:: If the game closes after ~10 s (WER: eldenring.exe / 0xc0000005 /
:: offset 0x1EBCEF9), use launch-er-echo-admin.bat instead.

cd /d "%~dp0..\.."

.\modengine2_launcher.exe -t er -c ".\config-er-echo.toml" -p ".\eldenring.exe"
set "ME2RC=%ERRORLEVEL%"
if not "%ME2RC%"=="0" (
    echo.
    echo [ERROR] Mod Engine 2 launcher failed, exit code %ME2RC%.
    echo         See modengine2\logs and er_echo.log for details.
    pause
)
'@

Write-Crlf (Join-Path $plugin 'launch-er-echo-admin.bat') @'
@echo off
chcp 65001 >nul
:: ER Echo launcher (self-elevating).
:: Use this if the normal launcher makes the game core-dump after ~10 s
:: (Steam overlay vs ModEngine2 hooks). Cost: no Steam overlay in game.

cd /d "%~dp0..\.."

whoami /groups 2>nul | findstr /C:"S-1-16-12288" >nul
if errorlevel 1 (
    echo Requesting administrator privileges ...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    if errorlevel 1 (
        echo.
        echo [ERROR] Elevation was cancelled.
        pause
    )
    exit /b
)

.\modengine2_launcher.exe -t er -c ".\config-er-echo.toml" -p ".\eldenring.exe"
set "ME2RC=%ERRORLEVEL%"
if not "%ME2RC%"=="0" (
    echo.
    echo [ERROR] Mod Engine 2 launcher failed, exit code %ME2RC%.
    pause
)
'@

# 赐福菜单需要挂载这份 ESD（实测：不挂载 ezstate 注入会报
# "cannot find grace root list start state"，菜单不出现）
Copy-One (Join-Path $repo 'ui\out_vanilla\m00_00_00_00.talkesdbnd.dcx') (Join-Path $plugin 'mod\script\talk')
Copy-One (Join-Path $repo 'ai\096720_logic.luabnd.dcx') (Join-Path $plugin 'mod\script')
Copy-One (Join-Path $repo 'ai\096720_logic.luabnd.dcx') (Join-Path $me3 'mod\script')

# ---------------------------------------------------------------- 4) 汇总
$files = @(Get-ChildItem -LiteralPath $OutDir -Recurse -File)
$size = ($files | Measure-Object Length -Sum).Sum
Say ("[ok] payload: {0}  ({1} 个文件, {2} KB)" -f $OutDir, $files.Count, [math]::Round($size / 1KB, 1)) 'Green'
Say ("DLL SHA256: {0}" -f $dllHash)
exit 0
