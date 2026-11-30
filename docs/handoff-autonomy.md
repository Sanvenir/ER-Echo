# 队友自主行为功能交接（随机移动 / 表情 / 限时还手 / 胜利反应）

日期：2026-11-29

适用版本：ER Echo 0.2.1 工作区版本，游戏 exe 2.7.2.0 / 1.17.2

## 1. 当前状态，先看这里

当前候选已在原版 1.17.2 通过 me3 离线进档，使用独立存档副本。实机记录见第 8 节。

已实现：

- 非战斗时，每名队友独立随机短距离走动、等待或做单次表情。
- 友伤开启时，同一名队友在 8 秒内被玩家实际击中 3 次，还手 4 秒，然后做「你想怎样」表情。
- 玩家死亡时，随机做下指或帕奇蹲；持续姿势约 4 秒后自动收势。
- Boss 被击败或附近一组敌人被清空后，随机做欢呼表情。
- Start 根菜单、置物包等子菜单打开时，不产生新的随机动作，并冻结当前移动。
- 战斗、警戒、指挥、梯子/跳跃、读图等状态优先于随机行为。
- `[ai] autonomy=true` 可控制整套自主行为，默认开启。

离线结果：

- Rust：`55 passed; 0 failed`。
- 安装器 Python 回归：`3 passed; 0 failed`。
- Lua：改用 Lua 5.0 支持的语法后，原版实机已执行随机动作、表情和还手分支。
- `git diff --check`：通过。
- `ai/096720_logic.luabnd.dcx` 已重新打包。
- 本轮 DLL 和 AI binder 已放入 `build/payload`，me3 验收使用各自的独立安装目录。

上一轮的启动故障：

- 实机重启时遇到项目文档已经记录的 ModEngine / Steam Overlay 启动崩溃：
  `eldenring.exe +0x1EBCEF9`，Windows Application Error 中有 `0xc0000005`。
- 这不是在自主行为运行后发生的崩溃；崩溃时新版尚未进入游戏。
- 普通 ME2 启动器复现过该问题。当前验收采用第 5 节的独立 me3 配置。
- 在新版游戏中执行 `autonomy_status` 之前，旧版 v0.2.0 曾返回 `unknown command autonomy_status`，只能证明旧 DLL 不认识新命令，不能用于判断新实现是否有效。

## 2. 本次修改文件

必须一起带走，尤其是新增 Rust 文件和打包后的二进制 AI 资源：

- `mod/src/autonomy.rs`：**新增**，受击计数、Boss/营地检测、反应调度、状态与测试。
- `ai/096720_logic.lua`：随机导航/表情、限时还手状态机、战斗与菜单中断。
- `ai/096720_logic.luabnd.dcx`：上述 Lua 的打包结果，不能只带 Lua 不带它。
- `mod/src/gesture.rs`：自动表情入口、帕奇蹲等持续姿势的 4 秒收势、死亡期间允许表情。
- `mod/src/movement.rs`：菜单打开时设置自主行为抑制标志。
- `mod/src/lib.rs`：模块接线、配置、IPC、世界状态区分。
- `install/er_echo.ini.template`、`tools/er_echo_setup.py`：默认配置。
- `docs/usage.md`、`docs/handoff-companion-ai.md`：使用说明与既有排障记录更新。
- `docs/handoff-autonomy.md`：本文档。

`video/` 是原有未跟踪目录，与本功能无关，不要纳入提交。

注意：工作区里有些文件可能被 `git status` 标为修改，但 `git diff` 没有内容，这是此前的行尾/索引状态现象。以 `git diff` 为准。不要顺手提交无关格式化变化。

## 3. 实现结构与关键位置

### 3.1 Rust：真实事件识别与反应调度

`mod/src/autonomy.rs`：

- `Actor::observe`，约第 74 行：
  - 读取队友 HP 变化。
  - 用玩家独有的原生命中效果给受击者打短时标记，再结合队友 HP 下降确认伤害来源。实测友军命中时 `last_hit_by` 可能为空或显示队友自己的 handle。
  - 8 秒窗口内 3 次击中才触发，敌人伤害不算。
  - 还手持续 4 秒；触发后 8 秒冷却，避免无限追杀。
  - 友伤关闭、队友死亡、读图时清理状态。
- `Combat::observe`，约第 132 行：
  - Boss：只跟踪 `CSFeManImp.boss_health_displays` 中真实出现过的 handle，并确认对应角色 HP 归零。
  - 营地：跟踪玩家 35 米内敌人，至少记录 2 个真实死亡，且当前没有存活敌人持续 90 帧。
  - 单纯离开、敌人卸载、换图不算 Boss/营地胜利。
