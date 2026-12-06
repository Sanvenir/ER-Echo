# ER Echo 0.3.0 · 2026-12-05

修复队友自动拾取造成的周期性卡顿，并新增队友档案管理。

- 队友仍会走向并拾取附近的地图道具和尸体战利品。扫描改用游戏原生道具列表，日志、队伍与档案写入在后台处理。
- Setup 可以管理原版和法魂版的队友档案。可切换档案、选择游戏候选、刷新角色外观、花费队友卢恩升级，以及查看并装备已拥有的物品与法术。出战队友会记录玩家获得的卢恩和装备。
- 赐福「战友」菜单支持为单名队友复制玩家当前的武器、防具和法术，也可以恢复该队友的档案配置。
- 队友召唤时去掉仿身泪滴的银色材质，等防具模型装配好再显形，减少默认装备闪现。队友也会对玩家的动作、战斗和营地状态作出反应。
- Setup 关闭窗口后可从系统托盘重新打开。法魂版卸载可识别旧 Setup 写入、之后改过引号格式的 me3 条目。

安装或升级时，请从本页 **Assets** 下载 `ER-Echo-Setup-0.3.0.zip`。先退出游戏并备份存档，再完整解压，运行包里的 `ER-Echo-Setup.exe`。升级时沿用原安装目录，点击「一键配置」。支持 Steam 版《艾尔登法环》1.17.2，仅限离线游玩。

## English

This release fixes recurring stutter from companion auto-loot and adds companion archives.

- Companions still walk to and collect nearby map items and enemy drops. Item scans use the game's native item lists, and logging, roster saves and profile saves run in the background.
- Setup manages separate companion archives for vanilla and The Convergence. Switch archives, choose in-game candidates, refresh appearances, spend companion runes to level up, and browse or equip owned gear and spells. Active companions record runes and equipment the player acquires.
- Use the Comrades menu at a Site of Grace to copy the player's current weapons, armour or spells to one companion, or restore that companion's profile loadout.
- Companions appear without the Mimic Tear's silver material once their armour models are ready. They also react to player actions, combat and camp activity.
- Closing Setup keeps it available in the system tray. The Convergence uninstall recognises older Setup-managed me3 entries after changes to their quoting.

Download `ER-Echo-Setup-0.3.0.zip` under **Assets**. Exit the game, back up your save, extract the entire archive, and run the included `ER-Echo-Setup.exe`. For an upgrade, select your existing installation and click **Set up ER Echo**. Requires ELDEN RING 1.17.2 on Steam for offline play.

## Release files

| File | Use |
|---|---|
| `ER-Echo-Setup-0.3.0.zip` | Recommended installer with the complete Windows runtime |
| `ER-Echo-0.3.0.zip` | Manual installation for vanilla |
| `ER-Echo-0.3.0-ESD-fallback.zip` | Optional fallback if the Comrades entry is missing at a Site of Grace in vanilla |
| `release-checksums.txt` | SHA-256 hashes and file sizes |
