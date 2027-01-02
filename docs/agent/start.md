# 本机 Agent 快速接入

想在同一次游戏中持续输入文字、临时改口或接入外部角色，可在完成第 1 节后转到 [Voice V0](../voice/start.md)。两个角色入口共用一个控制名额。

仅限离线单人。默认关闭，普通安装无需另装 Python。要启用，请用 **Python 3.11**，只需标准库。每个 PowerShell 窗口都在含 `er_echo.dll` 和 `er_echo.ini` 的**插件目录**运行命令。原版是 `Game\mods\ER-Echo`，法魂是 `ConvergenceER\er-echo`。

## 1. 启用

先退出游戏，停止导表、Director 和其他 IPC 监听。第一次执行以下命令会初始化本机私有目录，选择一号队友、开阔感知和回环端口 7811。模型可以看到玩家周围 35 米内未交战的敌人，可能提前发现隐藏敌人。仅修改当前插件的 `[agent]`，不会覆盖旧版 `[ipc]` 或队友档案。

插件与 Bridge 请使用同一版本。接管期间，一号空闲时会用原生战斗 AI 迎敌，明确的行动指令优先，其他队友照常活动。玩家要求停手时，已有任务使用 `cancel`，无任务且 `native_combat=true` 时使用 `position` 的 `cease` 模式，偏移为零。`combat_order` 是同一角色在本次接管中的持续战斗设置。停手后为 `cease`，不会因当前动作计时结束而恢复攻击。需要撤回跟随用零偏移 `position(retreat)`，恢复自由战斗用 `position(resume)` 或明确下达攻击。确认恢复的回执为 `resumed`。普通归队仍是一次 `move(recall)`。控制断开后，队友恢复完整的原生 AI。

```powershell
python -B -m tools.agent_setup enable
python -B -m bridge.agent_server serve --control session --slots 1
```

保持此窗口开启。默认目录为 `%LOCALAPPDATA%\ER-Echo\agent`。多套安装请在各自的**每个窗口**先设置相同的 `$env:ER_ECHO_AGENT_DIR`，每套安装指定不同的本机绝对路径，首次使用时目录必须尚未创建。选择插件目录外的用户私有位置，勿共享、上传或打印 `game.key` 和 `endpoint.json`。能读取此目录的程序都必须可信。

## 2. 接入角色

启动游戏，进档并召出一号。在第二个窗口查询战况，再启动角色，要求一号归队一次。启动前可用 `python -B -m agent run --help` 查看参数。安装包只含正式运行入口，`replay` 是源码仓库的测试命令。

```powershell
'{}' | python -B -m bridge.agent_cli call get_battlefield
python -B -m agent run --mode A --slots 1 --order recall
```

单次查询只读。若提示 `disconnected`，请检查两个窗口的目录设置、游戏是否已重启、Bridge 是否正在运行。若提示 `inactive` 或 `not_granted`，检查占用控制权的会话、出战号位和游戏状态。只有收到 `completed` 和 `arrived` 才能确认归队成功。

用 Ctrl+C 先停止上一个角色。试跑 C 模式时可以直接使用包内的[本地评分示例](../../agent/utility_role.py)。它根据血量、距离和可见威胁在沉默、提醒和归队之间选择，核实到达后才回应。它只演示事件和动作流程，不理解自然语言，也不需要账号。

```powershell
python -B -m agent run --mode C --slots 1 --model python -B -m agent.utility_role
```

要接入能理解角色设定的 Agent，将下方示例路径换成自己的可信本机适配程序。安装包不含语言模型或账号。B 模式加 `--goal protect` 可指定回护目标。

```powershell
python -B -m agent run --mode C --slots 1 --model python -B C:\LocalAgent\decide.py
```

