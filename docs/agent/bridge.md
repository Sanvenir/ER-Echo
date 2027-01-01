# ER Echo Agent 1.2 · 本机 Bridge

Bridge 使用 Python 3.11 标准库，游戏连接沿用 NDJSON v2，CLI 和 MCP 共用[十二个工具的定义](v1.schema.json)。1.2 在原有九个工具上加入 `cast`、`set_rule`、`get_history`，并扩展 `gesture`。安装后操作见[快速接入](start.md)。下列开发命令从仓库根目录运行。M3 回放使用模拟 DLL 和真实工具子进程。

## M4 性能与失联检查

### 模拟回放

在开发树根目录执行。测试只用合成队伍、临时用户目录和系统分配的回环端口，无需启动游戏。可以在任意临时目录中仅放入 `bridge/agent_*.py`、`docs/agent/v1.schema.json` 并用 Python 3.11 标准库运行服务和两个入口。角色宿主或外部模型的依赖另见[接入文档](start.md)。

```powershell
python -B -m unittest discover -s tests -p "test_bridge_m4*.py" -v
$env:ER_ECHO_TEST_SAMPLES = "100"
try {
    python -B -m unittest discover -s tests -p "test_bridge_m4_load.py" -v
} finally {
    Remove-Item Env:ER_ECHO_TEST_SAMPLES
}
```

[满编回放](../../tests/test_bridge_m4_load.py)将服务、CLI 和 MCP 放到与仓库隔离的临时目录运行，使用同名 10 人、每人 12 个记忆槽、32 个可见敌人和 32 条事件。CLI 每轮发一帧，读到相应快照后请求一个 10 人批次。目标采样间隔为 100 ms，若上一轮尚未完成就顺延。MCP 另测完整快照与十人回执。报告列出下列 P95，单位为毫秒。

| 字段 | 计时范围 |
|---|---|
| `sample_interval` | 模拟端相邻两次写入快照之间的时间，包含调度等待 |
| `view` | 模拟端写快照到 CLI 调用方读到同序号的公开快照，包含主动查询和解码 |
| `send_to_sim` | Bridge 写命令到模拟 DLL 读到整行，包含本机调度，不含游戏线程和动作 |
| `cli_ack` | 调用方提交 CLI 命令到收到模拟入队回执，包含往返与模拟端处理 |

### 实机计时

在启动 Bridge 服务的终端设置 `$env:ER_ECHO_BRIDGE_TIMING = "1"`，再按正常配置启动服务。默认关闭。只在服务进程的 stderr 为每次实际发送的命令输出一行，格式如下。

```text
agent_send request_id=batch_0 qpc_ns=123456789000
```

时间取自命令序列化后、写入 DLL 连接前的 `time.perf_counter_ns()`。握手、续租、补查、查重命中和本地拒绝不输出。诊断线程异步写入，队列上限为 1024 条，stderr 堵塞时可能缺样，计时时持续读取并核对配对数量。结束后停止服务，执行 `Remove-Item Env:ER_ECHO_BRIDGE_TIMING`，重新启动恢复默认行为。

在同一台 Windows 机器同一轮测试内按 `request_id` 匹配 DLL 的 `agent_perf stage=receive`。用接收端 `qpc_ns` 减去发送端 `qpc_ns`，再除以一百万得到毫秒。只统计双方均有记录的请求并单列未匹配数。游戏 `sample_ms` 属于另一时钟，不能直接参与相减。模型耗时、开始动作、最终效果需分别记录。

### 背压与恢复

- [快照时效](../../tests/test_bridge_m4_state.py)按 Bridge 单调时钟计算。超过 2 秒没有序号推进，战场、能力、指定队员和等事件返回 `unavailable`。旧帧与补查回执不能续期。过期观察发新命令仍为 `stale`，已知终态可以按原 ID 查回。下一次心跳暂停写租约，新帧到来后由仍在线的授权客户端续租，重新读取控制状态和授权。
- [管道背压](../../tests/test_bridge_m4_pressure.py)持续超过 3 秒时，CLI 长会话或 MCP 会撤销控制，包括 stdout 停读和输入队列满后持续无法入队。待发动作不会在恢复读取时补发。重新启动客户端并获取新快照。正常等待事件、模型计算或空闲本身不会触发这项保护。
- 游戏侧写缓冲在心跳检查时仍无法于 500 ms 内排空，Bridge 会断开该连接。等待中的命令可能为 `unknown_result`，重连不重放。旧任务 ID 不能用于新请求。
- [旧工具切换测试](../../tests/test_bridge_m4_legacy.py)在临时端口验证 Director 使用的 v1 监听器从等待 DLL 到已接受连接关闭全程保留端口，另一服务不能中途接管。Setup 导表使用独立监听逻辑，需单独验证。

