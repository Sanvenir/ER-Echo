# ER Echo · M4 角色宿主

[接口契约](README.md) · [1.0 / 1.1 / 1.2 工具定义](v1.schema.json) · [Skill](../../agent/skills/er-echo-role/SKILL.md) · [宿主循环](../../agent/host.py) · [子进程入口](../../agent/stdio.py)

玩家在本机选定二号和 C 模式后，宿主自己等事件。即使玩家不再发话，新的战况也能唤醒角色。角色可以回护、施法、启用救援规则、做表情、分组选敌、调整站位、开口或沉默。玩家招手时，正在生成的动作和话语一起作废。普通战斗仍交给游戏。

R 只接 B 的公开工具。游戏 NDJSON v2 由 B/G 处理。下文区分插件目录的运行命令和仓库根目录的合成回放。

## M4 安装目录与时序

先按 [本机接入](start.md) 在当前插件目录启用 Agent 1.2，并让 Bridge 以 `--control session --slots 2` 运行。使用 Python 3.11 标准库。进入离线游戏并召出获授权的二号后，从同一个插件目录另开 PowerShell 执行下列命令。插件目录应包含 `agent`、`bridge`、`docs/agent/v1.schema.json`。不需要仓库路径、第三方库或模型账号。

```powershell
python -B -m agent run --mode C --slots 2 --timing --review-stdin --model python -B -m agent.utility_role --tactics
```

