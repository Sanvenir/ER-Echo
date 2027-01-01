# ER Echo v0.6.0-preview.1 · 和队友说话 / Talk to your companion

**仅限离线单人。** 下载下表中的完整安装包即可体验中文语音。包内已带 Python 和本地语音识别模型，语音默认关闭。

| 下载 / Download | 用途 / Use |
| --- | --- |
| `ER-Echo-Setup-0.6.0-preview.1.zip` | 推荐下载，Windows x64 完整安装包 / Recommended Windows x64 installer with voice runtime |
| `release-checksums.txt` | 可选，用于核对下载文件的 SHA-256 / Optional SHA-256 verification |

## 安装与升级

1. 备份存档，退出游戏和托盘里的旧版 Setup。将 ZIP 完整解压到新的可写目录，保留 `_internal`。运行 `ER-Echo-Setup.exe`，选中原游戏目录，点「一键配置」。
2. 在「语音助手」点「检查环境」，勾选「启用语音」，选择出战号位。首次默认一号，已有单人授权会保留。可以给队友取个称呼，例如“小月”，不改存档角色名。
3. 本地短令按住 **F3** 说话，松开提交。想自由对话，请安装并登录 [DeepSeek Harness（DSH）](https://www.deepseek.com/harness/)，选「DSH 对话」和「自由对话」，允许分享转写。中文播报可单独开启。
4. 点「启动游戏」，进档并让所选队友出战。**F2** 切换麦克风静音，**F3** 可临时按键说话。退出游戏时语音自动关闭。

## 这次可以试什么

- **战斗中改令**　试说“小月，别追了，撤回来跟着我”。停手会持续到你允许自由战斗、明确要求攻击或本次接管结束。只说“回来一下”则是一次归队。
- **约定治疗**　给队友装备合适的治疗祷告和圣印记，试说“我血量掉到四成就帮我治疗”。队友会尝试靠近施法，并根据目标的实际血量变化判断是否生效。
- **导入和恢复队友**　在「队友档案」选中档案，点「导入角色…」即可批量添加新角色。恢复已删除的队友时，默认保留原成长、装备和候选状态。原存档中仍有该角色时，也能选「从存档导入」。
- **多队友指挥**　语音对话一次绑定一名队友。通过游戏 MCP，可对多名已授权的队友分别或同时下令。让客户端读取解压目录的 `AGENTS.md` 即可开始配置。仅安装排障无需授予游戏控制权。

**隐私与用量**　语音在本机识别。分享转写后，DSH 会收到转写文字和可见战况。持续拾音可能包含旁人的谈话。自主战术即使在你沉默时也可能消耗模型额度。开阔感知可能提前发现附近的隐藏敌人。

**预览范围**　重点测试原版 ME3 离线单人，法魂本轮仅验证安装。若手动运行 Python 遇到临时目录权限错误，请从完整解压的 Setup 启动语音。无回应时先确认所选号位已出战、麦克风未静音，再查看包内 `Voice-Setup.md`。反馈时请注明游戏版本、出战号位、收音模式和当时的动作，无需发送存档、密钥或私人录音。

---

## English

**Offline single player only.** For Mandarin voice control, download `ER-Echo-Setup-0.6.0-preview.1.zip` for Windows x64. It includes Python and a local speech recognition model. Voice is off by default.

1. Back up your save. Quit the game and exit the old Setup from the system tray. Extract the entire ZIP into a new writable folder, keeping `_internal`. Run `ER-Echo-Setup.exe`, choose your existing game folder and click **Set up ER Echo**.
2. In **Voice Assistant**, click **Check environment**, select **Enable voice** and choose a party slot. New setups default to slot 1. Upgrades keep an existing single-slot grant. An optional nickname leaves your saved character’s name unchanged.
3. Hold **F3** for local commands. For hands-free conversation, install and sign in to [DeepSeek Harness](https://www.deepseek.com/harness/), choose **DSH chat → Hands-free** and allow transcript sharing. Chinese speech playback is optional.
4. Click **Launch game**, load your save and summon the selected companion. **F2** toggles microphone mute. **F3** remains available for push-to-talk. Voice closes with the game.

**What to try**

- Call off a pursuit and ask your companion to stay close. A ceasefire lasts until you allow combat, give an attack order or end the session. A simple recall only brings them back once.
- Equip a healing incantation and a sacred seal, then ask for healing at 40% HP. Your companion can move into range and check whether the target gained HP.
- Use **Companion archives → Import characters…** to add several characters or restore deleted companions. Restoration keeps their previous progress, gear and candidate settings. Choose **Import from save** to use the original character’s current level and gear.
- Voice binds to one companion. The game MCP supports individual and group orders for multiple authorized companions. Have your client read `AGENTS.md` in the extracted folder. Installation diagnostics need no gameplay access.

**Privacy and usage**　Speech recognition runs locally. With sharing enabled, DSH receives transcripts and visible battle context. An open microphone may capture bystanders. Autonomous decisions can use model credits even while you’re silent. Open perception may reveal nearby hidden enemies.

**Preview scope**　Playtesting focused on vanilla ME3. The Convergence received installation checks only. If running Python manually causes a temporary-folder permission error, launch voice from the extracted Setup. For missing responses, check the selected slot and microphone mute, then see `Voice-Setup.md`. When reporting issues, include the game edition, party slot, listening mode and action. Please keep saves, credentials and private audio out of reports.