适配程序在每轮判断时读取 stdin 的一行 UTF-8 JSON，包含 [Skill](../../agent/skills/er-echo-role/SKILL.md)、观察和可选动作。stdout 只返回一行 JSON，沉默用 `{}`，说话用 `{"say":"小心。"}`，行动则原样返回 `actions` 中的一个对象。适配程序拥有当前用户的本地权限。

## 3. 改用 MCP 客户端

停止上面的角色和 Bridge，再从插件目录运行 `python -B -m bridge.agent_server serve --control mcp --slots 1`。在支持 stdio 的客户端里添加下列配置，把 `cwd` 换成本机实际插件目录，必要时把 `command` 换成 Python 3.11 的绝对路径。若自定义了私有目录，也要让客户端继承同一个 `ER_ECHO_AGENT_DIR`。

```json
{
  "mcpServers": {
    "er-echo": {
      "command": "python",
      "args": ["-B", "-m", "bridge.agent_mcp"],
      "cwd": "D:/Games/ELDEN RING/Game/mods/ER-Echo"
    }
  }
}
```

先用 `get_battlefield` 看 `control`、`grants` 和队友实例，再用 `get_abilities` 确认当前能力。Agent 1.2 提供 12 个工具，含点名施法、救援规则、表情和短期回顾。命令引用的观察最长有效 2 秒，超时请重新看战况并决定。若客户端不支持主动唤醒，持续陪玩请用第 2 节的角色宿主。宿主每轮给适配程序约 1.9 秒，过时的选择会丢弃。

## 4. M2 分工与站位

使用同一版的 DLL、AI、Bridge 和角色宿主。要给一号、二号分配不同任务，先在上方 `enable` 和 `serve` 两处都设置 `--slots 1 2`。单角色的 `--slots 2` 只授权二号，角色参数 `--slots all` 也不能扩大授权。示例使用持续的 session 入口，每次选一条运行，Ctrl+C 释放该控制会话。

```powershell
python -B -m agent run --mode A --slots 1 --order focus:force:lock --ttl-ms 10000
python -B -m agent run --mode A --slots 1,2 --order focus:weights:80:30:10:60
python -B -m agent run --mode A --slots 1 --order position:once:1:3
python -B -m agent run --mode A --slots 1 --order position:follow:-2:3 --ttl-ms 15000
python -B -m agent run --mode C --slots 1 --model python -B -m agent.utility_role --tactics
```

- 第一条只追击玩家当前锁定的已知目标。也可用 `focus:prefer:ally2` 协助二号，或用 `focus:force:attacker` 追击已确认的近期攻击者。没有对应线索时先重新观察。
- 第二条的四个数依次为保护玩家、配合玩家锁定、优先低血和分散攻击，各 0～100。它们只影响选敌。招式选择由游戏 AI 负责。
- 站位使用玩家角色的前向米数、右向米数。第三条前进 1 米、靠右 3 米。第四条保持右后方偏移。`hold` 保持下令时的目标点，`follow` 随玩家移动。任务最多持续 15 秒。需要长时间陪玩时，在新观察中重新评估。
- 最后一条是可选的离线评分示例。角色可以不采取动作。要理解自然语言和人设，请改用自己的本机决策适配程序。

同一场战斗中发不同指令时，保持同一个 MCP 或 CLI session。每次写入都带上最新 `context`、本次授权的 `targets` 子集、唯一 `request_id` 和 `ttl_ms`，另加下表所列的一个对象。敌人 ID 必须来自这次观察的 `contacts`。不要跨会话或换图复用。

| 工具 | 额外参数示例 |
|---|---|
| `focus` | `"policy":{"mode":"force","enemy_id":"E1","protect":0,"assist":0,"finish":0,"spread":0,"hold_ms":1200,"chase_m":20}` |
| `position` | `"plan":{"mode":"follow","forward_m":-2,"right_m":3,"near_m":2,"far_m":4,"chase_m":12}` |