- `tick` 每帧观察玩家和队友 HP，每 15 帧观察战斗结果，每 30 帧使用 `15502` 唤醒已到随机动作时间的队友 AI。
- `status`，约第 335 行：IPC 诊断数据。

反应延迟：

- 玩家死亡：30 帧后请求表情。
- Boss / 营地：120 帧后请求表情。
- 表情播放层另有每名队友 1–2 秒的错开延迟。

### 3.2 Lua：原生导航、随机动作与还手

`ai/096720_logic.lua`：

- `autonomy`，第 23 行：
  - 仅常规模式 `mode == 0` 使用。
  - 随机分支约为 55% 短移动、25% 单次表情、20% 原地等待。
  - 短移动距离 1.2–3 米，玩家距离超过 6 米时交还原生跟随。
  - 使用 `SetAIFixedMoveTargetSpecifyAngle` + `CheckDoesExistPath` + `GOAL_COMMON_ApproachTarget`，没有直接写坐标。
  - 随机表情使用原生 `GOAL_COMMON_WaitWithAnime`。
- `erEcho96720_Logic`，第 81 行：注册还手信号并安排行为优先级。
- `erEcho96720_Interupt`，第 181 行：处理还手激活、战斗/受击/菜单/配置关闭造成的中断。
- 还手使用 `GOAL_COMMON_AttackTunableSpin(... NPC_ATK_R1, TARGET_HOSTPLAYER ...)`。约 4 秒后停止提交攻击目标。该队友回到待机或移动动画后再发出表情 98。
- 游戏 AI 脚本使用 Lua 5.0。取列表长度用 `table.getn`。随机与还手计时使用原生计时槽 12 和 13。

### 3.3 表情与菜单

- `mod/src/gesture.rs`：帕奇蹲使用已支持的持续姿势 90。自动持续姿势从每名队友实际起势开始计时，约 4 秒后收势。
- `mod/src/gesture.rs:449`：`gesture::automatic`，供自主行为复用现有原生表情管线。
- `mod/src/movement.rs`：Start 根菜单用 UI 状态 28 检测，置物包等子菜单用 31/32。打开菜单时冻结克隆体移动，关闭时恢复原标志。
- `mod/src/lib.rs:1529`：`world_transition` 只排除无玩家和加载阶段；玩家死亡不再被误当成不能播放表情的加载状态。
- 原有 `world_busy` 仍包含玩家死亡，继续保护召唤管理器等不能在死亡期间访问的逻辑。

### 3.4 常量，避免冲突

| 含义 | 值 |
|---|---:|
| 还手 AI spEffect 信号 | `15513` |
| Start 菜单抑制 flag | `6751` |
| 自主行为启用 flag | `6752` |
| 友伤启用 flag | `6753` |
| 玩家原生命中效果 / 目标标记 | `20011465` / `20011472` |
| 原有表情开始 / 收势 spEffect | `15515` / `15514` |
| 原有受击监听 spEffect | `14010` |
| 原有手势编码 flags | `6740..6749` |
| 原有收势 armed flag | `6750` |
| 下指 | `22`，常见动画 `80220` |
| 帕奇蹲 | `90`，动画 `80900/80901`，收势 `80902` |
| 欢呼 | `60 / 70 / 71`，动画 `80600/80700/80710` |
| 还手结束后的「你想怎样」 | `98`，起势动画 `80980` |

## 4. 构建与部署

在仓库根目录 `D:\Projects\ER-Echo` 操作。

Lua 有修改时先重新打包，之后构建 DLL 与验收使用的 payload。

```powershell
python tools\pack_command_ai.py
powershell -NoProfile -ExecutionPolicy Bypass -File mod\build.ps1 -BuildOnly
powershell -NoProfile -ExecutionPolicy Bypass -File tools\package_payload.ps1 -SkipBuild
```

`-BuildOnly` 生成 `mod/target/release/er_echo.dll`。实机脚本为每次测试复制本轮 payload，校验 DLL 和 binder 哈希，并检查 me3 实际挂载的路径。

Rust 测试所需工具链路径与 `mod/build.ps1` 一致：

```powershell
$env:Path = "$env:USERPROFILE\er-tools\binutils\mingw64\bin;$env:USERPROFILE\.rustup\toolchains\stable-x86_64-pc-windows-gnu\lib\rustlib\x86_64-pc-windows-gnu\bin\self-contained;$env:USERPROFILE\.cargo\bin;$env:Path"
cargo test --manifest-path mod\Cargo.toml --release --lib
python -m unittest discover -s tests -v
```

