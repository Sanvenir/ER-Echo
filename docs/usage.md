# 艾尔登回响 · 使用指南（离线 · 单人）

> 目标：把**你另一个存档里的角色**召唤成同伴。外观/装备/等级来自那个存档，
> 默认由游戏原生 AI 控制战斗和跟随。接入 Agent 后，仅被接管的队友等待 Agent 的行为指令。

## 从 Setup 开始

1. 打开 `ER-Echo-Setup.exe`，选择原版的 `ELDEN RING\Game` 或法魂版的 `ConvergenceER` 目录。
2. 点击「一键配置」。首次导入时，Setup 按所选游戏目录扫描存档并建立队友档案。原版读取 `ER0000.sl2`，法魂读取 `ER0000.cnv`、`ER0000.cnv.co2` 或该法魂启动配置指定的文件名。缺少匹配存档时使用内置队友。需要扫描其它位置时，可以在「高级设置」选择额外的存档文件或目录，Setup 会按游戏目录分别记住这个位置。原版缺少可用加载器时会下载官方便携版 me3。
3. 点击「启动游戏」。之后可直接从 Setup 启动同一个安装。

关闭 Setup 窗口会将它收进 Windows 通知区域。点击托盘图标或再次打开 `ER-Echo-Setup.exe`，都会唤回同一个窗口。要结束应用，右键托盘图标并选择「退出」。

Setup 启动时会检查运行权限和所选位置的写入权限。顶部出现权限提示时，点击旁边的「?」查看对应的解决办法。

**与队友自由对话**　完整语音包可在「语音助手」先独立试音或试聊。安装好游戏插件后，在「安装 / 配置」或「语音助手」勾选「启用语音」，点「启动游戏」。首次默认控制一号。可在「语音助手」选择其他出战号位，填写一个对话称呼，如“小月”。不改存档里的角色名。开关默认关闭，按游戏目录记住。以后只需点「启动游戏」。

选择「DSH 对话」和「自由对话」，勾选「允许向 DSH 分享语音转写」后，所选队友出战时开始持续收音。模型能看到玩家周围 35 米内未交战的敌人，可能提前发现隐藏敌人。自主模式下，即使不说话也可能消耗模型额度。需要按键说话时可按住 F3 说「一号回来」，松开看回执。F2 静音或恢复，输入 `/quit` 可提前结束语音，本局不会自动重开。退出游戏会自动关闭随游戏启动的语音和 Bridge。取消勾选会保留授权，下次只启动游戏。详见[配置与排查](voice/setup.md)和[语音指令](voice/start.md)。

在「队友档案」里可以用队友自己的卢恩加点，也能更换武器、防具、护符和法术。在游戏中实际出战的队友会记录玩家新获得的卢恩和装备。用新版 Setup 一键配置并启动游戏后，可以在游戏运行时编辑队友、勾选候选或切换档案。下一次召唤新队伍会读取最新设置。队友还在场时可通过赐福重召，或先按 F7 收回、再按 F8 召唤。

编辑队友时，先选装备分类和栏位，再从「已拥有」列表选物品预览。右侧显示所选版本的游戏内图片和介绍。点击「装到此栏」，再点击「保存」写入队友档案。各页的「?」可以打开该页的操作说明。

**换武器后点「赐福 → 战友 → 立即重新召唤」**，让队友使用新武器自带的战技。队友出场时，游戏会按左右手各三个栏位生成实际装备。武器 ID 中的质变和有效强化等级会保留，另装的战灰不会随档案复制。若当前游戏版本有该武器和质变，但缺少对应的强化等级，队友会临时使用同质变的 +0 武器，档案里的 ID 保持原值。

原版和法魂版都能带 **最多 10 名队友**，不含玩家。新队伍默认 3 人，候选不足 3 人时按实际人数出战，更新后保留原有队伍。想带满 10 人，在「赐福 → 战友 → 队伍人数」点到 10/10，再到「出战名单」选角色，返回点「立即重新召唤」。

若显示「战友（0/10）」，点进去看第一项。有「队伍人数」时直接调高人数并重召。若菜单提示添加队友，在 Setup 的「队友档案」勾选「游戏候选」，手动版则用「手动版导入」，无需重装。详见[安装与排查](INSTALL.md)。

在「游戏候选」栏勾选要带进游戏的队友。下次召唤新队伍时，赐福菜单会更新候选名单。取消勾选后仍可在 Setup 编辑该队友。选择一名或多名队友后，可以用「删除所选队友」将他们从当前档案移除。

### 队友血条、出生站位和召回

| 队友人数 | 左侧血条 | 召唤时的站位 | 招手或跟随时的归队距离 |
|---|---|---|---|
| 1–3 | 游戏原生血条 | 沿用原站位 | 3.5 米 |
| 4–6 | 独立窗口队伍条 | 围绕玩家站一圈 | 4.5 米 |
| 7–10 | 独立窗口队伍条 | 分散在内外两圈 | 5.5 米 |

站位按出战人数安排。墙壁、斜坡等地形会改变实际落点。归队距离按**当前存活人数**调整，队友与玩家的高差还需在 3.5 米以内。使用「过来」（Beckon）时，所有存活队友到位后，全队恢复自主行动。

带 4 人以上建议使用**无边框窗口**。画面左侧按号位显示存活队友的名字、血条和剩余生命百分比。切到其他窗口、打开置物包或坐在赐福时，队伍条会暂时隐藏。近处队友头顶只显示姓名，能同时显示的姓名板数量受游戏原生界面限制。

### 管理队友档案

**添加新角色或恢复已删除的队友**

1. 打开「队友档案」，从下拉框选中要补充的档案。还没有档案时，先点「新建并扫描存档」。
2. 点「导入角色…」。Setup 会扫描当前游戏版本的存档，以及「高级设置 → 额外存档位置」指定的文件或目录。已登记的角色会跳过，包括未勾选「游戏候选」的队友。
3. 勾选一名或多名角色。已删除的队友默认恢复删除前的成长和装备。如果原游戏存档里还有这个角色，也可以改选「从存档导入」，使用存档中的等级、属性和穿戴装备。
4. 确认导入后，新角色会自动勾选「游戏候选」，恢复的队友保留原勾选状态。导入只更新所选档案。要让游戏切换到这份档案，点「使用此档案」。

**删除整份档案**

退出游戏后，从下拉框选择档案，点旁边的「删除档案」可永久删除这份档案及其中的队友、成长与出战名单。删除正在使用的档案后，可以选中另一份并点击「使用此档案」，也可以从游戏存档新建一份。

**刷新外观与查找档案**

「仅刷新外观」按导入时的存档、槽位和角色名更新捏脸、体型和声音，保留队友的等级和装备。旧档案没有声音数据时，队友使用该体型的默认声音。要从当前游戏存档重新建立一整份队友档案，请用「新建并扫描存档」。

档案默认保存在 `%LOCALAPPDATA%\ER-Echo\archives`。默认目录不可写时，Setup 会依次尝试 Roaming、LocalLow（通常是 `%USERPROFILE%\AppData\LocalLow\ER-Echo\archives`）和游戏目录里的 `ER-Echo-data\archives`。

游戏会在队友生成时选定声音。刷新后如果队友已经在场，请解散再召唤。已刷新过的档案保留存档里的原始音色序号，升级后无需再刷新。

## 0. 手动安装前置

- 正版 1.17.2 + ModEngine2（`launchmod_eldenring.bat` 启动，EAC 关闭、离线）；
  用 `ER-Echo-Setup.exe` 装的话，同一页的「一键启动游戏」会按目标和加载器自动选对启动器
  （原版 + ME2 → `mods\ER-Echo\launch-er-echo*.bat`，原版 + me3 → `er-echo.me3`，
  Convergence → me3 + `convergence*.me3`）
- 手动版 ME2 在游戏根目录放置 `er_echo.dll`、`er_echo.ini`，在 `config_eldenring.toml` 的 `external_dlls` 里加入 DLL，并挂载随包的 `mod` 目录，加载 AI 和赐福菜单。
- 仅在使用命令行导出或调试脚本时需要 Python 3。
- 从零安装 / 换到另一台机器 / 自检：[INSTALL.md](INSTALL.md)（`er-echo\tools\doctor.ps1` 一键预检）
- 菜单语言（跟随游戏 / 中/繁/英/日/自定义）：[i18n.md](i18n.md)，`er_echo.ini` → `[i18n] language=`；
  安装器「安装 / 配置」页的「游戏内菜单语言」下拉框会直接写这一项

## 1. 导出「另一个存档」的角色

有两条路，**推荐 B（离线解析 .sl2）**——不需要切号，也不要求那个存档能进游戏。

