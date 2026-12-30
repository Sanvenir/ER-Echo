# Voice 0.1 · B 外部角色

G 的 Python 3.11 入口（标准库，工作区或安装根目录）。`argv` 是拆分后的参数，包含 `acp`。可执行程序和脚本建议用绝对路径，子进程的工作目录是新的空目录。不要传密钥、用户文本、已有会话编号、插件或权限参数。

```python
from harness import create_provider

# DSH 桌面标准安装或 PATH 上的 dsh
provider = create_provider("dsh")
# 自选安装位置
provider = create_provider("dsh", argv=[dsh_cmd, "acp"])
# MiniMax Code 已在 PATH 时可省略 argv，否则传入 node 和 cli.js
provider = create_provider("mcode", argv=["node", mcode_cli_js, "acp"])
# 通用角色程序须自行实现 Voice 0.1 NDJSON
provider = create_provider("stdio", argv=[python_exe, "-B", absolute_role_script])

# 上面四选一。在 G 的同一事件循环中
try:
    await provider.warmup()   # 可选。建议先预热，再由 R 生成带时间戳的 decide
    reply = await provider(request)
finally:
    await provider.aclose()
```

**G 联调可直接用 `create_provider("dsh")`，不传 model。** 桌面版 0.3.0-rc.3 的 ACP 原默认 deepseek-official 需要 API Key，B 在本进程临时配置里选择 deepseek-account 的 deepseek-flash，使用桌面账户。实测已通过完整合成回放。MiniMax Code 0.9.2 使用 `["node", cli_js, "acp"]`，不传 model。不要在外层再加 --config、--patch、--system-prompt 等。Windows 实测使用默认 Proactor 事件循环。

自选模型时 `model` 使用 ACP 服务端公布的原始选项值，DSH 示例 `'["deepseek-account","deepseek-flash"]'`，MiniMax 示例 `"minimax/MiniMax-M3.1-Flash"`。标准流角色直接接收完整 decide，必须返回同身份的完整 reply。没有游戏连接，也不传 Bridge 令牌。取消用 Task.cancel()，故障捕获 OSError、ValueError、TimeoutError。候选、时限和实时控制权最终仍由 R 核对。

## 运行范围和限制

- B 的安装文件只有 `harness/__init__.py`、`harness/_acp.py`、`harness/_launch.py`。依赖 G 的 `voice_contract.py`、既有 `agent` 与 schema。无需另装 Python 包。保留 M4 的 CLI 和 MCP。没有游戏写通道。
- 预热只启动子进程，完成 ACP initialize、session/new 和会话级设置。不开旧会话，不触发模型决策。每个 sid、epoch 使用一个进程。切换二者之一重启子进程。标准流角色收到 UTF-8 LF 终止的 decide，需要返回一行 reply。stdout 只准输出协议，stderr 丢弃。子进程工作目录为空，环境采用白名单，Windows 使用 Job Object 清理，Unix 使用独立进程组。受信任的 stdio 程序以当前用户权限运行，不能当作操作系统沙箱使用。
- ACP 只发送 source、text、view 的 JSON 和固定规则作为单个文本块。不带 sid、请求编号、场景答案或主机诊断。客户端无 fs、terminal 等能力，mcpServers 为空，权限请求统一答 cancelled，其他反向调用返回方法不支持。忽略思考，遇到工具调用作废。最终必须是 end_turn 和一个无额外包装的 JSON 对象。用 respond 包装后再走 accept，超时或无效不补发。
- DSH 限制本次启动的 native 工具白名单为空，停用 PTC、工具插件、目录提示、技能读取、会话遥测，设置只读和临时会话存储。MiniMax 用临时 --config 将 tools、builtinTools、skills 配为空，关闭 PTC、记忆、子任务派发和网络搜索，选 default 询问权限。两端都优先选取所公布的 off，其次 low 推理档。实测 DSH 为 off，MiniMax 为 low。
- **只用于受控文字。** MiniMax 0.9.2 的本地配置解析器会给空 tools 补入 task_query、task_output、task_stop。ACP 无法枚举完整厂商内部工具集，也不能保证宿主本地插件一律不可用。两端均未验证不可信开放麦克风输入。正式客户端管理登录，可能附加自身的运行目录等元信息或保存会话记录。入口不会复制凭据，也不接入私人角色或控制台。不要把来路不明的程序作为 argv。
- 取消决策时，支持 session/close 的 ACP 服务收到 session/cancel 与 session/close。旧 sessionId 和旧 RPC id 都不再接收决策。下次在另一空目录创建新 session，最多连续隔离 32 次，随后换进程。其余情况（包括 stdio 和预热取消）直接分离并异步终止子进程。`aclose()` 可重复调用并等待清理。调用返回取消不证明云端推理已经停止或不再计费。
- `last_stats` 只有计数和时间。ready_ms、first_text_ms、intent_ms、elapsed_ms 都从原始 decide.at_ms 计时，分别为就绪、首个正文块、最终有效对象最后一个正文块到齐、完整结束并通过校验。预热时 ready_ms 从 warmup 调用计算。context_used 是 ACP 报告的上下文占用，不能当作计费量。

## 复跑