`force` 只指向选定敌人，`prefer` 给它加分，`weights` 由游戏侧持续选择并要求 `enemy_id` 为 `null`。核实效果时对照 `party[].order_enemy_id` 与实际 AI 目标 `enemy_id`。跟随超过外圈后向内圈靠近，追击不能超出指定上限。新版站位偏移半径最多 30 米，追击半径上限 50 米。指令到达、受阻、被玩家抢占或超时后，按原 ID 查询每位队员的结果。

仅当 `abilities.formation` 为真，才可用 `position` 向单个已授权队友下达 `formation` 或 `disband`。前者登记相对偏移，建议 `near_m=1, far_m=2`。后者两轴均为零。`formation_set` 和 `formation_cleared` 只确认设定和解除。持续状态从 `party[].formation` 读取，含 `forward_m`、`right_m` 和 `state`。状态依次可为移动中 `moving`、已在阵位 `holding`、暂离 `paused` 或受阻 `blocked`。不要循环续单。旧版无此能力时站位半径仍为 10 米，追击上限仍为 35 米。

仅当 `abilities.scout` 为真，单个已接管的空闲队友可以执行一次限时前探。语音宿主仅在主动战术的独立探路回合提供 `position` 的 `scout` 选项。选择原样提供的偏移或沉默，禁止在闲聊时自行构造。允许的前向与右向米数为 (16,0)、(12,-3)、(12,3)，near_m、far_m、chase_m 依次为 2、5、15，ttl_ms 最大 8000。已有阵位、停手、撤退、忙碌或战斗时不得发起。以 `completed/arrived` 为到达依据。

支持 `abilities.travel_heading` 时，稳定行进中的玩家快照可包含 `player.travel_heading_deg`。该角度来自短时水平位移，与角色朝向 `heading_deg` 共用坐标约定。方向缺失时不能发起前探。阵位和探路按行进方向投影，玩家接近原目标时前探目标最多更新一次，限于起点水平半径 24 米内，不重置时限。接近目标时还必须在行进方向领先玩家至少 2 米，才可报告探路到达。一次性站位和战斗方位仍取角色朝向。

## 5. M3 施法、救援和表情

一号需要已出战并获授权。先确认 `party[].spells` 中的记忆槽、法术编号、消耗、距离和 `reason`。每行是一次独立演示，运行中可输入 Ctrl+C 退出。敌人必须来自当前公开战况，`lock` 代表玩家已锁定的敌人。

```powershell
python -B -m agent run --mode A --slots 1 --order cast:6422:player
python -B -m agent run --mode A --slots 1 --order cast:6050:self
python -B -m agent run --mode A --slots 1 --order cast:4000:enemy:lock
python -B -m agent run --mode A --slots 1 --order cast:6900:enemy:lock
python -B -m agent run --mode A --slots 1 --order set_rule:6422:55:5000 --rule-ttl-ms 90000 --review-stdin
python -B -m agent run --mode A --slots 1 --order expression:rest:3000
```

- 第五条让一号在 90 秒内监测玩家血量。降至 55% 或以下时回防，靠近后施放治疗。缺蓝时等待，其他能施法的队员可接手。再次触发需血量回到阈值以上，且距离上次成功已满 5 秒。退出会话、玩家接管、角色失效或任务失败都可提前结束规则。
- 在同一个带 `--review-stdin` 的会话输入 `history`，或在同一 MCP 连接调用 `get_history` 并传入 `{"limit":16}`。只保留最近 120 秒内至多 64 条记录。换图、换权限或重连后可能没有先前记录。
- 起手为 `casting`，治疗或增益等效果已观察为 `effect_observed`，规则成功治疗一次为 `healed`。看到 `effect_unknown` 时无法确认命中。不要根据起手或动作结束推断命中或救援成功。
- 治疗玩家可从 35 米以内尝试靠近再施放。`aim=player` 保留当前战斗设置，`aim=rescue` 同时撤回跟随、停止自主攻击。对话端使用 `set_rule` 的 `standing=true` 登记常驻救援，`false` 关闭。以 `rule_enabled`、`rule_disabled` 和角色的 `rescue_rule` 确认设置。语音宿主在新鲜战况下另行下达治疗和跟随动作。外部控制器使用这些持续偏好也需要自行轮询驱动。未指定 standing 的限时规则按旧接口在游戏内执行。
- 当前按游戏可用参数识别治疗 6421～6424、增益 6050 和 6600、攻击魔法 4000、攻击祷告 6010 和 6900。仅使用已装备的记忆和触媒。版本差异或特殊法术可返回 `unsupported`。
- 动作名支持 `point`、`beckon`、`cheer`、`point_down`、`rest`，也可以用 `happy` 和 `calm`。只有休息姿态可指定保持 500～10000 毫秒，默认 3 秒。队友指前和招手只作表演。