### A. 运行时导出（要能进那个档）

```powershell
# ① 游戏里切换到目标存档（读档完成、能走动）
# ② 让 DLL 导出一份运行时档案
cd "D:\...\ELDEN RING\Game\er-echo"
python tools\ipc_client.py dump_profile

# ③ 把 dump 转成 profile
python tools\dump_to_profile.py "..\er_echo_profile.json" -o tools\profile.slot2.json --name "Slot 2"
```

### B. 离线解析 `.sl2`（推荐，不用切号）

有图形界面和命令行两种，功能一样：

```powershell
# 图形界面（推荐给不想记参数的人）：
#   双击 build 出来的 dist\tools\ER-Echo-Setup\ER-Echo-Setup.exe →「高级设置」→「角色导出」
#   （onedir 版，整个文件夹一起拷；支持中文/English，导出后可直接写入 er_echo.ini）
# 或从源码跑： python tools\profile_export_gui.py
```

```powershell
cd "D:\...\ELDEN RING\Game\er-echo"

# 列出当前账号存档里所有角色（槽位 / 等级 / 名字 / 装备）
python tools\export_profile_from_save.py --list

# 列出某个「隔离」的旧存档（目录名随便，比如 "... - 副本"）
python tools\export_profile_from_save.py --save "%APPDATA%\EldenRing\<SteamID> - 副本\ER0000.sl2" --list

# 导出全部可解析角色到 tools/from_save/
python tools\export_profile_from_save.py --save "...\ER0000.sl2" --all -d tools\from_save

# 只导出某个槽
python tools\export_profile_from_save.py --save "...\ER0000.sl2" --slot 2 -o tools\profile.slot2.json
```

原理：PC 版 `.sl2` 是**明文 BND4**，前 10 个 entry 是角色槽（`0x10 MD5 + 0x280000` 数据）。
解析器在槽数据里定位四块：

| 数据 | 定位方式 |
|---|---|
| 等级/属性/名字 | 8 个 u32 属性 + ER 硬约束 `level == sum(stats) - 79` + 角色名 UTF-16 |
| HP/FP/耐力上限 | PGD `+0x0C / +0x18 / +0x28`（引擎算好的最终值，直接抄，不用按属性重算） |
| 外观 FaceData | `ffffffff FACE 04000000 20010000` + 276 字节（0x12F 块） |
| 装备 22 槽 | FaceData 前 0xA8 处的 22×i32 表（旧版本有偏移，会就近搜索校验） |
| 记忆法术 14 槽 | PGD `+0x93B4`，14 × `(id, charges)`；**不带这张表，队友就不会施法**（见 §3.1） |

`magic` 字段需要 `Magic` 参数表做校验：进游戏跑一次 `python tools\ipc_client.py dump_magic`
会生成 `er_echo_magic.json`，导出器自动找它（也可 `--magic-ids` 指定）；没有也能导，
只是退回「id 落在法术区间」的弱校验。

导出结果与运行时 dump 逐字节对比（同一角色，游戏里正好登录着 May）：

```
level 6 = 6    stats 8/8    equipment 22/22
face payload 276B 一致
hp 396/396   fp 95/95   stamina 94/94   ← 全部一致
```

自检命令（游戏里登录着对应角色时）：

```powershell
python tools\ipc_client.py dump_profile --wait 2
python tools\diff_profile.py er_echo_profile.json tools\from_save_account\sl2\slot1_May.json
# → ALL MATCH；退出码 0，可直接当回归测试
```

已知限制：2024 年的旧存档里个别角色（如 lvl 227 的 "Sanvenir"）装备表用了不同编码，
会被标记 `incomplete` 并跳过；名字/等级/脸仍能读出来。
Setup 会按所选版本的参数表校验装备，识别武器 ID 中的强化等级，保留质变。旧档案缺少装备时，可用「新建并扫描存档」另建一份档案进行核对。只有找不到对应参数表时，命令行工具才会用防具的编号范围等条件排除读错的装备。

同一个账号目录下可能有好几份存档，都能直接解析（不需要是「当前登录」的那份）：

| 文件 | 含义 |
|---|---|
| `ER0000.sl2` | 主存档 |
| `ER0000.sl2.bak` | 主存档自动备份 |
| `ER0000.cnv` / `ER0000.cnv.co2` | Seamless Coop 存档 / 备份 |
| `ER0000.mod` | 某些 mod 的独立存档（可能是旧编码，装备表可能读不出） |

> 你也可以用 Smithbox/存档工具离线抠 FaceData，但本脚本一条命令就能批量导出，且字段与 DLL 完全对齐。

## 1.5 让 ME2 加载游戏内 UI 的 ESD

`config_eldenring.toml` 里 `[extension.mod_loader]` 的 `mods` **不能是空数组**，否则
ME2 不会加载 `mod/` 下的松散文件（`mod/script/talk/m00_00_00_00.talkesdbnd.dcx` 就进不去，
坐火看不到「战友」）：

```toml
[extension.mod_loader]
enabled = true
loose_params = false
mods = [
  { enabled = true, name = "er-echo", path = "mod" },
]
```

改完重启游戏。日志里 ESD 不会单独报错；如果菜单没有「战友」，先确认这一项。

> 默认（`nested_menu=true`）部署的是**原版** ESD，二级菜单由 DLL 运行时注入；
> 只有 `nested_menu=false` 的根列表 fallback 才依赖 `mod/script/talk` 里的补丁 ESD。

## 2. 配置 `er_echo.ini`

```ini
[clone]
; 第 i 个克隆体用第 i % n 个档案
profiles=er-echo/tools/profile.test_face.json,er-echo/tools/profile.slot2.json
auto_apply=true
apply_stats=true
; 队友伤害修正 = 玩家褪色者：摘掉拟态泪滴行上的灵体削弱 spEffect（296000/20297000），
; 不修改 SpEffectParam 行本身，所以不会连带强化玩家用其它骨灰召出来的灵体
player_damage=true
; 玩家升级时队友跟着升：按玩家这次的属性增量追给所有已加载档案，并写回 profile JSON
auto_level=true

[combat]
; 友伤初始默认值只在首次生成队伍配置时生效
; 之后在赐福菜单「战友 → 友伤」里点到的状态会持久化到 roster 文件，优先于这里
friendly_fire=false
; 友伤倍率：0.2 = 玩家/队友互相只造成 20% 伤害。只影响「对玩家类目标」的伤害，
; 打普通敌人仍是 100%；POISE/削韧不缩放
friendly_fire_rate=0.2

[gift]
; 丢装备给队友：置物包「放置」武器/防具/护符 → 最近的在场队友换上并保存到队伍配置
; 详见 3.2.1；丢弃/出售也会触发，存仓库/强化/箭矢消耗已排除
gift=true
gift_max_distance=40
gift_write_profile=true
gift_ground_check=true
; 交付并换装成功后播放捡拾动作；0 = 不播放
gift_animation=60071

[balance]
; 战友模式：按当前出战的战友人数补正**敌人**的生命上限（默认开）
; 0 人 = 不补正；1 / 2 / 3 人 = 下列倍率；超过 3 人按 3 人算
enemy_hp_scaling=true
enemy_hp_rates=1.5,1.8,2.0

[summon]
; 默认列出离群野狼的 3 行，额外号位由 DLL 自动补齐
buddy_rows=23200000,23200001,23200002
; 把「拟态泪滴本体」这一行 BuddyParam 整行复制过去（跟随/掉队全靠它）
buddy_copy_from=20700001
buddy_npc=100000010
buddy_think=100000010
buddy_init=26050
buddy_follow=0
; 召唤请求用的 trigger spEffect（留空 = 取 buddy_rows 第一行自己的，现在是 232000）
; summon_trigger=232000
; 跳过「召唤石范围」限制（dead zone 的原凶）：把全表 activate_range 抬到 9999
stone_range=9999
; 每帧把管理器的范围/冷却门禁位强行置真（物品可用性由引擎重算，真正管用的是下面这条）
summon_anywhere=true
; 允许已有召唤物时再召（原版一次只能一队）
multi_summon=true
; 去掉灵体的蓝白虚影（spEffect 295000 普通 / 295200 傀儡 / 295190 灵体着色）
no_spirit_glow=true
glow_speffects=295000,295200,295190

[tuning]
follow_distance=35.0
; 掉队只告警（DLL 自己传送已实测不可行，见 implementation-log §14.6）
auto_recall=false
; 掉队保底：全体都 >150 m 且持续 15 s → 解散重召（引擎不配合时退化成「补一队」）
lost_resummon=true
lost_distance=150
lost_seconds=15

[ai]
; 同伴无限蓝：施法要 FP，每帧顶回上限（否则放两下就退化成平砍）
infinite_fp=true
; 权重落到哪几行（0 = 不写）。think 默认拟态泪滴本体行，set_weights 开箱即用；
; 行为概率表（NpcAiBehaviorProbability）对 player 型 AI 的槽位语义还没证实，默认不动
think_row=100000010
behavior_row=0
npc_row=0
; 5 个 AI 预设共用一组 NpcThinkParam 行，相同预设的队友共用同一行
teammate_think_rows=100000020,100000030,100000040,100000050,100000060
; 打开置物包时停止同伴移动，关闭后恢复
menu_stop=true
; 减少同伴在玩家身边的局部避让，保留正常导航、跟随和战斗
reduce_avoidance=true
; 队友延迟 1–2 秒跟做，循环姿势随玩家收势，挨打的队友单独中断
gesture_sync=true
; 非战斗随机走动/表情、友伤连续受击还手、玩家死亡和战斗胜利反应
autonomy=true
; 队友自动拾取附近的地面道具和尸体战利品
auto_loot=true

[debug]
; 闪退排查：关掉事件召唤 / 灵体摘除 / 木桩 / 调试生成
safe_mode=false
; 每 30 秒往日志里打一条紧凑状态
auto_status=true

[i18n]
; 赐福菜单文案：默认 game（跟随游戏文本语言）；auto = 跟 Windows 显示语言
; 也可以写死 zh-CN / zh-TW / ja / 自定义；自定义语言用 er_echo_i18n.ini 覆盖
; 安装器「安装 / 配置」页有「游戏内菜单语言」下拉框，改完立即写入本文件
language=game
```