## M3 联调

新版 DLL 发送 `hello.contract="1.2"` 并声明 `scoped=true`，Bridge 回显相同版本。首次 `lease` 同时提供 `slots`。DLL 只接管此列表与本地授权重合的号位，并在断开控制后交还原生 AI。缺少首条号位列表时，新 DLL 会拒绝握手，升级时请同步更新 Bridge。旧 DLL 未声明 `scoped` 时仍使用原有报文。双向证明使用 ASCII 文本 `ER-Echo/1.2|角色|session_id|nonce`。旧 DLL 保留 1.0 和 1.1 握手与各自的证明前缀。1.2 连接也接受完整 M1 最小快照和 M2 快照，方便 Rust 联调。旧快照没有的能力不补造，尝试新写入返回 `unsupported`。本地回顾同样可用于老版本。

### 先看谁能施法

[一人一敌的合成快照](../../tests/fixtures/agent/m3.snapshot.json)可紧凑序列化为一行送入已握手的 Bridge。样例法术 ID 只用于测试。实际执行时从 `get_battlefield` 或 `get_actor(target)` 读取该队友的 `spells`，从战场或 `get_abilities` 确认 `abilities.cast` 和 `abilities.set_rule`。每人返回当前已装备的 0～12 个记忆槽，槽位从 0 起算，可以不连续。下令填写 `spell_id`，不要把槽位当成法术编号。

| 读到的字段 | 用法 |
|---|---|
| `kind` | 治疗 `heal` 选择 `player` 或 `self`，增益 `buff` 选择 `self`，攻击魔法 `sorcery` 和攻击祷告 `incantation` 选择 `enemy`。跳过 `unsupported` |
| `fp_cost`、`range_m` | 当前装备的耗蓝和可用距离。执行时 DLL 还要核实实际装备、距离和目标 |
| `reason` | `ready` 可以尝试。其他值为 `unsupported`、`no_fp`、`requirements` 或 `no_catalyst`。按人读取，避免用一人的能力代替全队 |

以下各行是独立示例，对应同一份合成快照。实用时须带回观察时的上下文和授权实例，每个新意图使用新请求 ID。对同一队友新下达的有效任务可能覆盖原任务。

```jsonl
{"tool":"cast","arguments":{"request_id":"heal_1","context":{"session_id":"11111111111111111111111111111111","controller_id":"local_role","world_id":"W1","snapshot_seq":10,"sample_ms":10000,"control_seq":3},"targets":[{"slot":2,"actor_id":"A2"}],"ttl_ms":6000,"spell":{"spell_id":1001,"aim":"player","enemy_id":null}}}
{"tool":"cast","arguments":{"request_id":"attack_1","context":{"session_id":"11111111111111111111111111111111","controller_id":"local_role","world_id":"W1","snapshot_seq":10,"sample_ms":10000,"control_seq":3},"targets":[{"slot":2,"actor_id":"A2"}],"ttl_ms":6000,"spell":{"spell_id":1003,"aim":"enemy","enemy_id":"E1"}}}
{"tool":"set_rule","arguments":{"request_id":"guard_1","context":{"session_id":"11111111111111111111111111111111","controller_id":"local_role","world_id":"W1","snapshot_seq":10,"sample_ms":10000,"control_seq":3},"targets":[{"slot":2,"actor_id":"A2"}],"ttl_ms":120000,"rule":{"hp_pct":40,"spell_id":1001,"cooldown_ms":8000}}}
{"tool":"gesture","arguments":{"request_id":"sit_1","context":{"session_id":"11111111111111111111111111111111","controller_id":"local_role","world_id":"W1","snapshot_seq":10,"sample_ms":10000,"control_seq":3},"targets":[{"slot":2,"actor_id":"A2"}],"ttl_ms":6000,"expression":{"name":"calm","hold_ms":1500}}}
{"tool":"get_history","arguments":{"limit":12}}
```

