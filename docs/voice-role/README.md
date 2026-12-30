# Voice 0.1 · R 侧交接

2026-12-30，Windows，Python 3.11 标准库。基线为共同工作区内的 M4 与 [V0a](../voice/v0.md)。开工和回归后核对了三份文件的 SHA-256 前缀，`voice_contract.py` 为 `48A785DB`，`messages.json` 为 `27967D`，`scenarios.json` 为 `3E8DF0`。

## G 集成清单

| 文件 | 用途 | 本轮 SHA-256 前缀 |
|---|---|---|
| [agent/voice_host.py](../../agent/voice_host.py) | **新增运行文件**，提供 VoiceHost | `171726294A7C` |
| [agent/host.py](../../agent/host.py) | **同步现有运行文件**，从 M4 的循环中拆出等待、推进、取消和终态处理，保留单连接、提交和回执校验 | `58D452A79CDB` |
| [tests/test_voice_role.py](../../tests/test_voice_role.py) | 仅源码树回归，使用公开合成快照与假提供方 | `FF8A8C72B71B` |

沿用 `agent/__init__.py`、`agent/role.py`、`agent/stdio.py`、`docs/agent/v1.schema.json` 和 G 的 `voice_contract.py`。运行时不依赖测试目录。原 M4 入口无需导入 Voice。R 不导入 B 或 V 的新模块。

G 创建唯一的 Session 和 Role，将会话作为 `call`。构造 `VoiceHost(role, call, provider, emit, *, sid, clock=perf_counter, timing=False)`，先 `await host.start()`，再由同一事件循环串行 `await host.step()`。输入用 `host.feed(message)`，返回值表示接纳与否。退出时 `await host.close()` 可重复执行。提供方生命周期由 G 管理。暂停、失联后重新建会话。

本机 `voice_decision` 的 `source` 为 `local` 或 `provider`。本地的 `turn` 是输入轮次，模型的 `turn` 是独立递增的决定轮次。`input_turn` 关联玩家输入，自主事件为 null。`elapsed_ms` 从定稿或自主决定发起时算起。`action` 可为 `silent`、`say` 或 M4 意图，实际游戏调用看 `submit`，逐人执行情况看 `receipt`。不要把本机日志发给角色。

## 复现与证据

在仓库根目录执行。下列命令不运行游戏、不监听端口、不安装组件。

```powershell
python -B -m unittest discover -s tests -p test_voice_contract.py -v
python -B -m unittest discover -s tests -p "test_voice_role*.py" -v
python -B -c "import unittest,sys; sys.path.insert(0,'tests'); suites=unittest.defaultTestLoader.loadTestsFromNames(['test_role_'+name for name in ('history','host','magic','reliability','stdio','tactics')]+['test_agent_example']); result=unittest.TextTestRunner().run(suites); sys.exit(not result.wasSuccessful())"
```

本轮依次通过 11 项契约检查（0.028 秒）、30 项 Voice R 检查（1.839 秒）和 114 项 M4 与示例回归（16.756 秒）。可在第二条命令末尾追加 `-k stdio_fake_provider` 单跑独立子进程。耗时为 unittest 本次报告值，不代表游戏或模型响应时间。

| 场景 | 输入与观测 |
|---|---|
| 01、02、05、10 | 同名两人只绑定二号，`start` 与 `partial` 不提交。定稿只接受一次。模拟旧决定在第 180 毫秒被“算了，回来”打断，模型即使忽略取消也不会发出旧站位或台词。只发二号的 `move`。 |
| 03、04 | “打这个”只开放原锁定的 force。切到另一目标、离场、切走又切回、过期均不换敌人。“始终跟我转火”单独开放偏向玩家锁定的 weights。否定、条件、转述、反问、自言自语等对照输入的动作列表为空。 |
| 06 | C 初始可沉默，低血事件可打断普通自主推理。A、无目标的 B 不自主发令，B/protect 受 M4 保护范围约束。低血持续五秒后允许用新快照重评召回，恢复到 41% 或撤销能力则不写。 |
| 07 | 一号 `effect_observed`，二号 `no_fp`。追问只读，按号位提供证据。模型尝试再次施法被拒。 |
| 08、09 | 控制代次、角色、出战实例、授权、世界、感知变化，手势、缺页和断线使旧输入失效。旧请求只在同一游戏会话、世界与控制端内用原 ID 补查，结果不进入新角色的观察。隐藏敌人不同的两份公开回放产生相同决定请求。 |
| 11 | 十组补查均到期时先发“十号回来”。另一次用假时钟模拟补查已在途 500 毫秒，急令在同一连接空闲后发出，未并发调用，也未重发原请求。 |
| 分组与慢模型 | “帮我跟在左后边两米”“我来引怪，麻烦你在我身后偏右三米跟着我”由模型选偏移。十人同名、只绑定十、一、二号时，明确点名二号左后、十号右后只提交对应两个实例。换向、越权和漏组被拒。首组已发时插话会阻止余组。 |

独立子进程用 [G 的假角色](../../tests/fixtures/voice/role.py)，在临时中文目录通过 stdin/stdout 交换 0.1 消息。一次持续会话中，模型先选 `position/follow`，前向 −2 米、右向 2 米。随后“算了，回来”直接发 `move`。合成工具返回二号 `arrived`，旧站位按原 ID 查到 `superseded`。再问“刚才你做了什么”，角色回答“我到过你身边。”共两次决定请求、两次游戏写调用，追问没有写入。

首轮测试发现玩家站位提交后低血事件还会唤醒一次无可用动作的模型，现已抑制。补测时增加了“请二号”这一语序，组间插话测试也改为等待下一次 step 消费新输入。以上用例均已重跑通过。

## 边界

- 模型预算 12000 毫秒。瞬时动作仍限原始观察的 1.9 秒和 M4 的游戏采样与 TTL 检查。跨时限重评仅从当前候选重新构造明确跟随的相对偏移，或在最初和当前均低血时重新选择召回。旧施法、表情、锁定与规则不会延寿。跟随受游戏 TTL 限制，不自动续单。
- 本地急令支持“回来”“算了，回来”“二号回来”“停”等。撤销只针对可核实的本会话任务。已在途的单连接查询无法瞬间让路。存在未决任务时暂停自主改派，明确改口仍可替换已确认的站位。模型不能跨过玩家新话轮或接管事件。分组提交沿用 M4，已发组不会回滚。
- 中文指令识别范围有限。方向只约束相对方位，精确距离由模型决定。无法可靠解析的文字按对话处理，不开放游戏动作。按号位和实例绑定，未提供按人名猜测的路径。追问使用经筛选的近期历史，Bridge 暂无动作记录时才使用本代已校验回执。角色自由措辞仍需按真实回执核对。
- 本轮使用模拟游戏和假提供方。未测真实 Harness、音频设备、V 的回声和播放回报、控制台重连、真实 Bridge、安装目录与游戏。按本次分工，涉及监听端口的 `test_role_installed.py`、跨组件整合、本地 Setup ZIP、自检及原版和法魂实测由 G 统一执行。
