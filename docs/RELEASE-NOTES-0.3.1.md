# ER Echo 0.3.1 · 2026-12-06

- 修复在赐福选择「立即重新召唤」后，队友出现却站着不动的问题。重召会清除上一队的指令，并避免坐火补召重复生成队伍。
- 队友出生时会在玩家身边分散落位，目标间距约 1–2 米，实际距离随地形变化。
- Setup 的「队友档案」页新增「刷新进度」，可直接查看游戏里刚获得的卢恩。编辑期间获得的卢恩和物品会在保存加点时一并保留。

**安装或升级**　退出游戏和托盘中的旧版 Setup，完整解压下方的 `ER-Echo-Setup-0.3.1.zip`，运行 `ER-Echo-Setup.exe`。升级时选择原安装目录，点击「一键配置」。

## English

- Fixed companions standing still after selecting **Resummon now** at a Site of Grace. The new squad starts with its previous orders cleared, and resting no longer queues a second squad during resummoning.
- Companions spawn around the player with separate positions roughly 1–2 metres apart. Terrain can change the final spacing.
- Use **Companion archives → Refresh progress** in Setup to see newly earned runes. Saving attribute changes preserves runes and items earned while the editor was open.

**Install or update** — Exit the game and quit the old Setup from the system tray. Extract the entire `ER-Echo-Setup-0.3.1.zip` archive below and run `ER-Echo-Setup.exe`. To update, select your existing installation and click **Set up ER Echo**.

| 下载文件 / File | 用途 / Use |
|---|---|
| `ER-Echo-Setup-0.3.1.zip` | 推荐安装包，含完整 Windows 运行库 / Recommended Windows installer |
| `ER-Echo-0.3.1.zip` | 原版手动安装 / Manual installation for vanilla |
| `ER-Echo-0.3.1-ESD-fallback.zip` | 原版赐福缺少「战友」入口时使用 / Optional fallback for a missing Comrades menu in vanilla |
| `release-checksums.txt` | 文件大小与 SHA-256 / File sizes and SHA-256 hashes |