**施法。** `enemy_id` 必填。玩家或自己用 null，攻击用公开编号。示例中的 E1 在观察帧和最新帧都必须对应同一可见实体，否则返回 `not_found`。只在出站命令的副本中翻译为内部引用，重试仍比较公开调用。DLL 按人判定 `not_equipped`、`wrong_target`、`out_of_range`、缺蓝、受击中断或目标丢失等结果。`preparing` 与 `casting` 都不证明生效。只有 `completed/effect_observed` 可以确认已观察到效果，`completed/effect_unknown` 表示动作结束、效果未核实。

**救援规则。** 玩家 HP 比例低于或等于 `hp_pct`（10～90）时，由游戏端回防并尝试治疗。恢复到阈值以上才允许下一轮触发，同时受 `cooldown_ms`（1000～30000）限制。规则按人占用任务，可被撤销或抢占，到期自动释放。受击中断、角色失效、目标不可达或效果无法确认也可提前结束，请核实最终回执。只有此工具允许 `ttl_ms` 为 1000～120000，其他写入仍为 100～15000。观察有效期仍为 2 秒。示例回放中先后出现 `armed → returning → waiting_fp → casting → healed → cooldown → armed`。其中 `running/waiting_fp` 表示等待蓝量恢复，也可能在回防前出现。缺蓝时不会占住其他队员的救援名额，不能报告治疗完成。直接使用 `cast` 缺蓝得到 `failed/no_fp`。要解除规则，调用 `cancel` 并让 `cancel_id` 指向原请求。

**表情。** 保留 `gesture_id`，也可改传 `expression`，二者互斥。Bridge 按 `gesture_ids` 校验后原样转发整个表达对象。1.2 中的指前和招手仅供队友表演。旧快照仍排除 20、23。

| `name` | 动作 ID | `hold_ms` |
|---|---:|---|
| `point`、`beckon`、`point_down` | 20、23、22 | 仅 0 |
| `cheer`、`happy` | 60 | 仅 0 |
| `rest`、`calm` | 92（坐下） | 0 取默认 3 秒，或 500～10000 毫秒。受任务 TTL 限制 |

**战斗回顾。** `get_history` 只读 Bridge 内存，取最近 1～64 条可见记录，按采样时间升序返回。每条只含 `sample_ms`、`slot`、`kind`、`code`、`request_id`。玩家和全局事件用号位 0。事件行的 kind 和 code 均为事件名，任务行使用工具名及实际逐人回执码。回执本身没有时间戳，使用接收时最近的游戏快照时间，不能据此估算精确施法耗时。

回顾保留最近 120 秒游戏采样内最多 64 条记录。滚动事件尾段、相同回执、过期 revision 和批次中未变化的行不重复记账。只读会话只能看到公开事件。换世界、断开、切换控制客户端或控制序号改变会清空旧回顾，感知变化需重连。回顾没有敌人编号或坐标，也不会为缺失回执补写原因。需要最新整批状态仍用 `get_actor(request_id)`。

### 无游戏复现

```powershell
python -B -m unittest discover -s tests -p "test_bridge_m3*.py" -v
```

[协议与进程测试](../../tests/test_bridge_m3.py)使用 G 的握手样例和临时回环端口，通过 `python -B -m bridge.agent_cli session` 和 `python -B -m bridge.agent_mcp` 回放施法、救援、表情、取消及回顾。[回顾边界测试](../../tests/test_bridge_m3_history.py)检查可见性、尾段和逐人去重、换人换图和重连。实际法术效果、回防路径、动作收势和玩家接管由游戏端另行验收。

## M2 联调