- `language` 只影响 mod 注入的那几行菜单字。**默认 `game`** = 和游戏「文本语言」一致
  （Elden Ring 的语言由 Steam 的 per-game 语言决定），这样不会因为字体缺字显示方块；
  想固定中文就写 `zh-CN`。`er_echo.log` 里 `i18n: language=... (source=...)` 是实际生效值。

- `buddy_rows` 默认列出**离群野狼的骨灰**使用的 3 行。原版和法魂版都会自动用空闲的 `BuddyParam` 预留行补齐额外号位，无需手填 10 个编号，也不会额外占用其他可召唤骨灰。出战人数在赐福设置。
- `buddy_copy_from=20700001` 是关键：只改 npc/think/init/follow 不够，**整行复制**
  才会把「跟随/掉队传送」这套骨灰行为一起带过来（实测掉队 42 m 后引擎自己拉回到 1 m）。
- `summon_trigger` / `stone_range` / `summon_anywhere` / `multi_summon` 都是为了
  **不经过骨灰物品**就能召唤（细见 implementation-log §15）：F8 直接写
  `request_summon_speffect_id`，区域/召唤石/冷却/「已有一队」全不参与。
- `summon_events=true`：**坐火 / 传送 / 复活 / 重进游戏**之后自动召唤一队
  （真正的「篝火菜单项」要改 ESD/前端，见 §15.6；这里是事件驱动的等价物）。
  坐火是**坐下那一刻**排程（世界刷新也在那时做），约 2.5 秒后出人。
  诊断：`python tools\ipc_client.py event_probe`。
- `no_spirit_glow` 改的是 spEffect，不是 `regulation.bin`；`glow_speffects` 可以按需增减。
- `player_damage=true` 会从 **拟态泪滴的 NpcParam 常驻槽**（100000010 / 133201000）里去掉
  `296000`（对敌/对玩家伤害 ×0.25、受伤 ×0.5、削韧 ×0.05）和 `20297000`（受伤削韧 ×0.5），
  并在每 15 帧兜底从场上克隆体身上摘掉；改完后队友的伤害/受伤/削韧倍率都是 1.0（= 玩家褪色者）。
  没有修改 `SpEffectParam` 行，所以其它骨灰的削弱保持原样；`damage_probe` 可验证。
- `auto_level=true`：玩家在赐福升级后，DLL 读取等级 / 8 维属性 / HP·FP·耐力基础上限的增量，
  把同样的加点追给 `profiles` 里的**每一份**档案（不只是当前出场的那几个），
  然后写回各自的原 JSON 文件；场上克隆体立刻重写等级/属性。写盘失败只告警，内存里的档案仍然跟升。
  读档 / 切号（等级下降）不会触发；`level_status` 可看基线和每份档案的路径。
- `teammate_think_rows` 默认提供 5 行，供均衡、近战、法术、守护和激进预设使用。旧版默认的 3 行会自动补齐。不同号位选用同一预设时共用对应的 `NpcThinkParam` 行，仍各自使用档案里的装备和记忆法术。DLL 在游戏运行时复制基准行 `think_row`，再调整 `aggression / guard_rate / target_switch`。每名队友的 `spell_rate` 单独控制可用的记忆槽数量。
  手改数字 / 清除设置：`set_teammate_ai --args '{"slot":0,"inherit":true}'`，或直接删掉
  profile JSON 里的 `ai` 段。
- `menu_stop=true`：置物包打开时，立即对本 mod 的克隆体设置原生
  `disabled_movement`，停止移动输入；关闭菜单后恢复介入前的标志。不冻结 AI、动画或物理，
  也不影响玩家、敌人和其它骨灰。用 UI 状态 31/32 检测置物包，Start 根菜单、表情栏和装备页可以继续走动。
  `movement_status` 可看当前状态。
- `reduce_avoidance=true`：在全局和队友使用的 `NpcThinkParam` 行设置 `disable_local_steering=1`，
  减少队友靠近玩家时的绕行，保留导航、跟随和战斗。该字段通常在下次召唤时生效。
- `gesture_sync=true` 开启表情跟做。玩家实际开始普通表情后，每名落地的队友各自延迟 1–2 秒跟做。单次动作自然播完。玩家一直坐着，队友也会一直坐着。玩家起身时，已坐下的队友按原速起身，尚未坐下的取消跟做。队友在做表情时受击会立即中断自己的动作，其他队友继续保持。在收势期间收到的新表情会等该队友起身后再播放。已经交战的队友优先战斗。
  玩家坐着时，游戏有时会将下一次表情输入用于起身。此时队友跟着收势，等玩家真正做出下一个表情才会跟做。
  锁定敌人时使用 Points Forwards（向前指），全队会追击发令时锁定的敌人。随后解除锁定仍会继续追击；锁定另一名敌人并再次指向可以换目标，招手可以召回。目标死亡或离场后，队友恢复自主行动。未锁定时，Points Forwards 会让队友沿发令时玩家角色面朝的方向搜索，前方导航点最远 30 米。转动镜头不会改变指挥方向。如果远处的目标无法寻路，每名队友会沿同一方向寻找较近的可达点，前方没有可达点时原地等待。发现前方敌人后，队友会靠近，用当前武器攻击，再按自己的战斗 AI 继续交战。再次指向前方会更新搜索方向。
  未锁定目标的搜索持续 20 秒。「过来」（Beckon）可随时打断搜索和追击，所有存活队友进入上表所列的归队距离后恢复常规 AI。
  这两条指令都能在 Start 菜单打开时执行。
  玩家和队友都落地时，如果一名队友连续约 5 秒卡在原地，只向这一名队友请求原生归队传送。
  自动跟随或招手召回时，如果队友持续离你超过 45 米、原地卡住约 15 秒（按 60 帧计算），多次传送仍无效，就会按原号位在你身边单独补召，保留受伤时的血量。多人同时卡住时逐人处理，其他队友继续行动。
  Dejection 会映射为 Point Downwards 的下指动画。
- 队友受击、做表情和阵亡时沿用主角的动作音效。喊声、拍手声等由动作本身触发，原本无声的表情保持无声。
- 召唤时，队友会在蓝白光粒中现身、落地并起身。单人阵亡补召时，只有归队的队友会播放出场动作和特效。
- 赐福的「战友」菜单中，「阵亡补召」默认从每名队友生命值归零时起独立计时 1 分钟。切换为「立即」后，队友播完死亡动作就会补召。手动解散、人数减少和实体失去追踪不会触发补召。
- `autonomy=true` 开启队友自主行为。非战斗时，每名队友会独立地每隔几秒随机停留、做表情，或用原生导航短距离走动 1.2–3 米；战斗、警戒、指挥、梯子/跳跃和 Start/置物包菜单会抑制或中断这些动作。
  友伤开启时，同一名队友在 8 秒内受玩家三次命中伤害会还手约 4 秒，然后做一次「你想怎样」表情。游戏在玩家命中时给目标附上短时标记，模组结合队友掉血确认来源。还手结束后保留原队伍关系，并有冷却时间。
  玩家死亡时，全队随机做下指（22）或帕奇蹲（90），每名队友从起势开始约 4 秒后自动收势。曾在 Boss 血条中的敌人 HP 归零，或附近一组敌人实际死亡至少 2 个且清空后，全队随机做 Bravo / Jump for Joy / Triumphant Delight（60/70/71）庆祝。