**不要运行 `cargo fmt --all`。** 本仓库现有大量源码并不按当前 rustfmt 风格排版，全量格式化会制造大量无关 diff。修改局部代码时保持原文件风格。

## 5. 启动新版与确认加载

正常退出旧游戏进程后，可用技能中的实机脚本启动本轮候选，自动复制存档并留存日志。

```powershell
$runner = Join-Path $env:USERPROFILE '.codex\skills\er-echo-mod-dev\scripts\offline_session.py'
python $runner vanilla
python $runner convergence
```

旧 ME2 安装的管理员启动入口为：

```text
D:\Program Files (x86)\Steam\steamapps\common\ELDEN RING\Game\mods\ER-Echo\launch-er-echo-admin.bat
```

该启动器会请求管理员权限，需要本机用户确认 UAC。普通启动器若再次出现 `+0x1EBCEF9`，不要反复启动或强杀。

进入游戏后：

```powershell
python tools\ipc_client.py autonomy_status --wait 8
```

必须满足：

- 握手显示 `er_echo.dll v0.2.1`。
- 回执 `ok=true`，不再是 `unknown command`。
- 日志出现 `autonomy: random movement and reactions=true`。
- `enabled=true`、`retaliation_signal=15513`。

日志与诊断文件位于游戏根目录：

- `er_echo.log`
- `er_echo_heartbeat.txt`
- `er_echo_status.json`
- `er_echo_chrs.json`（执行 `dump_chrs` 后生成）

常用命令：

```powershell
python tools\ipc_send.py autonomy_status
python tools\ipc_send.py autonomy_test --arg event=death
python tools\ipc_send.py autonomy_test --arg event=boss
python tools\ipc_send.py autonomy_test --arg event=camp
python tools\ipc_send.py gesture_status
python tools\ipc_send.py movement_status
python tools\ipc_send.py dump_chrs
python tools\ipc_send.py status
```

`autonomy_test` 只验证“反应 → 表情”的播放链路，**不能代替**真实死亡、Boss 血条和营地死亡检测测试。

## 6. 实机验收清单

### A. 随机移动与随机表情

1. 在没有敌人、没有指挥、玩家存活且队友落地的安全区域等待 60 秒。
2. 每隔数秒观察队友，必要时反复 `dump_chrs` 对比 `world_pos` 和 `animation`。
3. 应看到不同队友独立地：
   - 短距离移动后停下，不持续远离玩家；
   - 或播放一次表情后恢复；
   - 或继续原地等待。
4. 移动应为原生寻路，不能穿墙、坠空、瞬移或一直朝一个方向跑。
5. 玩家走远后应恢复原生跟随。

目前没有随机动作专用日志，判断依据应是实际动画和坐标变化，不要只看 `autonomy_status`。

### B. Start / 置物包菜单抑制

1. 等队友开始一次随机移动，立刻打开 Start 或置物包菜单。
2. `movement_status` 应显示 `menu_open=true`、`active=true`，`frozen` 为在场队友数。
3. 菜单期间位置不再因自主行为变化，也不应开始新的随机移动/表情目标。
4. 关闭菜单后恢复介入前的移动状态，不能永久冻结。

### C. 友伤连续受击还手

```powershell
python tools\ipc_send.py friendly_fire --arg on=true
```

也可沿用项目原有的 `ipc_client.py` JSON 参数方式。

1. 选择同一名队友，在 8 秒内实际击中 3 次；不要换成不同队友。
2. 第 1、2 次后 `autonomy_status.actors[].hits` 应增加，不应还手。
3. 第 3 次后应看到：
   - 日志 `autonomy: ... retaliates against the host for 4 seconds after 3 hits`；
   - `retaliations` 增加；
   - 该队友接近玩家并做约 4 秒轻攻击；
   - 随后播放 98 的表情并停止。
4. 玩家仍应保持友军关系，不能永久追击。
5. 对照测试：友伤关闭、由敌人造成伤害、只攻击一次、攻击不同队友，都不能触发。
6. 检查玩家受到的是友伤倍率伤害，不要误改全场伤害。

**这是最高风险验收项。** 如果失败，先看第 7 节的 15513 与 `TARGET_HOSTPLAYER` 排查说明。

### D. 玩家死亡反应

分别做两项：

- `autonomy_test --arg event=death`：验证表情播放。
- 让玩家真实死亡：验证 HP 下降沿检测。