DLL 在 `hello.contract` 声明 `1.1`，Bridge 在 `welcome.contract` 回显。双向证明使用 ASCII 文本 `ER-Echo/1.1|角色|session_id|nonce`，角色分别为 `bridge` 和 `game`。原版 `1.0` 握手仍用原前缀。两版均为 `v=2`，禁止跨版本复用证明。1.1 可以接收完整的 M1 或 M2 快照。1.0 连接仅接受旧形状，旧快照不补造新字段，对新动作返回 `unsupported`。命令行、MCP 入口和控制租用方式不变。

[最小可下令快照](../../tests/fixtures/agent/m2.snapshot.json)包含一名玩家、二号队友和一个锁定目标。将整个 JSON 紧凑序列化成一行即可送给已握手的 Bridge。模拟 DLL 使用内部引用 `T7`，工具返回的玩家锁定、近期攻击者、队友目标和第一条接触记录均为 `E1`。

| 字段 | 宿主怎样使用 |
|---|---|
| `abilities.focus`、`abilities.position` | 为 true 才能尝试相应工具。以最新快照为准，MCP 工具列表只说明接口可用 |
| `stamina`、`max_stamina`、`heading_deg` | 玩家及队友的耐力与角色朝向。0° 为 +Z，朝 +X 转为正，不能据此推断镜头方向 |
| `enemy_id`、`attacker_id`、`damage`、`damage_age_ms` | 玩家锁定或队友实际目标、已知攻击者、近期伤害和距今毫秒数。受击仍可有伤害值而没有可见来源 |
| 队友的 `order_enemy_id` | 当前请求的目标。可与实际目标不同，不能作为已经转火的证据 |
| `contacts[].bearing_deg`、`height_m`、`boss` | 相对玩家朝向的角度，右侧为正，范围 −180° 到 180°。另有高差和 Boss 标记 |
| `engaged_by`、`attacking` | 已交战队友的号位数组、敌人正在攻击的号位。后者为 0 表示玩家，null 表示未知 |

未知读数保留 null。收到 `contacts_changed` 后重读快照。游戏端先按感知过滤再生成事件与游标。Bridge 在 `party` 下不公开敌人，接收旧版 `shared` 快照时只接受 `player_lock` 和 `party_contact`，在 `open` 下才接受 `unconfirmed`。所有角色引用均从**该帧可见集合**转换，不可见时输出 null。仅当 DLL 沿用同一内部引用时才沿用原编号。重新发现后若 DLL 分配新引用，Bridge 也会分配新编号。换世界或断线后清空映射。

### 从观察下令

下面两行是配合最小快照的独立调用示例。实际调用要取回完整的 `context` 和授权实例，每个新意图生成新 ID。给同一队友下第二条有效命令可能覆盖第一条。两个入口都把单次调用的结果和任务的最终效果分开处理。

```jsonl
{"tool":"focus","arguments":{"request_id":"guard_1","context":{"session_id":"11111111111111111111111111111111","controller_id":"local_role","world_id":"W1","snapshot_seq":10,"sample_ms":10000,"control_seq":3},"targets":[{"slot":2,"actor_id":"A2"}],"ttl_ms":6000,"policy":{"mode":"prefer","enemy_id":"E1","protect":60,"assist":40,"finish":0,"spread":0,"hold_ms":800,"chase_m":20}}}
{"tool":"position","arguments":{"request_id":"left_1","context":{"session_id":"11111111111111111111111111111111","controller_id":"local_role","world_id":"W1","snapshot_seq":10,"sample_ms":10000,"control_seq":3},"targets":[{"slot":2,"actor_id":"A2"}],"ttl_ms":8000,"plan":{"mode":"follow","forward_m":-2,"right_m":-3,"near_m":2,"far_m":5,"chase_m":15}}}
```