在仓库根目录执行。实测厂商步骤会使用已有登录与模型额度，只传合成战况。两个真实模型共用 `tests/test_voice_harness_live.py`。可选的入口参数只在当前 PowerShell 进程内设置。

```powershell
python -X utf8 -B -m unittest discover -s tests -p test_voice_contract.py -v
python -X utf8 -B -m unittest discover -s tests -p 'test_voice_harness*.py' -v

$env:ECHO_LIVE_ACP = 'dsh'
python -X utf8 -B -m unittest discover -s tests -p test_voice_harness_live.py -v

$env:ECHO_LIVE_ACP = 'mcode'
# mcode 在 PATH 时省略下一行。否则 $cliJs 是 MiniMax Code 官方 cli.js 的绝对路径
$env:ECHO_LIVE_ARGV = ConvertTo-Json -Compress -InputObject @('node', $cliJs, 'acp')
python -X utf8 -B -m unittest discover -s tests -p test_voice_harness_live.py -v
Remove-Item Env:ECHO_LIVE_ARGV,Env:ECHO_LIVE_ACP -ErrorAction SilentlyContinue
```

离线测试 `test_voice_harness.py` 和 `test_voice_harness_acp.py` 启动独立假进程。覆盖无效 JSON、重复键、过长行、错误身份、额外输出、权限拒绝、工具调用、排队超时、主动取消、旧 ACP 消息插入新一轮、换代与重复关闭。真实回放不开 Bridge、游戏或端口，不能据此推断游戏已移动、治疗成功或本地召回的耗时。

## 2026-12-30 交接记录

Windows、Python 3.11.9。SHA-256 前缀依次为契约 `48A785DB`、合法消息 `27967D`、场景 `3E8DF0`。运行文件依次为 `__init__.py 2AC0D9AB`、`_acp.py 80F5FB17`、`_launch.py F4AC9109`。基线契约 11/11 通过。最终离线 12/12 通过，10.153 秒，另有 1 个默认跳过的真实模型测试，按上面命令分端实际运行。

下表为同版代码在两个真实客户端、同组合成战况各跑一轮的结果，单位为毫秒。每轮 8 个完成的决定和 1 次主动打断，预算每个决定 12000。时间含完整校验。中间打断后发出的「算了，回来」在这里特意送给模型，验证不会拿到上轮站位。集成时本地短令优先。

| 观测 | DSH 桌面 0.3.0-rc.3 | MiniMax Code 0.9.2 |
|---|---:|---:|
| 模型 | deepseek-account / deepseek-flash | minimax / MiniMax-M3.1-Flash |
| 冷预热 | 1629 | 2226 |
| 热会话首次站位，首正文 / 对象到齐 / 完成 | 449 / 449 / 453 | 3284 / 3284 / 3527 |
| 十人队伍仅授权二号，站位完成 | 462 | 8573 |
| 二号缺蓝追问 | 690 | 2461 |
| C 低血，归队意图 | 412 | 3817 |
| C 平静，沉默 | 390 | 4895 |
| A 低血，无动作 | 513，沉默 | 2925，仅提醒 |
| 已发起 100 ms 后取消，任务返回耗时 | 4 | 4 |
| 改口，新会话就绪 / 归队回复完成 | 42 / 1049 | 25 / 3006 |
| 切换 epoch 后逐人追问，含新进程 | 2370 | 5901 |
| 最终完整回放失败 / 已完成决定 | 0 / 8 | 0 / 8 |
| 本轮 ACP 所见工具调用 / 权限请求 | 0 / 0 | 0 / 0 |
| 测试程序总时长 | 8234 | 37599 |

两端的两次站位均为 follow、forward_m=-2、right_m=2，整数偏移合距约 2.83 米。最后的追问中，DSH 回答「一号生效了；二号蓝量不足没放出。」MiniMax 回答「一号效果已观察到了；二号蓝量不足，没施成。」两端均无旧站位或台词进入改口结果。模拟 ACP 测试还额外把旧轮完整成功回复和文字块插进新请求中，确认被忽略。

DSH 首次站位 context_used 为 936，未收到独立用量账单。MiniMax 首次站位 inputTokens 4540、cachedReadTokens 492、outputTokens 129、totalTokens 5161。未验证云端取消结算、同模型直连、手动 MCP、实机、音频或 ZIP。只在两端普通客户端登录下做 ACP 验收，不推断开放麦可用性。

**过程中的失败和修正。** DSH 默认 API Key 路由返回 -32603，已切到账户路由。早期提示会让模型复制模板偏移或把斜距当作两个轴各自的距离，已明确重算两轴、符号和取整方式。G 的十人合成脚本另测两端各连续两次，均给出右后方正确偏移。扩大连续回放后，曾有一轮 DSH 仅说要回防，未给动作。MiniMax 同批有一次追问超时和一次改口返回无效。已区分承诺和真实动作，说明归队不得增加字段，重新跑完上表。早期把 A 仅提醒误判为失败，已按约定只禁止 A 自主行动，C 平静仍要求沉默。慢响应和模型偏差仍可能发生，这组小样本无法保证稳定达标。尤其 1.9 秒瞬时动作不能依赖模型热回复。