预期：30 帧调度延迟加 1–2 秒个体延迟后，队友做下指 `80220` 或帕奇蹲 `80900/80901`。帕奇蹲约 4 秒后收势 `80902`，`gesture_status.active` 最终清空。复活后验证反应只触发一次。

### E. Boss 击败反应

1. 进入 Boss 战，确认 `autonomy_status.bosses > 0`。
2. 正常击败 Boss，确认对应 HP 归零。
3. 约 2 秒调度延迟加个体延迟后，应出现 60/70/71 之一，`last_reaction="boss"`。
4. 离开 Boss 区域、换图或玩家死亡不能误记为 Boss 胜利。

再用 `autonomy_test --arg event=boss` 单独验证播放链路，但不要把该结果当成检测通过。

### F. 营地清空反应

1. 找至少 2 个相近敌人，确认 `nearby_enemies` 增加。
2. 正常击杀至少 2 个并清空附近敌人。
3. 清空持续约 90 帧后出现 `pending.event="camp"`，随后欢呼，`camp_kills` 归零。
4. 只杀一个、仅离开敌人、换图不能触发。

### G. 优先级与回归

- 战斗/警戒中不能插入随机表情或随机移动。
- Points Forwards / Beckon 指挥优先，不能被随机行为抢目标。
- 受击应中断当前随机动作，之后不能卡死在表情状态。
- 梯子、跳跃、读图时不执行随机目标。
- 原有玩家表情跟做、持续姿势收势、装备交付仍正常。
- `[ai] autonomy=false` 重启后：随机移动/表情、还手、死亡/胜利反应全部关闭；原有表情跟做和指挥应保留。

## 7. 失败时优先排查

### 7.1 第三次击中后没有还手

先看日志是否出现：

```text
autonomy: SpEffectParam 15513 unavailable; retaliation skipped
```

- 若有：当前参数表没有 15513，不能继续硬用。参考 15514/15515 的同族 AI 信号，选择当前游戏和 Convergence 都确认存在、短时长且无副作用的信号，再同步修改 Rust 常量与 Lua 两处 `15513`。
- 若没有，检查 `hits` 是否增长：
  - 不增长：检查队友实际掉血、`host_hit_signal_ready`、玩家出招是否命中和 8 秒窗口。队友硬直但不掉血时，核对友伤效果 `20011466` 的底层物理、元素和异常积累倍率。
  - 增长且 `retaliations` 增加：说明 Rust 已发信号，查 Lua 是否收到 `INTERUPT_ActivateSpecialEffect`。
- 如果 Lua 收到但仍不攻击，重点验证 `GOAL_COMMON_AttackTunableSpin` 是否允许 team 47 显式攻击 `TARGET_HOSTPLAYER`。
- 不要永久修改 `team_type`，不要关闭 `is_buddy_ai`，不要把玩家永久设为敌人。旧交接文档已经记录这些路线会破坏跟随/巡逻。

### 7.2 完全没有随机行为

按顺序检查：

1. 新版 `096720_logic.luabnd.dcx` 是否由 ModEngine 实际挂载，而不是只改了源码 Lua。
2. `autonomy_status.enabled` 与日志中的配置值。
3. 配置应用后 flag 6752 是否为 true；菜单关闭时 flag 6751 应为 false。
4. 当前是否其实处于战斗/警戒、敌人很近、梯子、跳跃或指挥模式。
5. 专用 AI `companion_command::installed()` 是否为 true。
6. 若随机表情有而移动没有，重点查 `CheckDoesExistPath` 与固定导航点；若移动有而表情没有，查 `GOAL_COMMON_WaitWithAnime` 是否被原生逻辑立即重规划。

### 7.3 Boss/营地误报或不报

- Boss 检测依赖当前版本的 `CSFeManImp.boss_health_displays`，必须同时满足“出现过 Boss 血条”和“HP 归零”。
- 营地击杀只在曾经进入跟踪集合的敌人上计数；敌人只是卸载或离开不能计数。
- `autonomy_test` 会绕过检测，不能用它证明检测正确。

### 7.4 持续姿势不结束

- 确认 90 由 `Gesture::looping` 识别。
- 查看 `gesture_status.active` 的 `elapsed_frames`，再用 `dump_chrs` 确认收势 `80902` 和后续待机。
- 新表情、战斗、受击、指挥、读图都应能打断，不能让 `HIT_WATCH` 或 playing 状态永久残留。

### 7.5 崩溃