- `focus` 的 `force` 和 `prefer` 要求指定可见的公开编号。观察帧和最新帧必须都能把它映射到同一内部引用，否则返回 `not_found`。Bridge 只在转发给 DLL 的副本里将 `policy.enemy_id` 改为内部引用。重试比较的仍是公开调用，工具直接提交 `T7` 会得到 `invalid`。
- `weights` 要求 `enemy_id=null`。保护、协助、收割和分散四个权重均为 0～100 的整数，至少一项大于零。所有模式都要传四项权重、`hold_ms`（0～5000）和 `chase_m`（3～35）。持续评分和焦点保持由 DLL 执行。
- `position` 的 `once` 前往一次性偏移点，`hold` 驻守初始点，`follow` 持续按玩家位置与偏移跟随。前向和向右偏移均为 −10～10 米的整数，合成半径至多 10 米。近距 1～6 米，远距 2～12 米，追击 3～35 米，均为整数。Bridge 在 schema 校验后另核对半径与 `near_m < far_m <= chase_m`。一批目标共用一个计划，左右分站应按组分别下令。
- 两个动作均沿用 100～15000 ms 的整数 TTL、玩家抢占、覆盖和 `cancel`。逐人核实 `targeting`、`tracking`、`moving`、`holding`、`following` 等运行状态。完成依据为 `arrived` 或 `target_down`，超时为 `expired/deadline`。失败可为 `target_lost`、`unreachable`、`no_contact`。丢失线索本身不能证明目标死亡。

## R 可以直接跑的回护场景

在第一个 PowerShell 窗口启动模拟 DLL 和常驻 Bridge。它们只使用本机临时端口与临时目录。

```powershell
python -B tests/test_bridge_recall.py --control session
```

将它打印的 `$env:ER_ECHO_AGENT_DIR = '…'` 这一行复制到**第二个窗口**执行。在该窗口启动 R 的宿主，让它继承这个环境变量，工作目录指向 B 工作树，工具子进程命令用下面这一条。也可以直接启动它，手动逐行输入 JSON。

```powershell
python -B -m bridge.agent_cli session
```

```json
{"tool":"get_battlefield","arguments":{}}
```

1. 保持 stdin 开启。首帧可能短暂为 `inactive`，等 `control=ready` 且 `grants` 包含二号再使用。读取 `context.session_id`、`context.world_id` 和 `cursor`，用作 `wait_events` 的 `session_id`、`world_id` 和 `after`。建议每次等 100～500 ms。事件到达前可以继续等待。
2. 取得控制权约 1.5 秒后，模拟玩家降到 320/1000 HP。若开始观察时已经低血，直接按最新观察判断。需要回护时重新读取快照，使用它的完整上下文、二号实例和宿主新生成的请求 ID，按[契约示例](README.md)调用 `move`。用程序及时回传上下文，手动复制超过 2 秒会得到 `stale`。
3. 该演示仅开放一次二号归队。模拟 DLL 在执行过程中报告 `moving`，约 400 ms 后报告 `arrived` 或因期限不足报告 `deadline`。收到 `result_changed` 后用 `get_actor` 的 `request_id` 查证，再检查距离。保持沉默也可以，观察窗口不会代替角色下令。
4. 控制客户端退出后本次模拟结束。需要重跑时重新启动并使用新打印的目录。第二个窗口用 `Remove-Item Env:ER_ECHO_AGENT_DIR` 清掉临时设置，若原有自定义值则恢复原值。MCP 宿主改用 `--control mcp` 和 `python -B -m bridge.agent_mcp`。此交互场景仍为 M1，M2 的自动回放见文末。

## G 接入常驻进程

以下是联调启动方式。由 G 选择与 DLL 对应的游戏端口。示例中的 `--port 0` 让系统分配临时端口，启动后看 stdout 的实际地址。未指定端口时为 `127.0.0.1:7811`。

```powershell
python -B -m bridge.agent_server init
python -B -m bridge.agent_server serve --port 0 --control session --slots 2
```

