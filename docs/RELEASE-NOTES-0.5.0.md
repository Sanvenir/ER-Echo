# ER Echo 0.5.0 · 十人队伍 / Up to ten companions

原版和法魂版都可以带 **最多 10 名队友**，不含玩家。升级会保留已有出战人数和名单。新队伍默认带 3 人，候选不足时按实际人数出战。

## 安装与升级

仅限离线单人。退出游戏和托盘里的旧版 Setup，备份存档。完整解压 `ER-Echo-Setup-0.5.0.zip`，保留 `_internal` 目录。运行 `ER-Echo-Setup.exe`，选中原安装目录，点「一键配置」。手动升级请备份原配置，同时更新同一包内的 `er_echo.dll` 和 `mod/script/096720_logic.luabnd.dcx`。

## 如何带满 10 人

1. 在赐福打开「战友 → 队伍人数」，点到 10/10。再点一次会回到 0 并停止召唤。
2. 在「出战名单」里调整号位。同一角色可以出战多次，这些号位共享该角色的 AI 设置。
3. 返回后选「立即重新召唤」。如果显示 0/10 且没有候选，先在 Setup 的「队友档案」里勾选「游戏候选」。手动安装的玩家可以直接用「手动版导入」添加角色。

## 其他变化

- 1–3 人保留原生血条。4–10 人使用独立队伍面板，建议无边框窗口。头顶姓名仍受游戏原生显示数量限制。敌人生命倍率在 3 人时达到上限。
- 大队伍分圈站位，跟随和招手召回时给外圈队友留出空间。远处队友持续卡住时会尝试单独恢复，保留受伤状态。
- 导入时保留有效的武器强化和质变。换武器后重召可刷新武器自带战技，自定义战灰不会复制。
- Setup 可在当前加载配置中添加其他模组 DLL，改进了混装时的重装与卸载，并修复了 Windows 路径别名导致的活动档案识别问题。

## English

Vanilla and The Convergence support **up to ten companions** in addition to your character. Upgrades keep your lineup. New parties start with three companions or fewer if you have fewer candidates.

**Offline single player only.** Quit the game and the previous Setup from the system tray. Back up your save. Extract all of `ER-Echo-Setup-0.5.0.zip`, keep the `_internal` folder, run `ER-Echo-Setup.exe`, choose your existing installation and click **Set up ER Echo**. For manual upgrades, back up your configuration and update both the DLL and AI binder from the same ZIP.

At a Site of Grace, open **Comrades → Party size**, select up to 10, adjust **Party lineup** and choose **Resummon now**. Clicking past 10 disables summoning. Repeated profiles share AI settings. If there are no candidates, select **In-game candidate** in **Companion archives**, or use **Manual import** for a manual installation.

- Parties of four or more use a separate health panel. Borderless Windowed is recommended. Native overhead names remain limited. Enemy HP scaling caps at three companions.
- Larger groups form rings and have more space to regroup. A stranded companion can recover individually without a free heal.
- Imports retain valid weapon upgrades and affinities. Resummon after a weapon change to refresh its built-in skill. Custom Ashes of War do not transfer.
- Setup can add other mod DLLs to the active loader profile, better preserves existing entries during upgrades and removal, and recognises active archives across Windows path aliases.

| 文件 / File | 用途 / Use |
|---|---|
| `ER-Echo-Setup-0.5.0.zip` | 推荐，含完整运行库 / Recommended Windows installer with runtime |
| `ER-Echo-0.5.0.zip` | 原版手动安装 / Manual install for vanilla |
| `ER-Echo-0.5.0-ESD-fallback.zip` | 仅限原版赐福缺少战友入口时 / Only for a missing Comrades entry in vanilla |
| `release-checksums.txt` | 文件大小与 SHA-256 / Sizes and SHA-256 hashes |