- `friendly_fire`：赐福菜单「战友 → 友伤」的初始默认值。打开后把 `AtkParam_Pc` 里
  `friendlyTarget` 全开——**玩家和同伴（都是 PlayerIns）的攻击可以命中对方**；
  同伴仍是 team 47、`isBuddyAI`、`team_attack_effectivity=0`，除连续受击后的几秒限时还手外不会把玩家当敌人；
  同时给克隆体钉上 `disable_lock_on`，玩家/敌人不会把队友当锁定目标。
- `friendly_fire_rate=0.2`：友伤伤害倍率（20%）。实现是运行时把一条无引用的 spEffect
  `20011466` 改成 `atkPlayerDmgCorrectRate=0.2` + `defPlayerDmgCorrectRate=0.2`，
  `atkEnemy/defEnemy/defObj=1`。**只挂在我们的克隆体上，不挂玩家**：
  - 克隆体→玩家走 `atkPlayer=0.2`；
  - 玩家→克隆体走克隆体 `defPlayer=0.2`；
  - 敌人打玩家/克隆体走 `defEnemy=1`，伤害不变；玩家打普通敌人也不变。
  菜单打开时再挂一次，关闭时摘掉并还原该行。削韧/POISE 不缩放；要更痛/更轻可改 0.05–1.0。
  该状态写入队伍配置的 `friendly_fire` 字段，下次进游戏沿用。`friendly_fire_status` 可看补丁行数与倍率。
- `[balance] enemy_hp_scaling=true` / `enemy_hp_rates=1.5,1.8,2.0`：**战友模式**的敌人生命补正。
  出战人数（含等待补召的队友）为 0 / 1 / 2 / 3–10 人时，敌人生命上限分别 ×1.0 / ×1.5 / ×1.8 / ×2.0
  （`enemy_hp_scaling=false` 等于永远 ×1.0）。详见 §3.3。
- 档案相对路径先从 `er_echo.ini` 所在目录查找，再尝试游戏工作目录。

### 2.1 内置档案：Sanvenir（彩蛋 / 备用）

发布包固定带一份 `builtin_sanvenir.json`（Lv1，脸 / 体型 / 装备是发布时的快照），
当作彩蛋兼「备用角色」：

- 安装器每次把它复制到 `<Game>\mods\ER-Echo\profiles\builtin_sanvenir.json`，
  若它在 `profiles=` 名单中，可进入「赐福 → 战友 → 出战名单」，点击任一号位切换到 Sanvenir；
- **用户导出不会覆盖它**：导出工具只写/删 `slot<N>_<名字>.json`，内置档案用的是
  `builtin_` 前缀；GUI 的「写入 er_echo.ini」也会把已有的 `builtin_*` 条目保留下来；
- 新机器没有存档 / 导出失败时，名单里至少还有它（不再只剩空壳 `profile.example.json`）；
- `auto_level` 会像其它档案一样把玩家升级追给它并写回 JSON；**重装安装器**会用发布版
  覆盖回来，改坏了也能还原；
- 不想要：装完后把 `profiles=` 里那一段删掉即可；下次重装安装器会再加回来
  （它本来就是随包的固定彩蛋）。

## 3. 进游戏

1. 从 Setup 或所用版本的离线启动器启动游戏，读档。
2. **按 F8** 召唤已配置的队伍，无需使用骨灰。队伍人数为 0 时不召唤。
   - 在允许召唤的地方继续用骨灰物品也行，效果一样；
   - **进游戏 / 坐火 / 传送 / 复活之后会自动召唤一队**（`summon_events=true`）；
   - **F7** 收回，**F9** 重新读档案，**F10** 开/关调试注入；
3. 队友在你身边现身，按各自档案加载外观、装备、等级和法术。首次尝试 10 人队伍时，可在开阔地观察两圈站位和左侧血条。
4. 未下达指令时，队友平时离你超过 7 米会主动跟上，交战时最远可离你 22 米。敌人短暂被遮挡时，队友会先尝试找回视野。持续看不见敌人或敌人死亡后，恢复平时的跟随距离。归队时按存活人数靠近到 3.5、4.5 或 5.5 米内，途中若跟随被打断，会重新寻路。若归队中的队友在 7 米外卡住约 5 秒，且双方都已落地，会单独请求该队友传送归队。
5. **法系角色真的会放法术**：档案里的 `magic`（记忆法术 14 槽）会写进克隆体的
   `EquipMagicData`，AI 用的是原版拟态泪滴那套（默认 think `100000010`；在菜单里设过
   「队友 AI」的角色按预设分配参数行，见 §3.2）。
   队友会按当前游戏的法术表检查智力、信仰和感应要求。属性不足的法术保留在档案里，战斗时暂时跳过。属性达标后会自动恢复，手动配置的其他记忆槽位置不变。
   **注意交战半径**：拟态 think 行出厂值只有 2 m（贴脸才反应），启动时会写一次默认权重
   （`eye=13 m / battle_start=7 m`），否则法系同伴根本不会在射程外进入战斗
   （这是「有法术却不放」的第二层原因，见 implementation-log §17.1）。

### 3.1 施法 / 观测命令

```powershell
python tools\ipc_client.py status               # 一行状态 + er_echo_status.json（克隆体/木桩/敌人/权重）
python tools\ipc_client.py damage_probe         # 灵体削弱 spEffect 是否已摘掉 / 克隆体锁定位
python tools\ipc_client.py level_status         # 玩家升级基线 + 每份档案的等级/路径（自动跟升排障）
python tools\ipc_client.py friendly_fire --args "{\"on\":true}"   # 不用菜单直接开/关友伤（默认 20%）
python tools\ipc_client.py friendly_fire --args "{\"on\":true,\"rate\":0.15}"  # 改成 15%
python tools\ipc_client.py friendly_fire_status # AtkParam_Pc 里 friendlyTarget 行数 / 我们改过多少行
python tools\ipc_client.py teammate_ai_status   # 每号位的 AI 预设 / think 行 / 载体行当前 think id
python tools\ipc_client.py set_teammate_ai --args "{\"slot\":0,\"preset\":\"caster\"}"  # 把 1 号位的角色设为法术预设
python tools\ipc_client.py set_teammate_ai --args "{\"slot\":0,\"aggression\":0.9,\"spell_rate\":0.2}"  # 手调数字
python tools\ipc_client.py set_teammate_ai --args "{\"slot\":0,\"inherit\":true}"      # 删掉 ai，回到跟随全局
python tools\ipc_client.py magic_probe          # 玩家 + 克隆体的记忆槽 → er_echo_magic_probe.json
python tools\ipc_client.py magic_copy           # 把玩家的法术抄给克隆体（兜底/验证）
python tools\ipc_client.py magic_set --args "{\"ids\":[4000,4070]}"
python tools\ipc_client.py infinite_fp --args "{\"on\":false}"   # 关掉无限蓝
python tools\ipc_client.py bullet_probe         # 场上子弹按施法者归类（看 clone= 那栏）
python tools\ipc_client.py combat_probe         # 战斗采样（木桩血量/克隆体血量/子弹）
python tools\ipc_client.py weights_probe        # 读回 think 行里权重写过的字段
python tools\ipc_client.py dummy --args '{\"on\":true,\"who\":0}'   # 第 1 只克隆体 → 敌对木桩
python tools\ipc_client.py dummy --args '{\"on\":false}'            # 还原
python tools\ipc_client.py resummon             # 解散 + 重召（引擎不配合时补一队）
python tools\ipc_client.py safe_mode --args '{\"on\":true}'         # 关高风险特性
python tools\ipc_client.py dump_magic           # 全部 Magic 行（id / 耗蓝 / 需求）
```

`dummy` 是**自测用**：把一只克隆体临时改成 team 6（敌对），其他队友就会去打它，
这样不用真找敌人也能验证「会不会打 / 会不会放法术 / 权重有没有效果」。
`on:false` 会把它恢复成同伴（队伍号 + 血量）。血量上限改不了（引擎每帧按属性重算），
所以看的是「掉血多少 / 多久打死」。

日志里出现下面这行就说明克隆体真的在放法术（不是平砍）：