- `init` 每个安装只执行一次。默认新建 `%LOCALAPPDATA%\ER-Echo\agent`，可通过 `ER_ECHO_AGENT_DIR` 指向独立的新目录。Windows 下先移除新目录的继承权限并仅授予当前用户 SID 完全控制。已有目录会拒绝初始化。不要放在仓库、游戏模组分发目录或共享目录中。
- G 让 DLL 从该私有目录的 `game.key` 读取 64 个 ASCII 十六进制字符，解码为 32 字节。若安装器负责生成，使用同一份随机安装密钥和等效的用户访问限制。切勿把内容传到命令行、工具参数、日志或包里。握手使用契约的双向 HMAC-SHA256，5 秒超时，握手失败关闭连接。由 DLL 使用新会话 ID 重拨，建议间隔约 2 秒。
- 运行时还需分发 `docs/agent/v1.schema.json`，相对于仓库根保留现有位置。运行时不依赖 `tests/`。Bridge 自行选择另一个回环临时端口供本机客户端使用，将端口和每次启动随机生成的工具通道凭据写入同目录 `endpoint.json`。客户端只读此文件，双方用随机挑战验证身份。工具通道与游戏密钥独立。只在受信任的同一用户下运行，能读取该私有目录的进程属于信任范围。两条连接都限于本机，HMAC 不加密流量。每个目录只运行一个 Bridge。
- 只读启动可省去 `--control` 和 `--slots` 两项。控制入口二选一，`session` 对应 CLI 长会话，`mcp` 对应完成初始化的 MCP。号位必须显式指定，`--slots 2` 只允许二号，`--slots 1 2` 允许两人。实际授权取本机选择和 DLL 各帧授权的交集。`--controller` 默认为 `local_role`，DLL 必须在快照中回传相同控制者。
- 只有指定入口第一个持续会话可写，其他连接保持只读且不会自动接管。控制者退出时立即发 `active=false`，其余时间每 500 ms 续租。恢复陪玩须重新启动授权客户端并等新快照。缩小号位或改变感知时先关闭控制客户端，停止服务，再以新设置启动并清空宿主旧上下文。Bridge 重启后须重启工具进程。
- 命令行 `--perception` 默认 `open`，保留低级选项 `party`。旧的 `shared` 参数按 `open` 处理。DLL 应先过滤事件和候选，Bridge 再按快照声明的模式过滤候选，过滤后按首次可见顺序分配 E 编号。若 DLL 上报比本机允许范围更宽的模式，或中途变更感知，连接会关闭，避免通过游标泄露额外活动。

## 宿主与工具

CLI `session` 以 UTF-8 逐行读写，每行一次调用，一一对应并刷新 stdout。关闭 stdin 即撤销控制，尚未下发的写入作废。只读单次调用从 stdin 接受参数对象，即使有控制会话在线也不借用它的授权。

```powershell
'{}' | python -B -m bridge.agent_cli call get_battlefield
'{}' | python -B -m bridge.agent_cli call get_abilities
python -B -m bridge.agent_mcp
```

MCP 客户端配置使用 `command=python`、`args=["-B","-m","bridge.agent_mcp"]`，工作目录为本仓库。支持 stdio 初始化、`notifications/initialized`、`ping`、`tools/list`、`tools/call`，协议版本为 `2025-06-18` 和 `2025-11-25`。工具返回的 `structuredContent` 和文本 JSON 等价，工具错误置 `isError=true`。工具调用串行处理。取消 RPC 可以停止长轮询，不能代替战术 `cancel`。停止已下发的动作需用新战术请求 ID 和原任务的 `cancel_id`。

| 现象 | 宿主处理 |
|---|---|
| `disconnected` 或 `unavailable` | 前者表示通道断开或无 DLL，后者可见于握手后首帧未到。恢复后先读新快照，不重放旧任务 |
| `wait_events` 超时或 `gap=true` | 正常超时返回空数组和原游标。缺口、超前游标或受限任务事件造成不连续时，返回空数组和最新游标，重新观察 |
| `session_changed`、`world_changed`、`preempted` 或 `stale` | 放弃旧决定。换图、抢占、暂停、恢复或观察过期后先重新判断 |
| `not_granted` 或 `not_found` | 不缩减目标后偷偷重试。未授权连接看不到其他会话的任务 ID 或回执。重召后重新读取实例 |
| `unknown_result` | 首次回执最多等 500 ms。V0 将单次补查等待缩至 150 ms，让急令有机会提前处理。保留原 ID，用 `get_actor(request_id)` 补查，勿生成新 ID 重发动作 |
| `id_conflict` 或 `queue_full` | 每个新意图使用新 ID。每次 DLL 连接最多登记 4096 个请求，容量耗尽后拒绝新写入，已知 ID 仍能查重。同一 Bridge 进程拒绝复用断线前的已提交 ID |

