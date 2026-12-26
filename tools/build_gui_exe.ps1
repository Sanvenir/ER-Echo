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
    [string]$Version = '0.4.0',
    [switch]$CodeOnly
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$deps = Join-Path $repo 'build\pydeps'
$cache = Join-Path $repo 'build\pipcache'
$tools = Join-Path $repo 'tools'
$dist = Join-Path $repo 'dist\tools'
$payload = Join-Path $repo 'build\payload'
$work = Join-Path $repo 'build'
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
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $tools 'package_payload.ps1') @payloadArgs
    if ($LASTEXITCODE -ne 0) { throw "payload build failed (exit $LASTEXITCODE)" }
}
if (-not (Test-Path (Join-Path $payload 'shared\er_echo.dll'))) {
    throw "missing payload: $payload (run package_payload.ps1 first)"
}

# ---------------------------------------------------------------- icon
$icon = Join-Path $tools 'setup_art\echo.ico'
if (-not $SkipIcon) {
    Write-Host '[..] building icon ...' -ForegroundColor Cyan
    & python (Join-Path $tools 'make_gui_icon.py')
    if ($LASTEXITCODE -ne 0) { throw 'icon build failed' }
}

$verFile = Join-Path $work 'version_info.txt'
$v = [version]$Version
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
# Always regenerate: the instructions ship next to the exe and change with the GUI.
$text = @"
艾尔登回响 / ER Echo $Version - installer / profile exporter
============================================

Run ER-Echo-Setup.exe, enter the game path, and click "Set up ER Echo".
Setup scans local saves for the selected edition into one companion archive.
Click "Launch game" on the same tab:
  vanilla / ME2     -> mods\ER-Echo\launch-er-echo*.bat (tick "as administrator" if it crashes after ~10 s)
  Convergence / me3 -> me3\Windows\me3.exe launch -p .\me3\convergence*.me3 (Seamless Coop auto-detected)

Vanilla Setup can download the official portable me3 if no loader is available.
Advanced settings also links to both official loader releases.
Vanilla + me3: pick "me3 (standalone)", point at me3.exe (auto-detected or Browse); the installer
writes <Game>\er-echo.me3 and the Launch button runs `me3 launch -p .\er-echo.me3`.

After exiting the game, open "Companion archives" to spend companions' runes, edit
their loadouts, or switch archives. "Refresh appearance" updates the original
character's appearance. "Scan into new archive" imports current save data again.
The loadout editor reads item images and descriptions from the selected edition's
local game files. Choose a slot, browse owned items, then equip and save.
Use "In-game candidate" to choose which companions appear in the game roster.
Select one or more companions to remove them from the current archive.

  vanilla + Mod Engine 2 : ...\steamapps\common\ELDEN RING\Game
  Convergence 3.x        : ...\Convergence3\ConvergenceER

Advanced settings also exposes the manual character export tab.
Closing the window keeps Setup in the Windows notification area. Click its icon
or run ER-Echo-Setup.exe again to reopen the same window. Use Quit from the tray
menu to exit.
onedir build: copy the whole folder, not just the exe.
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
$archiveBase = Join-Path $dist ($name + '-' + $Version)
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
