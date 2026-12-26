# 构建 er_echo.dll（已验证可编译）
#
# 支持 x64 MSVC（Windows 托管 runner）或 GNU（另需 MSYS2 binutils 的 as.exe）。
# 优先使用 PATH 中的工具，保留 docs/implementation-log.md 的本机 GNU 布局作为后备。
#
# 用法：powershell -ExecutionPolicy Bypass -File .\build.ps1
#
# 注意：本文件必须保存为 **UTF-8 with BOM**。PowerShell 5.1 会把无 BOM 的
# UTF-8 当 ANSI(GBK) 读，中文注释末尾的字节可能吞掉换行，把下一行代码并进注释
# （2026-11-16 实测：`$live = ...` 整行被吞，导致 DLL 一直没被复制到游戏目录）。

param([switch]$BuildOnly, [switch]$AttackTrace)
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot          # er-echo/
$originalPath = $env:Path
Push-Location $PSScriptRoot
try {
    if (-not (Get-Command cargo.exe -CommandType Application -ErrorAction SilentlyContinue)) {
        $cargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $env:USERPROFILE '.cargo' }
        $env:Path = "$(Join-Path $cargoHome 'bin');$env:Path"
    }
    $rustInfo = & rustc.exe -vV
    if ($LASTEXITCODE -ne 0) { throw 'Cannot determine the active Rust toolchain' }
    if ($rustInfo -match '^host: x86_64-pc-windows-gnu$') {
        $sysroot = & rustc.exe --print sysroot
        if ($LASTEXITCODE -ne 0) { throw 'Cannot determine Rust sysroot' }
        $selfcontained = Join-Path $sysroot 'lib\rustlib\x86_64-pc-windows-gnu\bin\self-contained'
        $assembler = Get-Command as.exe -CommandType Application -ErrorAction SilentlyContinue
        if ($assembler) {
            $binutils = Split-Path -Parent $assembler.Source
        } else {
            $binutils = Join-Path $env:USERPROFILE 'er-tools\binutils\mingw64\bin'
            if (-not (Test-Path -LiteralPath (Join-Path $binutils 'as.exe'))) {
                throw 'GNU Rust requires MinGW binutils (as.exe) on PATH'
            }
        }
        # Use the matching MinGW dlltool before Rust's copy, which may not find as.exe.
        if (Test-Path -LiteralPath $selfcontained) { $env:Path = "$selfcontained;$env:Path" }
        $env:Path = "$binutils;$env:Path"
    } elseif (-not ($rustInfo -match '^host: x86_64-pc-windows-msvc$')) {
        throw 'ER Echo requires an x86_64 Windows Rust toolchain'
    }
    $options = @()
    if ($AttackTrace) { $options += @("--features", "attack-trace") }
    & cargo.exe build --release --locked @options
    if ($LASTEXITCODE -ne 0) { throw "cargo build failed (exit $LASTEXITCODE)" }

    $dll = Join-Path $PSScriptRoot 'target\release\er_echo.dll'
    if (-not (Test-Path $dll)) { throw "dll not found: $dll" }
    $size = [math]::Round((Get-Item $dll).Length / 1KB, 1)
    Write-Host "[ok] built  $dll ($size KB)"
    if ($BuildOnly) { return }

    . (Join-Path $root 'tools\gamedir.ps1')
    try { $game = Get-ErEchoGameDir } catch { $game = $null }

    # 游戏在跑时 er_echo.dll 被映射，覆盖会失败：退回写 er_echo.new.dll，
    # 由 tools/swap_dll_on_exit.ps1 在退出后替换。
    if (-not $game) {
        Write-Host '[i] 没找到游戏目录，跳过拷贝（只编译）'
        return
    }
    # 只往「已经装好的」位置拷：插件布局 mods\ER-Echo\，或游戏根目录已有 er_echo.dll 的平铺布局。
    # 都没装（纯净游戏目录）就只编译、不往游戏目录扔文件 —— 安装用 ER-Echo-Setup.exe。
    $pluginDir = Join-Path $game 'mods\ER-Echo'
    $flat = Join-Path $game 'er_echo.dll'
    if (Test-Path -LiteralPath $pluginDir) {
        $live = Join-Path $pluginDir 'er_echo.dll'
    } elseif (Test-Path -LiteralPath $flat) {
        $live = $flat
    } else {
        Write-Host '[i] 游戏目录里没装 ER Echo（无 mods\ER-Echo\，也无 er_echo.dll），只编译不拷贝'
        return
    }
    $aiDir = Join-Path (Split-Path -Parent $live) 'mod\script'
    New-Item -ItemType Directory -Force -Path $aiDir | Out-Null
    Copy-Item -LiteralPath (Join-Path $root 'ai\096720_logic.luabnd.dcx') -Destination $aiDir -Force
    $staged = Join-Path (Split-Path -Parent $live) 'er_echo.new.dll'
    try {
        Copy-Item $dll $live -Force -ErrorAction Stop
        Write-Host "[ok] copied $live"
    } catch {
        Copy-Item $dll $staged -Force
        Write-Host "[warn] $live is locked (game running); staged to $staged"
        Write-Host "       restart with tools/swap_dll_on_exit.ps1 (it swaps the DLL after exit)"
    }
} finally {
    $env:Path = $originalPath
    Pop-Location
}
