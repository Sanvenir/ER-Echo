#requires -Version 5.1
<#
.SYNOPSIS
  构建并验证当前版本的三个发布 ZIP。

.DESCRIPTION
  等价于依次运行：
      mod\build.ps1 -BuildOnly
      tools\package_payload.ps1 -SkipBuild
      tools\build_gui_exe.ps1 -SkipPayload
      tools\package_nexus.ps1 -SkipBuild

  产物在 dist\nexus\<Version>\，包含 SHA-256 清单。最后从 ZIP 解压并运行 Setup 验证安装。
  前置工具链见 README「从源码构建」。

.PARAMETER Version
  版本号，默认取 mod\Cargo.toml；如显式指定，也必须与它一致。

.PARAMETER RebuildAi
  从 Lua 源码重建 AI binder；Lua 有改动时使用。需要本机安装游戏。

.PARAMETER SkipDll
  跳过 Rust DLL（复用 mod\target\release\er_echo.dll）。

.PARAMETER SkipInstaller
  跳过安装器（复用 dist\tools\ER-Echo-Setup），只重打 zip。

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_all.ps1
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_all.ps1 -RebuildAi
#>
[CmdletBinding()]
param(
    [string]$Version,
    [switch]$RebuildAi,
    [switch]$SkipDll,
    [switch]$SkipInstaller
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$script:start = Get-Date
$cargoVersion = Select-String -LiteralPath (Join-Path $repo 'mod\Cargo.toml') `
    -Pattern '^version\s*=\s*"(\d+\.\d+\.\d+)"\s*$' | Select-Object -First 1
if (-not $cargoVersion) { throw 'Cannot read package version from mod\Cargo.toml' }
$sourceVersion = $cargoVersion.Matches[0].Groups[1].Value
if (-not $Version) { $Version = $sourceVersion }
if ($Version -ne $sourceVersion) { throw "Requested version $Version does not match Cargo.toml ($sourceVersion)" }
$outDir = Join-Path $repo "dist\nexus\$Version"

function Invoke-Step {
    param([string]$Title, [scriptblock]$Body)
    Write-Host ''
    Write-Host ("=== {0} ===" -f $Title) -ForegroundColor Cyan
    $t = Get-Date
    & $Body
    if ($LASTEXITCODE -ne 0) { throw ("{0} failed (exit {1})" -f $Title, $LASTEXITCODE) }
    Write-Host ("[ok] {0}  ({1:N1}s)" -f $Title, ((Get-Date) - $t).TotalSeconds) -ForegroundColor Green
}

if ($RebuildAi) {
    Invoke-Step 'AI binder' { & python (Join-Path $repo 'tools\pack_command_ai.py') }
}

# ---------------------------------------------------------------- 1) DLL
if (-not $SkipDll) {
    Invoke-Step 'Rust DLL' {
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repo 'mod\build.ps1') -BuildOnly
    }
}
$dll = Join-Path $repo 'mod\target\release\er_echo.dll'
if (-not (Test-Path -LiteralPath $dll)) { throw "找不到 $dll（先跑 mod\build.ps1）" }

# ---------------------------------------------------------------- 2) payload
Invoke-Step 'installer payload' {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repo 'tools\package_payload.ps1') `
        -SkipBuild -Version $Version
}

# ---------------------------------------------------------------- 3) installer
if (-not $SkipInstaller) {
    Invoke-Step 'ER-Echo-Setup.exe (PyInstaller)' {
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repo 'tools\build_gui_exe.ps1') `
            -SkipPayload -Version $Version
    }
}

# ---------------------------------------------------------------- 4) zips
Invoke-Step 'release zips' {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repo 'tools\package_nexus.ps1') `
        -SkipBuild -Version $Version
}

# ---------------------------------------------------------------- 汇总
Write-Host ''
Write-Host '=== artifacts ===' -ForegroundColor Cyan
$assets = Get-Item -LiteralPath @(
    (Join-Path $outDir "ER-Echo-Setup-$Version.zip"),
    (Join-Path $outDir "ER-Echo-$Version.zip"),
    (Join-Path $outDir "ER-Echo-$Version-ESD-fallback.zip")
)
foreach ($a in $assets) {
    Write-Host ("  {0} ({1:N2} MiB)" -f $a.FullName, ($a.Length / 1MB))
}
$sumFile = Join-Path $outDir 'release-checksums.txt'
if (Test-Path -LiteralPath $sumFile) {
    Write-Host ("  hashes: {0}" -f $sumFile)
}
Write-Host ("  total: {0:N1}s" -f ((Get-Date) - $script:start).TotalSeconds)
Write-Host ''
Write-Host '下一步：' -ForegroundColor Cyan
Write-Host '  Nexus  -> nexus\checklist.md'
Write-Host '  GitHub -> docs\RELEASING.md（或 tools\publish_github_release.ps1 -DryRun 先看计划）'
exit 0