```
[Info] bullet: clone=2 other=0 samples=["npc=100000010 team=47", ...]
```

> 为什么不能直接按骨灰：物品「能不能用」是引擎在菜单层判定的，且依赖地图里真的存在
> **召唤石实体**；死区里 `buddy_stone_entity_id = 0`，DLL 改标志位会被引擎每帧重算覆盖。
> 直接写召唤请求则没有区域概念 —— 实测在「按骨灰没反应」的位置照样召出 3 个。

`er_echo.log`（UTF-8）示例。这里有 2 位候选，手动调到了 3 人。`buddy_rows=10` 表示已准备好 10 个号位，实际召唤数看 `auto_apply`。

```
config profile[0/2]: 'Blue Face Test' lv9
config: BuddyParam 23200000 -> npc=100000010 think=100000010 init=26050 follow=0
config: buddy_copy_from=20700001 applied to 10 row(s)
config applied: profiles=2 auto_apply=true apply_stats=true player_damage=true auto_level=true friendly_fire=false enemy_hp_scaling=true buddy_rows=10
auto_apply: 3 clone(s) -> equip=3 face=3 (profiles=2)
follow: far(>35)=0 resolved=3/3 dists=[2.9 2.9 3.1] (physics world pos)
```

### 3.2 游戏内 UI：赐福菜单 / 给队友装备

**赐福菜单**（原生 UI，不用 ImGui）：

走到赐福按交互键（手柄 Y / 键盘 E），选择最上方的 **「战友（n/10）」**。n 为设定的出战人数，10 为队友上限。当前没有可用候选时显示 0/10，进入菜单后第一项会提示如何导入队友。

| 菜单项 | 操作 |
|---|---|
| 队伍人数 | 每点一次加 1 人，到 10 人后再点回到 0 人。0 表示不召唤。 |
| 出战名单 | 选择 1–10 号位，点击切换到下一个候选。前 n 个号位出战。新增空位按候选顺序填充，候选不足时从头轮用。 |
| 队友 AI | 选择号位，按「默认 → 均衡 → 近战 → 法术 → 守护 → 激进 → 均衡…」切换。设置写入角色档案，重复出战的同一角色共用 AI。 |
| 立即重新召唤 | 按当前人数和名单重新召唤。也可等到下次坐火、传送或复活时自动重召。 |
| 友伤 | 开启后，玩家和队友可以互相命中，默认造成 20% 伤害。队友连续受击后会短暂还手。 |
| 队友装备配置 | 选择号位，恢复档案装备或复制主角的法术、武器、防具与护符。装备配置按号位保存。 |
| 阵亡补召 | 每名队友默认从阵亡起独立冷却 1 分钟。切换到「立即」时，死亡动作播完就会补召。 |
| 返回 | 返回上一级菜单。 |

例如，只有 A、B、C 三位候选时，将默认人数调到 5，新增的 4、5 号位会依次使用 A、B。要带 10 位不同的角色，请先在 Setup 勾选至少 10 位游戏候选，再核对「出战名单」。

> **队友 AI 的生效时机**：`spell_rate`（记忆槽开几发）是每个克隆体自己写的，**立刻生效**；
> `aggression / guard_rate / target_switch` 写在 think 行上、引擎在**生成那一刻**按
> `BuddyParam.npc_think_param_id` 取，所以改完要**下一次召唤**才完全生效
> （在赐福点「立即重新召唤」，或坐火/传送后自动重召）。
> 默认配置按号位顺序为相同权重分配同一行，最多容纳 5 组不同权重。自定义参数行列表仍按号位分配。没有可用行时，相关号位沿用全局 `think_row`。

**队友 AI 的预设**（写在每个队友自己的 profile 里，见下）：

| 预设 | aggression | spell_rate | guard_rate | target_switch | 效果 |
|---|---|---|---|---|---|
| 默认（`inherit`） | 全局 | 全局 | 全局 | 全局 | 不写 `ai` 字段，跟随 LLM/全局权重 |
| 均衡 `balanced` | 0.50 | 0.50 | 0.50 | 0.50 | 和出厂权重一样 |
| 近战 `melee` | 0.75 | 0.00 | 0.25 | 0.50 | 清空记忆槽、只砍人 |
| 法术 `caster` | 0.50 | 1.00 | 0.20 | 0.60 | 记忆槽全开、交战半径更大 |
| 守护 `guardian` | 0.25 | 0.30 | 1.00 | 0.25 | 举盾、少追人、少换目标 |
| 激进 `aggressive` | 1.00 | 0.50 | 0.15 | 0.90 | 20 m 就开打、频繁换目标 |

点完之后 profile JSON 里会多出一段（可直接手改数字，菜单会显示「自定义」）：

```json
"ai": {
  "preset": "caster",
  "aggression": 0.5,
  "spell_rate": 1.0,
  "guard_rate": 0.2,
  "target_switch": 0.6
}
```

**用 IPC 检查号位**。游戏菜单按 1–10 编号，IPC 的 `slot` 按 0–9 编号。旧版前三个号位沿用原事件标志。第 4–10 位的选人、AI 和装备操作由赐福菜单直接分发给 DLL，不写入游戏存档的事件标志。请勿用 flag_test 模拟这些新增菜单项。

```powershell
python tools\ipc_client.py set_teammate_ai --args "{\"slot\":9,\"preset\":\"caster\"}"   # 将 10 号位的角色改为法术预设
python tools\ipc_client.py teammate_ai_status   # 看 slots[].ai / buddy_think / 每份档案的路径
```

> 二级菜单是 DLL 在运行时往 live `EzState` 注入的（`mod/src/ezstate.rs`：
> 钩 `EzState::EnterState`，往赐福 state group 追加 `AddTalkListData` 与 transition），
> **不是**离线改 ESD。详见 [submenu-runtime-injection.md](submenu-runtime-injection.md)。
> 离线 ESD 只保留原版，供注入模式使用。

**玩家升级时队友跟升**：在赐福坐火升级后，日志会出现

```
levelup: player +1 -> companions 3/3 profile(s) follow (stat deltas [1, 0, ...], pool deltas [30, 0, 2]); wrote [Sv Lv14, Edr Lv10, Rio Lv10]
levelup: stats applied to 3 clone(s)
```

* 按玩家**这一次**的属性增量追给所有已加载档案（保留各档案原本的等级差/流派）；
* HP/FP/耐力上限按玩家本次升级的绝对增量增加（档案里有 `pools` 时）；
* 写回 `profiles` 指向的 JSON；写盘失败只告警，内存档案仍然跟升；
* 读档/切号（等级下降）不会触发；`level_status` 可看基线。

**友伤**：打开后玩家和同伴的攻击可以命中对方（`AtkParam_Pc.friendlyTarget`），
并通过临时 spEffect `20011466` 把「对玩家类目标」的伤害压到 **20%**
（`[combat] friendly_fire_rate`；打普通敌人仍是 100%）；
同伴的队伍号仍为 47、`isBuddyAI` 仍开、`team_attack_effectivity=0` 仍为 0，
所以除连续受击后的限时还手外，战斗 AI 不会把玩家列为敌人；克隆体的 `disable_lock_on` 被钉住，不会被锁定。
关掉后摘掉该 spEffect、还原它原来的字段，并且只还原本 mod 打开的那些攻击行。验证：

```powershell
python tools\ipc_client.py damage_probe
python tools\ipc_client.py friendly_fire_status
```

如果最上面没有「战友」：

* 确认 `er_echo.ini` 里 `[ui] nested_menu=true`；
* 确认 `mod/script/talk/m00_00_00_00.talkesdbnd.dcx` 是原版（`nested` 模式）且被 ME2 加载
  （`config_eldenring.toml` 的 `mods` 不能是 `[]`）；
* 看 `er_echo.log` 里有没有
  `ezstate: EnterState hook installed` / `ezstate: patched grace group`；
* 跑 `python tools/ipc_client.py menu_status` / `menu_dump`（后者下一次坐火时打印 state group）。

**回退到根列表 5 项**。旧版根菜单仅提供人数、前三个号位和重召。要逐一配置 4–10 号位、队友 AI 和装备，请使用默认的 `nested_menu=true` 菜单。

```powershell
# 换成根列表 ESD + nested_menu=false，重启游戏
powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\switch_menu_mode.ps1 -Mode root

# 切回二级菜单
powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\switch_menu_mode.ps1 -Mode nested
```

Setup 在当前队友档案目录的 `roster.json` 保存名单和人数。未指定 `archive_roster` 的手动版使用游戏工作目录下的 `er_echo_roster.json`。以下是 3 位候选轮用到 10 个号位的示例。