## 6. 检查安装和响应时间

完整解压 Windows Setup 后再运行安装。进入安装后的插件目录，先运行以下命令，可以在没有仓库源码和模型账号的机器上检查 Python、工具入口和配置文件是否齐全。

```powershell
python --version
python -B -m tools.agent_setup --help
python -B -m bridge.agent_server serve --help
python -B -m bridge.agent_cli --help
python -B -m agent run --help
Test-Path .\agent\skills\er-echo-role\SKILL.md
```

- MCP 客户端和角色宿主只能有一个控制者。旁观端可同时读战况。断线、传送或重召后要重新读取授权及角色实例。若宿主因断线退出，等 Bridge 和游戏恢复连接再启动，别重发旧命令。
- 排查迟到的动作时，在 `agent run` 的 `--model` 前加 `--timing`。角色进程在标准错误中报告本机测量。耗时包括宿主与适配程序往返，外部模型的服务端耗时需另查。没有本机模型适配程序时也可以用第 2 节的评分器。
- 开发者需要跨进程测量时，在启动 Bridge 的窗口设置 `$env:ER_ECHO_BRIDGE_TIMING='1'`，游戏启动器进程需继承 `ER_ECHO_AGENT_TIMING=1`。重新启动相应进程后生效。按请求 ID 关联 Bridge 标准错误和游戏 `er_echo.log`，同一台 Windows 机器的 `qpc_ns` 以纳秒计。帧间隔、模组回调耗时、游戏接收与动作完成分别统计。计时会增加日志量，并记录请求 ID。测完关闭这两个窗口，再从普通环境启动。

## 7. 暂停、调整或切回 v1

- 用 Ctrl+C 退出角色即可暂停，恢复时重新启动角色。若只需观察，启动 Bridge 时去掉 `--control session --slots 1`。只有所选入口的第一个持续会话可以写入。[协议与工具定义](v1.schema.json)
- 调整权限前先退出角色、Bridge 和游戏。在 `enable` 与 `serve` 两条命令后使用相同的选项，如 `--port 7812 --slots 1 2 --perception party`，再重启游戏和角色。角色端多号位写作 `--slots 1,2`，`--slots all` 仅控制已授权、存活的成员。常规接入统一使用 `open`。底层命令的 `party` 仅显示队伍。旧命令中的 `shared` 会按 `open` 处理。
- 使用 Setup 导表、旧 Director 或旧 IPC 工具前，先停止角色、Bridge 并退出游戏。运行下方命令再重启游戏。同一时间只启动一个监听者。停用保留本机密钥，重新启用时可复用。

```powershell
python -B -m tools.agent_setup disable
```

如需在 Setup 导表，请先关闭 Agent，退出所有占用游戏端口的进程。确认旧 `[ipc]` 配置与导表工具一致，默认地址为 `127.0.0.1:7811`，然后再启动导表与游戏。仅换一个 Bridge 端口不能让同一个 DLL 同时连接两种协议。停用命令不会重写旧 IPC 配置。导表结束后退出游戏和旧监听者，再按第 1 节恢复 Agent。