两个容易混淆的例子

- 提交 `move(x)` 后超时，补查收到整单 `queue_full`，后续对同一单的重试和补查返回该拒绝。若补查只得到 `not_found`，保留待确认记录，迟到的完整回执仍可生效。v2 没有单独的补查响应 ID，按同一请求 ID 的回执和拒绝处理。
- 玩家抢占后原样重试 `move(x)` 可以取回已有的 `preempted/player_override`，不会重新执行。换成新 ID 但仍携带旧观察则直接报 `preempted`。只看到 `accepted/queued` 时不能宣称到达。

## v1、Setup 和回退

DLL 主动连接，监听者必须独占。Windows 下常驻服务在 bind 前启用 `SO_EXCLUSIVEADDRUSE`，冲突时退出并提示检查 Setup、Director 和 IPC 工具。新入口拒绝 v1，旧 `bridge/protocol.py` 拒绝 v2。没有自动降级，也不透传调试、权重或存档操作。

1. 从旧路径切换时先结束导表任务和旧监听，按 G 的游戏配置启用 v2，再启动常驻 Bridge 和对应控制宿主。
2. 回退或用 Setup 导表时先退出控制客户端，再用 Ctrl+C 停止常驻 Bridge。由 G 将游戏切回 v1 并使其生效，再单独运行 Setup 导表、`python bridge/director.py`、`python tools/ipc_send.py ping` 或 `python tools/ipc_client.py ping`。同一时间只选一个监听者。
3. M1 的 Setup 导表路径只接受整数 `v=1` 的 hello。已启用 Agent 时先按[回退步骤](start.md)运行 `python -B -m tools.agent_setup disable` 并重启游戏。

## 回归和证据

```powershell
python -B -m unittest discover -s tests -p "test_agent_*.py" -v
python -B -m unittest discover -s tests -p "test_bridge_*.py" -v
python -B -m unittest discover -s tests -p "test_bridge_m2*.py" -v
```

最后一条命令可单独运行 M2 子集。[M2 协议与子进程测试](../../tests/test_bridge_m2.py)在临时端口上先跑最小快照，再用新快照让一号追 E2、二号追 E3。模拟 E2 倒下后，补查二号仍为 tracking。另测权重选敌、三种站位、组内部分失败和撤销。[可见性与身份测试](../../tests/test_bridge_m2_state.py)检查三种感知、失去与重新发现目标、跨世界编号、旧观察和请求去重。实际选敌、寻路和动画由游戏端另行验收。

[双向回放](../../tests/test_bridge_traces.py)分别启动真实 CLI 和 MCP 子进程，逐条比较[共用样例](../../tests/fixtures/agent/v1.json)中的 `call → send → receive → reply`。全程使用回环临时端口，固定场景使用合成时钟。两种入口在 `recall` 场景的调用记录如下。

| 调用 | 模拟 DLL 及工具结果 |
|---|---|
| `get_battlefield` → `wait_events(after=0)` | 首帧 cursor 为 0，下一帧收到序号 1 的 `player_low_hp` |
| `get_battlefield` → `get_actor(target)` → `get_abilities` | 二号 A2 距玩家 6 米，允许归队。一号 A1 同名且不在本次授权中 |
| `move(recall_1)` | 仅一条指向 A2 的 command。revision 1 为 queued，随后模拟 DLL 发 moving 和 arrived |
| `get_actor(request_id)` → `wait_events(after=1)` | revision 3 为 completed/arrived，事件序号 2 为 result_changed。合成终帧二号距玩家 2.8 米，一号数据保持不变 |

[传输测试](../../tests/test_bridge_transport.py)覆盖独立服务启动、认证、独占、合包与拆包、长度边界、慢读、退出、断线重连和 MCP 取消。[状态测试](../../tests/test_bridge_state.py)覆盖 TTL、原始授权、任务容量、补查、回执回退和事件唤醒。[交互模拟](../../tests/test_bridge_recall.py)另测动态请求 ID 和实时计时。合成距离、动作和失租事件由模拟 DLL 产生，实机中的逐人控制、玩家指挥、受击和角色自主回护见 [M1 联调记录](m1.md)。