```json
{ "v": 1, "count": 10, "slots": [0, 1, 2, 0, 1, 2, 0, 1, 2, 0] }
```

`count` 表示出场人数（0–10）。`slots[i]` 记录对应的 `profiles` 下标，从 0 开始，-1 表示空位。旧版只有 3 个号位的名单可直接读取，首次扩大队伍时自动补齐新增空位。

> **队友 AI 不在 roster 里**：它写在每个队友自己的 profile JSON 的 `ai` 段
> （换一套 `profiles` / 换号时 AI 跟着角色走）。两个号位选中同一份档案时，两者共享这份 AI。

**给队友装备**：

1. 打开置物包/装备菜单，把光标停在要给的武器/防具/护符/法术上；
2. 按 `F12`：
   - 武器 → 右手第二槽；
   - 防具 → 对应部位直接替换；
   - 护符 → 第 1 个护符槽；
   - 法术 → 插到克隆体记忆列表**最前面**（注入按 `spell_rate` 只取前几发，放末尾在低施法率下不生效）；
3. 如果菜单没识别到光标（`selected_goods_item` / `selected_magic_item` 都为空，或选中的不是武器/防具/
   护符/法术），`F12` **不复制玩家装备**，而是把出场队友的装备和法术**恢复成档案里原本的值**
   （加载档案时留的快照）；名单人数为 0 时报 `no active companion (summon first)`；
4. 改的是**档案**（内存里的 profile），所以不会被每 15 帧的自动注入刷回去；重启游戏后恢复原档案。

F12 复制光标所指物品提供的 ID。战技随实际使用的武器在重召时更新，独立安装的战灰不会复制。恢复原样只回滚装备和法术，保留等级、属性和外观。

**热键总表**：F6 状态、F7 收回、F8 召唤、F9 重读档案、F10 调试、F11 注入开关、**F12 给队友选中项（没选中则恢复档案原样）**。

默认的赐福菜单里，打开「战友 → 队友装备配置」并选择号位，即可恢复该档案的初始装备，或单独复制主角的法术记忆槽、左右手第一槽武器、防具与护符。恢复装备保留已复制的法术。配置按号位保存，换档案时该号位重新使用新档案的初始配置。

法术预设的队友会查看左右手各三个武器槽，优先选择能施放已记忆远程攻击法术的触媒。敌人在 3 米内且可以近身时，每次评估有 25% 概率优先使用近战武器。各预设遇到看得见、但无法寻路接近的敌人时，都会尝试用射程合适的攻击法术或配有对应弹药的弓弩攻击。敌人被墙挡住时，队友会尝试绕行，没有路线时暂缓攻击。

**队友治疗**适用于所有 AI 预设。给队友装备能施放祷告的圣印记，记忆「恢复」「大恢复」「王之恢复」或「黄金树恢复」，并满足属性和 FP 要求。备用栏里的圣印记也能用。只有「恩惠赐福」「黄金树恩惠」或「小黄金树」时，队友可以用范围持续恢复支援。仅能治疗自己的「紧急恢复」不会触发救援。

玩家或其他队友的 HP 降到 60% 及以下时，12 米内能施法的队友会优先照顾血量比例最低的人，靠近到 3.5 米内再施法。每次由一人施放，队伍有约 8 秒的施法间隔。施法需要时间，受击或伤员跑出范围都可能导致治疗落空。招手召回、指向搜索和指定目标追击期间优先执行指令。

队友的第一或第二弩箭槽装备兼容弩箭后，下次召唤就会自带该种弩箭，战斗中自动补足，可以持续射击。玩家背包里的弩箭数量不影响队友。

### 3.2.1 丢装备给队友（置物包「放置」）

模拟联机里「把装备丢给队友」：不用热键、不用选中，直接把东西放到地上。

1. 召唤出战友后，打开置物包，对一件武器/防具/护符选 **「放置」**；
2. **离玩家最近**的那名在场战友会换上它（武器 → 右手第二槽，防具 → 对应部位，护符 → 第 1 槽）。
   默认保存在队伍配置中该队友对应的号位。
   **不是即时的**：地面的物品记录比背包慢几秒，所以放置后要先 `pending`，等地面确认（最长约 10 秒）
   才换装，日志是 `gift[drop+ground]`；丢弃/出售等不到地面实体，约 10 秒后记 `ignored`，不会换装；
   成功换装时该战友会播放一次 `60071` 原生捡拾动作（纯视觉，不会移动或删除地面实体）；
3. 地上的光点**不动**，你可以随时再捡回来。捡回来不影响战友已经穿上的装备；
4. **每次放置只触发一次**：同一件地上的装备不会反复触发，也不会让多名战友轮流过来换。
   想再给另一名战友一件，就再放置一次（捡回来再丢也算一次新的）。

配置（`er_echo.ini` 的 `[gift]` 段）：`gift=true` 总开关，`gift_max_distance=40` 队友离玩家多远之内才算，
`gift_write_profile=true` 是否保存到队伍配置（`false` 就只改内存），
`gift_ground_check=true` 严格模式（见下），`gift_animation=60071` 换装后的捡拾动作（`0` = 关闭）。

实现与边界（重要）：

* 检测是**背包快照 diff + 地面实体验证**双重判定：每 15 帧对比主玩家背包，发现装备变少后，
  再读 `MapItemMan` 的「最新放置物品」对象（`+0x20` 指针；对象 `+0x64` = item id、`+0x40` = 坐标），
  **只有地面上真的生成了这件物品的实体才算交付**（严格模式，默认开）。
* 因此**「丢弃（销毁）」和「出售给商人」默认不会触发**——它们不产生地面实体。
  想让它们也算，把 `gift_ground_check` 设为 `false`，或游戏里跑 `gift_ground --arg on=false`。
* 已排除的误触发：**存仓库**（比对仓库这一拍新进了什么）、**铁匠强化**（同基底的新 id 出现）、
  **箭/弩箭消耗**（被消耗的箭一定正装备在玩家的箭槽里，按槽位 id 排除）、**读档/换图**（世界加载时丢掉基线快照）。
* 确认是放置后，按**玩家当前位置**选最近战友（装备就落在脚边；
  不用落地坐标 —— 玩家放完会跑远，按落地算会把队友判到几十米外而拒绝交付）。
* 放置武器会保留物品 ID 中的强化等级和质变。重召后使用武器自带战技，另装的战灰不会复制。
* 换上的装备会被 F12「恢复档案原样」保留：这次交付同时更新了档案快照，不会被一键还原冲掉。
* 队友超过 `gift_max_distance`、没有战友在场、或该号位没配档案时，这次放置跳过（日志里能看到原因）。

调试命令：

```powershell
python tools/ipc_send.py gift_status                 # 开关、跟踪的背包条目数、最近几次交付记录
python tools/ipc_send.py gift_simulate --arg item_id=30080000   # 不真的丢装备，直接走一遍「给最近队友」
python tools/ipc_send.py gift_reset                  # 重建背包基线（怀疑误判时用）
python tools/ipc_send.py gift_enable --arg on=false  # 临时关闭 / 打开
python tools/ipc_send.py gift_ground --arg on=false  # 切换严格模式（false = 丢弃/出售也算）
python tools/ipc_send.py gift_animation_test        # 1 号队友播放一次 60071 原生捡拾动作
python tools/ipc_send.py gift_animation_observe     # 记录玩家原生动画请求（拾取对照用）
python tools/ipc_send.py gesture_test --arg id=92   # 测试持续坐姿，发 id=23 收队结束
python tools/ipc_send.py gesture_status             # 待播、在播表情、已播帧数和受击监听
python tools/ipc_send.py movement_status            # 菜单停移动 / 局部避让 / UI 状态
python tools/ipc_send.py autonomy_status            # 随机行为、受击计数、Boss/营地检测和反应状态
python tools/ipc_send.py autonomy_test --arg event=death  # 验证死亡表情（boss/camp 同理）
```

`gift_status` 里还能看到 `ground_latest`（地面上最近一次放置的物品 id 和坐标），
排查「为什么没触发」时先看它对不对。

如果「过来」后队友消失，保留游戏 `Game` 目录下的 `er_echo.log`。`recall:` 行按召回 ID 和帧号关联，
从发令跟踪到归队后约 45 秒。用同一个 `actor` 对照生命值、最后攻击者、位置、下坠、动画、加载和透明状态。
`warp_request` 记录请求传送的队友，`ai_receipt` 记录本次召回期间的共享 AI 回执。
`group.warp_requested` 记录召唤组的原生传送标记，可结合 `position_jump` 和 `falling_changed` 排查异常位移和坠落。
`left_summon_set` 会留下离场前最后一帧的快照，可与召唤组的消失标记、名单裁剪和读图事件对照。
`gesture_status` 的 `command_details` 包含当前存活人数 `living_count` 和归队距离 `home_distance`（米）。`recall_watch` 可查看仍在观察的队友及最后一次采样。