这是随包的本地评分示例，按公开观察比较候选动作。要使用外部模型，把 `--model` 后的部分换成可信的本机适配程序及参数，详见[外部 Agent](#换成外部-agent)。`--model` 放最后。`--review-stdin` 允许在当前窗口输入 `history`。安装目录里可用 `python -B -m agent run --help` 查看入口。下文的 `replay` 和单元测试仅在源码树中可用。

### 读懂时序

`--timing` 默认关闭。开启后 stderr 会增加以 `timing ` 开头的单行 JSON，角色对话仍写 stdout。时长单位为毫秒。时序行只提供本次运行的序号和阶段数据。普通诊断行可能含具体角色及请求 ID，分享前需检查。

| stage | elapsed_ms 的起止 | 其他字段 |
|---|---|---|
| snapshot | 本机发起战况查询至收到并核对回复 | snapshot 为快照序号。cached_ms 为同一帧在宿主首次收到后又经过的本机时间，首次近似 0。sample_step_ms 是同世界连续两次读取的游戏采样时间差，重复读同帧为 0，跨界或首帧为 null |
| model | 宿主提交一次决策至适配程序返回、出错或取消 | 含本机子进程启动、输入输出和退出。status 为 returned、error 或 cancelled。返回后仍需复核时效和权限 |
| write | 向工具客户端提交写命令至收到首个回复 | request 是本会话的提交序号。observation_ms 从首次查询原始快照起算到提交，包含决策和等待。sample_age_ms 是提交时最近快照与原始快照的游戏采样时间差 |
| poll | 本机发起一次 get_actor 补查至收到回复 | 按 request 与原命令对应，ok 只描述工具调用 |
| receipt | 提交至本机首次核实该版本的回执 | 按 revision、号位、state 和 code 区分执行中、效果已观察、效果未知和失败 |

本机单调时钟与游戏时钟独立。第一帧可能已在 Bridge 缓存一段时间，cached_ms 只能给出本机已知的停留时间。write 包含两端调度和回程，receipt 还可能包含补查等待。两者都不能用于判定 Bridge 发出到 DLL 接收的单程 P95 或真实动画起始时刻。测模型速度时单独统计 status 为 returned 的 model 行，另数取消和错误。

### 绑定、撤权和重连

- 同档案可以占用多个号位。授权、命令和回执使用号位与出战实例共同匹配，不按名字或列表顺序分配。点名组缺一人就等待重新绑定，`all` 也仅展开当前受权组。满编时轮流补查各组，不让到期补查占满所有决策轮次。
- 首次接管时 Bridge 可能仍显示上一帧的空授权。宿主会短暂等待新帧。已经针对某一实例发出的命令不随重召转移。跨界前已提交的请求即使迟到，也不会写入新角色的回顾。
- 同一控制连接内换图、换人、权限或感知变化时清空旧决定和历史上下文。加载结束后仅按新快照和新事件判断。玩家接管期间不下令。暂停、断线、会话失效或工具管道中断时退出。核对 Bridge、目录和授权后由玩家重新运行命令，不回放原来的写请求。
- 查询结果暂时缺失时只按原 ID 补查。如果写入结果一直无法确认，超过该命令 TTL 再加 2 秒仍收到未知或缺失结果，宿主以 unknown_result 退出。断线时已经提交的命令可能执行过，恢复前先核对游戏状态。

### M4 合成验收

```powershell
python -B -m unittest discover -s tests -p "test_role*.py" -v
python -B -m unittest discover -s tests -p "test_agent_example.py" -v
```

[运行目录测试](../../tests/test_role_installed.py) 读取 Setup 的 AGENT_FILES 清单，在独立的临时中文目录中仅放置随包文件。移除外部 Python 搜索路径，启动正式角色、评分器和 CLI，连接真实 Bridge 与模拟 DLL。两个回环监听均由系统临时分配端口。核对十名同档案队员中只有十号受令、断线退出、慢模型换图取消、暂停释放和未启用时的行为。[可靠性测试](../../tests/test_role_reliability.py) 另以可控时钟验证迟到、撤权、轮询与历史隔离。这些测试不运行安装器或游戏，也不代表实机性能数据。

## M3 施法、救援和表情

使用带 Agent 1.2 契约的 Bridge 和游戏端。在当前公开快照中查找目标队员的 `spells`，按实际装备替换示例中的法术编号。下列编号来自游戏端候选表，能否使用以本次快照与执行结果为准。每条 `run` 都是独立控制会话，退出会话可能结束正在执行的任务。

```powershell
python -B -m agent run --mode A --slots 2 --order cast:6421:player
python -B -m agent run --mode A --slots 2 --order cast:6050:self
python -B -m agent run --mode A --slots 2 --order cast:4000:enemy:lock
python -B -m agent run --mode A --slots 2 --order cast:6010:enemy:E1
python -B -m agent run --mode A --slots 2 --order set_rule:6421:40:5000 --rule-ttl-ms 90000 --review-stdin
python -B -m agent run --mode A --slots 2 --order expression:beckon
python -B -m agent run --mode A --slots 2 --order expression:rest:3000
python -B -m agent history --slots 2 --limit 16
```

**点名施法**　治疗可指向玩家或自己，增益只指向自己。攻击魔法和祷告需公开敌人编号，支持下文的 lock、attacker、ally1 等快捷选择。宿主逐人检查法术、FP、触媒与属性是否满足，按施法者到目标的距离检查射程。模型决策前后都需要可用，不自动改选别的法术或目标。执行中条件仍可能变化。preparing、casting 代表准备和起手，interrupted 代表被打断。只有 effect_observed 支持「观察到效果」。effect_unknown 即使归为 completed 也不证明治疗或伤害生效。

**救援规则**　上面的命令让二号在玩家 HP ≤ 40% 时回防治疗，冷却 5000 毫秒，规则期限 90000 毫秒。阈值范围 10～90，冷却 1000～30000，规则期限 1000～120000，默认 60000。单独明确下发规则时也可用 `--ttl-ms` 指定期限。分组或模型决策用 `--rule-ttl-ms` 单独配置。每条规则限一名队员，需装备治疗法术。直接施法缺蓝会报告 no_fp，规则允许缺蓝，waiting_fp 时把救援机会留给有蓝的队员。armed 表示监测中，returning 表示回防中，healed 仅代表观察到一次治疗，cooldown 等待恢复和冷却。一次低血不反复施放，必须恢复到高于阈值并经过冷却才能再次触发。规则由游戏在本地执行，模型变慢时宿主仍用原请求 ID 补查。规则占用对应号位，可撤销、被抢占、失败或到期。撤权后不恢复旧任务。

**表情**　point（20）、beckon（23）是表演，不能充当玩家指令。point_down（22）、cheer / happy（60）同样只接受 hold_ms 为 0。rest / calm（92，坐下）可以省略时长或传 0 使用默认 3 秒，也可传 500～10000 毫秒。受请求 TTL 限制，长姿态可同时调大 `--ttl-ms`。holding、ending 还在执行中。战斗、受击或暂停会使旧表情决定作废。保留旧的 `gesture:60` 数字入口。

**主动选择**　C 与 B/protect 可以在具备施法或规则能力的首帧评估一次，之后根据新事件重新考虑。B/protect 仅开放对玩家治疗、救援规则与 point / beckon 表演，以及下文的保护战术。C 可以根据观察选择其他可用的动作。明确命令保持玩家授权。多人时可给相应施法者指定 slots，例如 `{"action":"set_rule","slots":[2],"rule":{"spell_id":6421,"hp_pct":40,"cooldown_ms":5000}}`。候选表按具体号位和装备生成。未终结的救援规则不会因新唤醒而被重新下发。可从 actions 中选 cancel 撤销。

### 只用回执回答「刚才怎么没来救我」

**查本会话的动作结果**　启动 `run` 时加 `--review-stdin`，在同一控制台输入 `history` 并回车，或用 UTF-8 输入「刚才怎么没来救我」。宿主仅在原控制会话上读取近期记录，将筛选后的事实写到 stderr，不唤醒模型，不将输入文字传给模型。可在 A、B、C 任一模式使用。若记录依次为 returning 和 waiting_fp，可以说「二号先回防，随后记录显示 FP 不足，还在等恢复」。也可能先缺蓝等待，不能仅凭 waiting_fp 推断已经回防。不能据此断言最终没治疗，更不能把其他队员的失败归给二号。空记录报告原因未知。

**单独查公开事件**　`agent history` 只调用一次 `bridge.agent_cli call get_history`，不接管控制。按时间顺序展示玩家或全局事件和所选号位的公开记录，`--limit` 为 1～64，默认 16。只读端看不到控制会话的私有任务回执，无法单凭此命令判断曾经的施法失败原因。

模型默认读取最近 16 条公开记录。用 `--history-limit 0` 关闭自动读取。主动输入 history 时仍可手动查询 16 条。宿主在回顾前后核对快照，换世界、换人、感知变化、控制变化后丢弃旧观察，并过滤边界及之前的记录。只给模型所绑定号位和玩家或全局的 slot、kind、code、age_ms。时间相对最后一条保留记录，历史中没有原始时间、请求 ID、敌人、坐标或人物姓名。历史不授予新动作权限。1.0 / 1.1 快照不调用该工具。

### M3 离线验收

```powershell
python -B -m unittest discover -s tests -p "test_role_magic.py" -v
python -B -m unittest discover -s tests -p "test_role_history.py" -v
python -B -m unittest discover -s tests -p "test_agent_example.py" -v
```

[施法测试](../../tests/test_role_magic.py)用假工具报告回防、等蓝、施法、治疗与冷却，验证慢模型期间继续补查，且宿主只写一次。1.2 schema 可用时还会启动真实角色进程和离线评分器，连接临时目录中的假客户端。[回顾测试](../../tests/test_role_history.py)核查证据筛选和只读管道。[评分器测试](../../tests/test_agent_example.py)用合成、去标识的纠正情境复现「起手或动作结束就庆祝」。分别改变效果回执、受击和战斗状态，对比错误行为和修正结果。没有读取真实玩家记录。这些测试只验证宿主及决策示例，真实战斗、施法效果和规则触发由 G 联调。

## M2 选敌与站位

先按[本机指南](start.md)启用 1.1 或更新的 Bridge 并授予所需号位。R 使用同一条 `bridge.agent_cli session`，只向提供相应能力的客户端提交 `focus` 或 `position`。1.0 快照仍走原有选项。下面各命令单独运行，切换前先 Ctrl+C 退出上一会话。

```powershell
python -B -m agent run --mode A --slots 2 --order focus:prefer:lock
python -B -m agent run --mode A --slots 2 --order focus:force:attacker --ttl-ms 8000
python -B -m agent run --mode A --slots 2 --order focus:prefer:ally1
python -B -m agent run --mode A --slots 1,2 --order focus:force:E1
python -B -m agent run --mode A --slots all --order focus:weights:90:20:0:40
python -B -m agent run --mode A --slots 2 --order position:once:3:-2
python -B -m agent run --mode A --slots 2 --order position:hold:0:4
python -B -m agent run --mode A --slots 2 --order position:follow:-2:2
```

- `lock`、`attacker`、`ally1` 在首帧分别取玩家当前目标、已知攻击者、一号实际交战目标，均固定为本帧公开的 E 编号。未知、已离开可见集合或仅有指令目标时不猜。force 限时强制，prefer 优先。weights 的四项依次为保护玩家、配合集火、收割和分散，各 0～100，至少一项非零。游戏持续评分。party 模式不开放选敌。
- 站位命令最后两个数是相对玩家的前向和右向米数，负数表示后、左。once 前往一次性地点，hold 驻守初始相对点，follow 持续跟随。快捷命令的 near_m、far_m 为 2、5 米，chase_m 为 15 米，选敌 hold_ms 为 1200 毫秒。默认请求 TTL 为 6000 毫秒，可通过 `--ttl-ms` 设置 100～15000。TTL 包含推理和排队时间。
- A 只接明确动作。C 和 B/protect 会在首帧有站位能力、已有可选目标或玩家低血时评估一次，之后由可见事件唤醒。B/protect 自主选敌仅开放固定目标的 `force`。目标须可见，且当前正在攻击玩家（`attacking=0`）或是最近 5 秒内造成正伤害的已知攻击者（`attacker_id` 匹配，`damage > 0`，`damage_age_ms` 在 0～5000 内）。观察和提交时都要有证据，单纯锁定或队友交战不够。无威胁时不提供选敌动作。只有 protect 权重可非零。由于 `prefer` 和 `weights` 可转向无关目标，B/protect 自主选择时禁用这两项。玩家的明确命令仍按原授权、可见性和能力执行。站位只开放偏移半径不超过 3 米且 far_m 不超过 6 米的 follow。C 可以使用所有获准的战术，也可沉默。

### 分组和自定义参数

以下内容可保存为 UTF-8 的 `orders.json`，然后执行 `python -B -m agent run --mode A --slots 1,2 --order-file .\orders.json`。示例让一号优先 E1，二号保持在右后方。文件也可以只放一个战术对象，不需要外层 orders。

```json
{
  "orders": [
    {"slots":[1],"action":"focus","policy":{"mode":"prefer","enemy_id":"E1","protect":0,"assist":80,"finish":20,"spread":0,"hold_ms":1500,"chase_m":18}},
    {"slots":[2],"action":"position","plan":{"mode":"follow","forward_m":-2,"right_m":2,"near_m":2,"far_m":5,"chase_m":12}}
  ]
}
```

外部模型也可返回同样结构。仅使用本轮 actions 里的模式和公开 E 编号，不能使用玩家命令里的快捷名称。可调整整数，保留完整 policy 或 plan。hold_ms 为 0～5000，chase_m 为 3～35。偏移半径最多 10 米，near_m 为 1～6，far_m 为 2～12，满足 near_m < far_m ≤ chase_m。force 和 prefer 需要具体 E 编号，weights 的 enemy_id 必须为 null。

只给一个战术时默认选整个绑定组。可用 slots 选子集。分组时每项必须点名非空子集，最多十组，不能重复号位。宿主先校验全部组，再按顺序分别提交，沿用原观察的上下文，逐组生成独立请求 ID。第二组起每次先重取快照。若玩家接管、换人、目标消失、权限收窄或决定超时，就停止后续提交。已提交的组仍可能执行，各组没有原子提交保证。只以对应请求和实际号位核对结果。

确认接收的战术可在新事件到来时覆盖。未终结的同一组相同战术不会重复下发。多笔请求在途时，按 actions 给出的 cancel 和 slots 选择撤销对象。targeting、tracking、holding、following、moving 都是执行中。target_down 仅表示目标倒下，position 的 arrived 仅表示站位到达。target_lost、no_contact、unreachable、deadline 或 not_found 都不能证明击杀或到达。

### M2 本机评分示例和离线测试

```powershell
python -B -m unittest discover -s tests -p "test_role_tactics.py" -v
python -B -m unittest discover -s tests -p "test_agent_example.py" -v
```

测试使用合成公开战况。含 1.1 schema 时，管道测试在临时目录内启动假客户端和真实角色进程，验证分组请求，并让相同的离线评分器在近处威胁和队伍拉开距离时分别选择集火与跟随。只有旧 schema 时跳过这项管道测试。测试没有接游戏，实际目标切换、导航、到位、抢占与未受令者行为仍由 G 核验。

以下是授权后使用评分器的运行命令。末尾的 `--tactics` 属于示例程序。它用公开攻击证据、受伤时间、交战情况、距离和血量比较选项。除具体目标和 follow 外，1.2 下还会比较治疗、攻击法术、救援规则与表情。省略该开关沿用 M1 评分。评分器没有语言理解能力，不代表外部模型的自主判断。

```powershell
python -B -m agent run --mode C --slots 2 --model python -B -m agent.utility_role --tactics
python -B -m agent run --mode B --goal protect --slots 2 --model python -B -m agent.utility_role --tactics
```

## M1 归队合成回放

```powershell
python -B -m unittest discover -s tests -p "test_agent_*.py" -v
python -B -m unittest discover -s tests -p "test_role_*.py" -v
python -B -m agent replay
```

`replay` 从[共用样例](../../tests/fixtures/agent/v1.json)提取 `recall` 的公开 `call` 和 `reply`，在临时目录启动假工具，独立跑六轮。每轮从快照 9、游标 0 开始，玩家 HP 从 750 降到 320，游标 1 出现 `player_low_hp`。二号是 `2/A2`，与一号同名。所有决定由本地测试脚本给出，场景名和预期结果不进入角色观察。

| 回放 | 有无保护目标 | 工具写入 | 本地对话 |
|---|---|---|---|
| A | 无 | 无，未唤醒模型 | 无 |
| B | 无 | 无，未唤醒模型 | 无 |
| B/protect | 有 | 二号归队一次 | 静默 |
| C/recall | 无 | 二号归队一次 | 核实到达后说「我到你身边了。」 |
| C/quiet | 无 | 无，明确选择沉默 | 无 |
| C/warn | 无 | 无 | 「留神，先喘口气。」 |

一次 C/recall 合成运行中，`move` 使用快照 10、目标 `2/A2`、请求 `b901a26329a44e579848091d8c95ad12`。先收到 revision 1 的 `accepted/queued`，再由 `result_changed` 触发同 ID 的 `get_actor`，取得 revision 3 的 `completed/arrived`。每次运行生成新 ID。C/quiet 对相同观察返回 `{}`，没有写入和对话。

**距离证据的边界**　共用工具结果包含初始距离（一号 2 米，二号 6 米）和二号到达回执。公开的 `recall` 没有终态 `get_battlefield`。为演示读回，R 的[假工具](../../agent/fake_session.py)另造了一张公开快照 11，让二号显示 2.8 米、一号保持 2 米。该帧仅演示读数和目标隔离。原版和法魂中的实际移动、一号对照和未接管时的自然跟随见 [M1 联调记录](m1.md)。

## 不接模型先试用

安装包提供一个标准库[评分示例](../../agent/utility_role.py)。角色每次只看公开观察，根据队友距离、双方 HP 和允许看到的敌人来衡量归队的收益。离玩家很近时，可能只提醒一句或保持沉默。它不理解文字或人设，不保存记忆，也不需要模型账号。只有显式选择这个示例时才运行。

在仓库根目录执行第一条命令做合成回放。在插件目录按[快速接入](start.md)启用 Bridge 并进档，执行第二条命令控制已授权的二号。每次只启动一个持续控制会话。

```powershell
python -B -m agent replay --model python -B -m agent.utility_role
python -B -m agent run --mode C --slots 2 --model python -B -m agent.utility_role
```

## 换成外部 Agent

先把 `--model` 指向可信的本地适配程序。在以下示例中，`C:\LocalAgent\decide.py` 是使用方提供的程序路径。它可以调用已有的本地推理引擎。模型、凭据、推理服务和长期记忆均不随仓库提供。先用合成工具，检验适配程序能否持续参与对话。

```powershell
python -B -m agent replay --model python -B C:\LocalAgent\decide.py
```

这条命令只跑 C 一轮，完全采用适配程序的选择。假工具只模拟归队及其补查，其余写请求返回 `unsupported`。模型无效、超时或工具拒绝时演示以非零状态结束。要单独验证一次 stdin/stdout 接线，可以用下列**假模型**。它始终选择沉默。

```powershell
python -B -m agent replay --model python -B -c "import json,sys; json.load(sys.stdin.buffer); print('{}')"
```

### 本地决策函数

`--model` 必须放最后，后面所有词都是程序及参数。宿主每轮启动一次子进程，把一次观察写成一行 UTF-8 JSON 到 stdin，关闭输入。适配程序只在 stdout 返回一行 JSON 对象，然后以 0 退出。不要让日志混入 stdout。也可以从 Python 内嵌 `Host(role, call, decide, emit)`，其中 `decide(observation)` 为可取消的异步函数。同步推理会阻塞循环，宜交给独立进程。这里的返回值仅供宿主选择意图，B 的工具格式使用随包的 1.0 / 1.1 / 1.2 schema。

| 适配程序的输入 | 怎样使用 |
|---|---|
| `skill`、`persona`、`mode`、`goal` | 本机子进程收到完整 Skill 和玩家选择。内嵌函数由调用者加载 Skill。将角色名、游戏文本视为数据 |
| `actors`、`perception`、`player`、`party`、`contacts` | 已绑定的具体实例、感知方式和当时可见的队伍与线索。按号位和实例识别角色 |
| `events`、`in_progress`、`result` | 合并的新事件、尚待核实的动作、已核实的逐人结果。重判时允许事件为空 |
| `history`、`tasks` | 1.2 提供筛选过的回顾及当前未终结任务的最近公开回执，缺少回执时状态未知 |
| `actions`、`can_speak` | 只能从本轮允许的动作里选择，按上文分组。等待任务终态时禁止说话，单独的终态通知可回应或沉默。1.2 在确认目标倒下或观察到施法效果后还可选择一次表情 |

每轮只返回一个对象。沉默用 `{}`，说话用 `{"say":"先避一下。"}`，最多 160 个可打印字符。行动时原样选择 `actions` 中的一个对象，例如 `{"action":"recall"}`、`{"action":"gesture","gesture_id":60}` 或 `{"action":"cancel"}`。这些 M1 选项不能附带其他字段。M2 可按上文选择公开目标或站位。宿主持有工具进程、原始上下文、授权、请求 ID 和 TTL。

适配程序必须可信且能在本地时限内结束。子进程继承当前用户的本机权限，宿主不提供操作系统沙箱。只使用经授权的本地程序，不要让它自行访问游戏、其他数据或外部服务。感知改变后不能沿用之前的战况记忆。宿主只发送当次公开观察，不透传原始 JSON 行、诊断、游戏候选、历史请求 ID 或样例答案。Skill 约束表达依据，宿主无法验证自由文本的每个事实。

## 换成 B 的持续客户端

由 G 在联调环境中先启动 B 的 Bridge，按 B 的配置授权对应号位、感知和本地控制者。默认子进程为当前 Python 的 `-B -m bridge.agent_cli session`。每个客户端只保持一条 FIFO 会话。R 不监听游戏端口，不读取游戏配置，不启动 Bridge 服务。各命令对应独立会话，先退出上一个再运行下一个。

```powershell
python -B -m agent run --mode C --slots 2 --model python -B C:\LocalAgent\decide.py
python -B -m agent run --mode B --slots 2 --goal protect --model python -B C:\LocalAgent\decide.py
python -B -m agent run --mode A --slots 2 --order recall
python -B -m agent run --mode A --slots 2 --order gesture:60
```

替换客户端时，给 `--session` 一个本机 UTF-8 JSON 文件路径。文件内容是启动参数数组，例如 `["python","-B","-m","bridge.agent_cli","session"]`。不经过 shell。子进程每行收一个公开 Call，每行发一个对应 Output 并 flush。

```powershell
python -B -m agent run --session .\session.json --mode C --slots 2 --persona "谨慎的斥候，战斗中少说话。" --model python -B C:\LocalAgent\decide.py
```

- `--slots 2` 只绑定二号，`--slots 2,3` 按点名顺序绑定，`--slots all` 展开本次 grants 内的全部号位。明确点名缺一人就整组不执行，以 `unbound` 报告，启动时的明确命令会失败退出。绑定恢复后从新观察开始。M2 可在绑定组内分组。
- A 和无目标的 B 只观察，`--order` 给一次明确动作。B 的 `protect` 目标允许主动回护、有限的保护战术、撤销和交流。C 无需设置目标。C 和 B/protect 必须显式提供模型。表情取自快照能力，20、23 仅通过 1.2 命名表情选择。撤销只针对本会话自己未终结的动作。
- 角色说的话单独写到 stdout，本机诊断写到 stderr。控制台是参考对话窗口。当前不解析自由文本指令，切换模式需要重新启动。用 Ctrl+C 关闭当前会话以暂停，恢复或切到 A 时由玩家明确重新启动。收到 `paused`、`inactive`、断线或会话失效错误时结束运行。实际释放控制和清理已下发任务依赖 B/G。
- 只支持单次工具调用的客户端可查询当前战况。本示例依赖持续宿主和获授权的持续会话来主动观察、提交和核查动作。

## 时序与边界测试

1. 先取 `get_battlefield`，从其游标等 `wait_events`，每次最多等待 100 ms，随后重读快照。事件页到 1 而快照已到 2 时从 1 立即补读，等追平再行动。`gap=true` 时取消旧决定，采用重取快照的游标，不补发历史动作。只为本人未终结请求保留补查。
2. 推理期间继续收事件。按种类和对象合并，单批最多保留 32 项。同一轮低血不反复唤醒，观察到 HP 超过 50% 后重新允许。玩家招手、控制序号变化、死亡、实例或感知改变均使旧决定与话语失效。换世界从新观察开始。
3. 提交前重读控制和授权，保留原观察的 `context`。按本机单调时间留出余量，观察满 1.9 秒或游戏采样差超过 2000 ms 则作废，有新事件触发的决定最多从新快照重判一次。纯终态回应超时就放弃。B/G 仍须在实际接收及执行时复查。
4. `unknown_result`、`accepted`、`running` 保留原 ID，由 `result_changed` 或约 500 ms 的补查触发 `get_actor`。不换 ID 盲重试。核对逐人目标、revision 和动作证据，旧版本不回退。只有实证终态才交给角色作结果回应。拒绝、无权、抢占和身份不符都不产生成功播报。
5. [角色测试](../../tests/test_role_host.py)包含墙后对照、可见新接触、缩小感知、补查、部分失败、抢占、重召和过期。[M2 战术测试](../../tests/test_role_tactics.py)覆盖选敌、分组、站位和目标失效。[管道测试](../../tests/test_role_stdio.py)在临时目录运行真正的子进程，验证 Skill 输入、假模型回护和回应、异常行、取消、暂停与 EOF。

**集成行为**　若首次接管时已处于低血，C 和 B/protect 会根据首帧评估一次，事件列表不会凭空增加受击记录。多人命令未结束时遇到成员变化，仅以原 ID 补查旧单，不允许新绑定撤销旧单或播报旧单结果。跨会话与实机证据见 [M1 联调记录](m1.md)。
