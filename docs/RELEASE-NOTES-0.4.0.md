# ER Echo 0.4.0 · 2026-12-13

**安装或升级**　仅限离线游玩。退出游戏和托盘中的旧版 Setup，备份存档，完整解压 `ER-Echo-Setup-0.4.0.zip`。运行 `ER-Echo-Setup.exe`，选择原安装目录，点击「一键配置」。本次同时更新了 DLL 和 AI 文件。

## 本次更新

- **战斗与跟随**　队友短暂看不见敌人时会尝试找回视野。平时离玩家超过 7 米就跟上，交战时最远可离开 22 米。归队途中被打断会重新寻路，在 7 米外卡住约 5 秒会尝试单独传送归队。
- **队伍治疗**　玩家或队友生命值降至 60% 及以下时，附近装备圣印记、记忆了合适范围治疗祷告且满足施法条件的队友会尝试靠近施救。召回、搜索和指定目标指令优先。
- **队伍显示和声音**　左侧显示每名队友的名字与独立血条，近处的队友头顶显示姓名。Setup 的「仅刷新外观」也会读取存档音色，重新召唤后生效。
- **远程战斗**　队友会检查法术属性要求，并尝试用合适的法术或弓弩攻击看得见但走不到的敌人。兼容的弩箭会自动补充。
- **阵亡补召**　每名队友独立计时，可在赐福「战友」菜单切换 1 分钟或立即补召。等待补召期间保持敌人血量倍率，避免队友倒下和归队时反复调整敌人血量。

## English

**Install or update** — For offline play only. Exit the game, quit the previous Setup from the system tray and back up your save. Extract the entire `ER-Echo-Setup-0.4.0.zip`, run `ER-Echo-Setup.exe`, select your installation and click **Set up ER Echo**. This update changes both the DLL and the AI files.

- **Combat and following** — Companions try to regain sight of briefly obscured enemies. They follow beyond 7 metres and can fight up to 22 metres away. Interrupted followers retry their route. A companion stuck more than 7 metres away for about 5 seconds while returning can warp back individually.
- **Party healing** — When you or a companion drop to 60% HP or less, a nearby companion with a sacred seal and a usable area heal can move closer and cast it. Recall, search and focused attack orders take priority.
- **Party display and voices** — Each companion has a name and health bar on the left, plus a nameplate at close range. Refreshing appearance in Setup also imports the character's voice. Resummon to hear the change.
- **Ranged combat** — Companions check spell requirements and try suitable spells or bows and crossbows against visible enemies they cannot reach. Compatible bolts replenish automatically.
- **Resummoning** — Each fallen companion has an independent timer. Choose one minute or immediate resummoning in the Comrades menu at a Site of Grace. Enemy HP scaling stays constant while a companion awaits resummoning.

| 下载文件 / File | 用途 / Use |
|---|---|
| `ER-Echo-Setup-0.4.0.zip` | 推荐安装包，含完整 Windows 运行库 / Recommended Windows installer |
| `ER-Echo-0.4.0.zip` | 原版手动安装 / Manual installation for vanilla |
| `ER-Echo-0.4.0-ESD-fallback.zip` | 原版赐福缺少「战友」入口时使用 / Optional fallback for a missing Comrades menu in vanilla |
| `release-checksums.txt` | 文件大小与 SHA-256 / File sizes and SHA-256 hashes |