### 3.2.2 地面实体验证：`MapItemMan` 布局（已实测）

严格模式依赖的地面布局来自 2026-11-29 的实机 diff（详见 implementation-log §36.3/§37）：

| 位置 | 含义 |
|---|---|
| `MapItemMan +0x08` | 地面实体总数（每次放置 +1） |
| `MapItemMan +0x20` / `+0x28` | **最新放置物品**的对象指针（每次放置都更新） |
| 对象 `+0x40` / `+0x44` / `+0x48` | 世界坐标 X/Y/Z（f32） |
| 对象 `+0x64` | **item param id**（不含 category 高位） |
| 对象 `+0x60` / `+0x68` | 数量等（实测均为 1） |

此探针用于判断玩家是否在置物包选择过「放置」并把装备赠给队友。玩家放置的装备留在地上，可由玩家手动捡回。

探针 `mapitem_probe`（`mod/src/mapitem.rs`，只读内存、逐页 `VirtualQuery` 校验）仍然可用，
想继续研究完整链表/遍历时用：

```powershell
python tools/ipc_send.py mapitem_probe                       # 拍基线
python tools/ipc_send.py mapitem_probe --arg item_id=18080000 # diff + item id 锚点 + 跟随新指针 dump 实体
python tools/ipc_send.py mapitem_probe --arg addr=0x7ff3dc100110 --arg item_id=11010000  # 直读任意地址
python tools/ipc_send.py mapitem_probe --arg bytes=16384      # 加大读取窗口（默认 4 KB）
```

结果在 `er_echo.log`，原始快照在 `er_echo_mapitem*.bin`。

### 3.2.3 队友自动拾取

`[ai] auto_loot=true` 默认开启。脱战后，队伍会派一名附近的队友走向主角 12 米内的地图道具或尸体战利品。队友靠近并做出拾取动作时，游戏按原版规则把道具交给主角。

战斗、手势指挥和 Start 菜单优先。玩家可以先手动拾取，队友发现目标消失后会放弃这次拾取。宝箱、素材采集点和玩家通过「放置」留在地上的装备仍由主角操作。

### 3.3 战友模式：敌人生命值补正

带战友打架时，敌人会按**当前出战的战友人数（含等待自动复活的队友）**提高生命上限（默认）：

| 战友人数 | 敌人生命上限 |
|---|---|
| 0 | ×1.0（不补正） |
| 1 | ×1.5 |
| 2 | ×1.8 |
| 3–10 | ×2.0 |

示例：孤狼骨灰召出 3 个克隆体后，场上敌人（包括**已经在打的 Boss**）的生命上限变成 2 倍；
Boss 的血条/受击/死亡判定都按新上限走。0.25 秒内生效（每 15 帧钉一次），
**已经掉的血按百分比保留**（满血 Boss 补正后仍满血；半血仍半血）。

* 只作用于**敌对 NPC**：玩家、战友（team 47）、以及入侵者/其他玩家（`PlayerIns`）不动。
  普通骨灰召出来的原版灵体也不动。
* 后生成的敌人（换区、Boss 阶段、援军）会在第一次被看到时补正；
  阶段切换把上限改回去时，下一次 tick 会重新补上。
* 战友倒下等待自动复活时仍占原号位，倒下和归队都不会触发敌人血量补正。收回战友或关闭功能后按剩余人数调整上限（当前 HP 按百分比投影回去，不会借机回血）。
* 实现是运行时写每个角色的 `CSChrDataModule { hp, max_hp, max_uncapped_hp, base_hp }`，
  **不修改 `NpcParam` 行、不改 `regulation.bin`**；所以只影响当前这局，重启即还原。

配置（`er_echo.ini`，可留空用默认值）：

```ini
[balance]
enemy_hp_scaling=true
; 1 / 2 / 3–10 名战友对应的敌人生命上限倍率
enemy_hp_rates=1.5,1.8,2.0
```

运行时查看 / 临时改：

```powershell
# 看当前人数、倍率、跟踪了多少只敌人、每只的 hp/max/base（另写 er_echo_enemy_hp.json）
python tools\ipc_client.py enemy_hp_status

# 临时关掉 / 打开（不写 ini，重启还原）
python tools\ipc_client.py enemy_hp_scale --args "{\"on\":false}"

# 改倍率（下次 tick 立即生效）
python tools\ipc_client.py enemy_hp_scale --args "{\"rates\":[1.5,2.0,2.5]}"
```

日志里人数/倍率变化时会有一行：

```
enemy_hp: comrades 3 -> 2, enemy max HP x2.00 -> x1.80
```

`status` 的 `flags(... ehp=2.00 ...)` 也能看到当前倍率。
如果 `enemy_hp_status` 里 `consistent_live` 长期是 0（跟踪了但数值对不上），
说明引擎在两次 tick 之间把上限重算了，请把该 JSON 和 `er_echo.log` 留着排查。

### 3.4 自动进游戏（替代连点器，**仅仓库开发工具**）

> 这一节的 `auto_start` / `sit_grace` / `press_key` / `shot` 会模拟按键，属于**开发/测试工具**，
> 只在仓库里有，**发布包不带**（杀软启发式容易把它们当可疑行为，普通用户也不需要）。
> 正式安装后用安装器「安装 / 配置」页的「一键启动游戏」即可。

```powershell
# 启动 + 自动点掉标题/断线/离线提示 + 点「继续游戏」，进游戏后自动停
powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\auto_start.ps1

# 游戏已经开着，只从标题菜单开始点
powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\auto_start.ps1 -NoLaunch

# 进游戏后单独发一次 E 坐火/开赐福菜单（键盘 E 用 keybd_event 发，游戏能收到）
powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\sit_grace.ps1

# 更稳的按键：同一个进程里先聚焦游戏再接按键（支持 E/Q/W/A/S/D/方向键/Enter）
powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\press_key.ps1 -Key E -HoldMs 600
powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\press_key.ps1 -Key DOWN

# 抓主屏截图（验证菜单/HUD）
powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\shot.ps1
```

> 合成 E 有时要按 2–3 次才坐火（第一次可能被窗口激活吞掉），`-HoldMs 600` 更稳；
> 如果按 E 一直没反应，先走开再走回赐福（`-Key S` 然后 `-Key W`）重置交互状态。

原理：标题/对话框用鼠标点（`0.55h` 是「确定」，`0.78h` 是「继续游戏」），同时补 Enter；
检测到 `er_echo_status.json` 里 `clones > 0` 或日志 `event: entered game` 后停止。

`tools/vpad.py` 还带了一个 ViGEm 虚拟 Xbox 手柄（A/Y/B/X/Start），但本机 XInput slot 0
被真实/GeniTech 手柄占用，游戏只读 slot 0，所以脚本默认不用它；没有实体手柄时可用：

```powershell
python er-echo\tools\vpad.py a
python er-echo\tools\vpad.py y
```

## 4. 让 LLM 调行为（可选）

必须先告诉 DLL「克隆体用的是哪一行 NpcThinkParam」（默认就是 `buddy_think`）：

```powershell
python tools\ipc_client.py set_rows --think 100000010
python tools\ipc_client.py set_weights --aggression 0.8 --dodge_rate 0.6 --guard_rate 0.6 --repeat 10
```

- `set_weights` 每包只平滑 15%，`--repeat N` 用来逼近目标值；`seq` 必须**递增**，DLL 才会再次应用。
  只发想改的字段就行，没发的沿用上一轮（示例：`set_weights --spell_rate 0` 不会动 aggression）。
- 权重真正落地的字段（逐条实测见 implementation-log §17.2）：

  | 权重 | 落点 | 能看到的效果 |
  |---|---|---|
  | `aggression` | `eye_dist`/`search_eye_dist` 6–20 m、`battle_start_dist` 3–12 m | 会不会脱离跟随去交战、多早开打 |
  | `spell_rate` | 记忆槽开几发（0 = 关，0.5 = 一半，1 = 全开） | `status` 里的 `magic`；`bullet_probe` 有没有弹 |
  | `guard_rate` | `is_guard_act` + 格挡角/物减 | 举盾倾向 |
  | `target_switch` | 忘记目标时间 1–20 s | 换目标快慢 |

- `combo_rate / item_rate / heal_priority / spacing` 目前**没有可靠落点**
  （`NpcAiBehaviorProbability` 的槽位对 player 型 AI 不生效，见 §16.1/§17.7），
  发过去不会报错，但别期待可见变化。