- 启动即崩溃且偏移 `+0x1EBCEF9`：使用管理员启动器，先排除 Overlay 问题。
- 进入游戏后才崩溃：保留 `er_echo.log` 末尾、`er_echo_heartbeat.txt`、Windows Application Error 的异常码/偏移和复现步骤。
- 可以用 `[debug] safe_mode=true` 做对照；安全模式会关闭自主行为及既有高风险功能。
- 不要在死亡/加载期间访问 `SummonBuddyManager`，不要直接写角色物理坐标。

## 8. 本轮实机验收

原版 1.17.2（exe `2.7.2.0`）通过 me3 离线加载独立 `.sl2` 副本。IPC 握手为 `er_echo.dll v0.2.1`，`autonomy_status` 回执成功，`enabled=true`，还手信号为 `15513`。

| 验收项 | 实测证据 | 状态 |
|---|---|---|
| A 随机移动与表情 | 静置约 62 秒，三人分别出现移动动画，最远距玩家 5.6 米。观察到 `80600` 和 `80090`。 | 通过安全区实测 |
| B Start 和置物包 | 开门前一名队友在相邻采样间走了 0.29 米。根菜单和置物包内都回报 `frozen=3`，三人坐标保持不变。关闭后回报 `frozen=0`，再次观察到移动。 | 通过 |
| C 友伤与还手 | 用双手重攻击在约 5 秒内连中同一名队友三次，HP `393 → 372 → 351 → 330`。玩家 HP `680 → 608`，还手约 4 秒停止，随后采到表情 `80980 → 80981 → 80982`。 | 三击、还手和收尾通过 |
| D 真实死亡 | 玩家被敌人击杀后约半秒进入反应，观察到帕奇蹲 `80900`。其他队友在交战或受击。复活读图后反应计数仍为 1。独立的诊断播放覆盖 `80900 → 80901 → 80902`。 | 真实死亡触发和复活去重通过，完整收势由诊断场景验证 |
| E Boss | 无 Boss 的安全区回报 `bosses=0`，诊断命令播出 `80600`。原版隔离存档已到求学洞窟战斗段，探针找到 `10003100` 对应的存活角色，本轮路线未进入雾门。 | 待完成真实 Boss 血条出现、击杀，以及弃战和读图对照 |
| F 营地 | Convergence 隔离存档以 10% 敌人血量实战。复测从 10 名附近敌人开始，击杀计数最高为 5。附近敌人数归零后记录到 `pending.event="camp"` 和 `last_reaction="camp"`，三名队友均采到欢呼 `80700`。原版求学洞窟单次计分从 0 增至 1 后清空附近目标，未触发欢呼。 | 真实清场、三人欢呼和单次计分对照通过，离开幸存者的对照待补 |
| G 回归 | 敌方造成的伤害未增加玩家命中计数。`autonomy=false` 时，待机 23 秒未出现自主表情，反应诊断命令被拒绝，下指 `80220`、前进和召回仍可执行。原生跳跃采到 `3202010 → 3202040 → 3202100`，同期未采到自主表情。置物包原生放置君王军大剑后仅一次交付给最近队友，日志确认地面实体和档案写回，采到捡拾 `60071`。 | 配置关闭、旧指挥、玩家跳跃采样和装备交付通过，队友爬梯待复测 |

原版 A/B 和诊断播放记录在 `build/echo-qa-vanilla-bz9j7xpy/autonomy.jsonl`。C 的完整还手和收尾在 `build/echo-qa-vanilla-79chd7oh/autonomy.jsonl`，D 的真实死亡在 `build/echo-qa-vanilla-wfsl5v1s/autonomy.jsonl`。关闭配置在 `build/echo-qa-vanilla-i98twnxt/`，洞窟单次计分和跳跃分别在 `build/echo-qa-vanilla-19k746ko/` 和 `build/echo-qa-vanilla-pru71c7e/`，真实装备交付在 `build/echo-qa-vanilla-c3xn5qep/`。Convergence 的走动、表情、菜单和首次清场记录在 `build/echo-qa-convergence-hc42u8fy/`，三人欢呼的清场复测在 `build/echo-qa-convergence-hd9clyf2/autonomy.jsonl`。每条样本包含角色 handle、HP、动画和位置。

候选已重新构建并打包。Rust 55 项、Python 3 项通过，`git diff --check` 通过。Convergence 3.0.4.0 已通过 me3 离线进档。根菜单和置物包都回报 `frozen=3`，关闭后回报 `frozen=0`，观察到自主表情 `80240`、`80710` 和 `80250`。上一轮驻留游戏和加载器已经退出，队伍配置已按测试前快照恢复并通过哈希校验。
