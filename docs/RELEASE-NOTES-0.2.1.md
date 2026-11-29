# ER Echo 0.2.1 · 2026-11-29

修复了「角色导出」写回 `er_echo.ini` 时的 `bad escape \G` 错误。保留内置角色时，Setup 现在会按原样写入 Windows 路径。

已装 0.2.0 且遇到此错误的玩家，解压完整的 `ER-Echo-Setup-0.2.1.zip`，打开新包中的 `ER-Echo-Setup.exe`，在「角色导出」中导出所需角色并确认写入 INI 即可。

## Profile export fix

Setup now preserves Windows paths when it writes the built-in companion back to `er_echo.ini`. This fixes the `bad escape \G` error that could appear after the character JSON files had already been exported.

If you encountered this error in 0.2.0, extract the entire `ER-Echo-Setup-0.2.1.zip`, open the new `ER-Echo-Setup.exe`, export your characters from the Profiles tab and confirm the INI update.