- **同伴的 `team_attack_effectivity` 固定写 0**：这个字段拉高会让召唤物误伤玩家。
- `backhome_dist`（绳长）默认不碰（拟态本体是 9979 = 不回家）；只有 `keep_close --dist N`
  才会把它压到 N 米。

### 4.1 LLM 能看到什么

DLL 每秒发一条 state（`python tools\watch_state.py --seconds 30` 可以直接看）：

```
[state 001] hp=0.72 fp=0.55 lv=6 clones=3 [Sv lv15 hp0.95 d4.2] [May lv6 hp0.61 d6.0] … enemy_dist=6.3
[state 002] hp=0.33 fp=0.40 lv=6 clones=3 … events=player_low_hp
```

- `clones[]` 给的是每个克隆体的等级 / 血量比例 / **引擎算的**到玩家距离；
- `enemy` 是最近敌对单位（`team_type` 既不是玩家也不是同伴）；
- `events` 只在跳变时报一次：`player_low_hp` / `player_dead` / `revive` / `enemy_engaged` /
  `enemy_dead` / `clone_summoned` / `clone_gone`。

### 4.2 让 LLM 换装/加点（可选，默认关）

```powershell
python bridge\director.py --llm ollama --model qwen2.5:7b --allow-tools
# 或云： --llm openai --model gpt-4o-mini --api-key $env:OPENAI_API_KEY
```

- `--allow-tools` 关掉时只调权重，不会动装备/属性；
- 打开后 LLM 可以输出 `loadout` / `upgrade` / `stats` / `level` / `rollback`，
  sidecar 转成 `set_equipment` / `set_stats` / `rollback_equipment` 命令；
- **作用对象是克隆体，不是玩家**；DLL 侧还有一层护栏：槽位白名单、参数存在性检查、
  单步 ±20% clamp、改前存回滚点。

## 5. 常见问题

### Q: 队友体型不对（和玩家一样）/ 改了体型没反应？

体型（身高、骨架、四肢粗细）只在**召唤出生那一刻**从 `CharaInitParam → FACE_PARAM` 烘焙进模型；
出生后再改档案 / 装备不会变。模组会为每个出战号位分别准备出生参数，写入该号位档案的
`body_type` + 5 个体型滑条，**下次召唤**（菜单「立即重新召唤」/ F8 / 重进图）生效。
换过 `profiles=` 列表后也要重召一次，否则场上克隆体的身体还是旧映射烘焙的。


| 现象 | 原因 / 处理 |
|---|---|
| 召唤出来还是默认褪色者 | `profiles` 没加载（看日志 `config profile`）；或 `auto_apply=false` |
| 召唤物打你 | 旧版权重映射的 bug；更新 DLL（`team_attack_effectivity` 现在写死 0） |
| 骨灰用不了 | 刚解散/刚死需要休息（赐福）或离开区域再回来 |
| 克隆体不动/不跟 | 先看日志 `auto_apply: N clone(s)`；确认 `buddy_copy_from=20700001` 生效（日志里有 `buddy_copy_from=... applied`） |
| 装备变回默认 | 只写了 `PlayerIns.chr_asm`；新版同时写 `pgd.equipment.chr_asm` + `equipment_entries` |
| 等级变了但血没变 | 旧版只写 `level/stats`；新档案带 `pools`（存档里引擎算好的 HP/FP/耐力上限）会一起写进去 |
| `set_equipment` 报 not present | 那个 id 不在参数表里（多半是别的版本/别的 mod 的 id）；先用 `dump_equip` 看真实 id |
| 法系克隆体只平砍不放法术 | ①`magic_probe` 看槽是不是空的（空 = 档案没带 `magic`，重跑 `export_profile_from_save.py`）；②`weights_probe` 看 `eye_dist` 是不是 2（出厂值 = 贴脸才反应，抬到 13–20 m 才会在射程外开打，见 §17.1）；③`infinite_fp` 关了且 FP 干了；④手上没有对应触媒（法杖/圣印记） |
| 克隆体放两下就停 | 旧 DLL 没有 `keep_clone_fp`；或档案 `pools.fp` 太小；或 `spell_rate` 被调低（记忆槽只开了一发） |
| 想看队友到底在打谁 / 打掉多少血 | `dummy` 造一个敌对木桩 + `combat_probe` 采样；或看 `status` 的 `dummy=hp/dmg` |
| 赐福菜单最上面没有「战友」 | 确认加载器已挂载本版本的赐福脚本。默认菜单的「队伍人数」在「战友」内，载入候选后可用 `python tools/ipc_client.py msg_test --args "{\"id\":69100001}"` 检查人数文案。 |
| 4 人以上看不到左侧血条 | 将游戏切到无边框窗口，关闭置物包，离开赐福，确保游戏在前台。独立窗口可能不会被只捕获游戏窗口的录屏工具录到。 |
| 招手后队友都挤在身边，迟迟不恢复战斗 | 确认 `er_echo.dll` 和实际挂载的 `script/096720_logic.luabnd.dcx` 来自同一版本。检查是否有队友落在不同楼层，或仍在远处寻路。 |
| F12 给装备没反应 | ①光标没被 `selected_goods_item` 捕获时走的是「恢复档案原样」分支（日志 `give: restore original gear ...`），不会给装备；②没召唤队友 → `no active companion (summon first)`；③没加载档案 → `no clone profiles loaded` |
| 队友伤害还是明显偏低 | `damage_probe` 看克隆体的 `speffects` 里是否还有 `296000` / `20297000`，`has_correction` 应为 false；`[clone] player_damage=true`；日志应有 `damage_fix: removed ...` |
| 玩家升级后队友没跟升 | `level_status` 看 `baseline` 和档案 `level`；确认 `[clone] auto_level=true`；日志 `levelup: player +N -> companions ...`；如果玩家用调试工具直接改等级而属性没变，也会跟升但属性增量是 0 |
| 友伤打开了但打不到队友 | `friendly_fire_status` 看 `friendly_target_rows` 是否接近 `pc_rows`；确认同伴是 PlayerIns（`status` 里 npc=100000010）；日志 `friendly_fire -> true` |
| 队友被锁定 / 准星粘在队友身上 | 友伤打开时每 15 帧钉 `disable_lock_on`；`damage_probe` 的 `disable_lock_on` 应为 true |
| 菜单「队友 AI」里点了没变化 | 点「立即重新召唤」让新参数生效。用 `teammate_ai_status` 看 `slots[].ai` 和 `buddy_think`，或查看日志 `ai: think row per slot`。默认的 5 个预设行可供 10 个号位共用，未设置 AI 或缺少可用行时会沿用全局行 `100000010`。 |
| AI 预设写不进 profile | profile 是只读 / 路径不在磁盘：日志 `ai: write '...' failed` 或 `no source path`；内存里仍会改，重载后丢失。用 `set_clone_profiles` / `load_profile` 带路径加载，或恢复文件写权限 |
| 想清掉某个队友的 AI | `set_teammate_ai --args '{"slot":0,"inherit":true}'`，或删掉该 profile JSON 的 `ai` 段后重开 |
| 敌人 / Boss 血量没有翻倍 | ①`[balance] enemy_hp_scaling=true`；②场上至少有一个**活着**的战友（`status` 的 `clones`）；③`enemy_hp_status` 看 `multiplier` / `tracked_live` / `consistent_live`；④日志有没有 `enemy_hp: comrades ... -> enemy max HP x...`；⑤`consistent_live` 长期为 0 = 引擎在两次 tick 之间重算了上限，把 `er_echo_enemy_hp.json` + 日志留下排查 |
| 敌人血量补正太高 / 太低 | 修改 `[balance] enemy_hp_rates=`，三个值依次对应 1 人、2 人和 3–10 人。要关闭补正，可设置 `enemy_hp_scaling=false`。 |
| 战友倒下又复活会给 Boss 回血吗？ | 等待自动复活的号位持续计入出战人数。三人队伍有一人倒下再归队，Boss 全程保持 ×2.0 上限，已造成的伤害会保留 |

## 6. 安全

- **只离线**：带 mod 存档上线会被隔离/soft-ban。
- 改 `regulation.bin` / `.sl2` 前先备份；本仓库不含存档或他人存档。
  `ui/` 下是赐福菜单 ESD 的构建资产（`ui/base` 是重打包用的原版模板，`ui/out_*` 是改过的版本）；
  发布包里只有改过的版本，原版模板不随包分发。
- 外观数据属于个人信息，分发 mod 时不要打包别人的脸。
