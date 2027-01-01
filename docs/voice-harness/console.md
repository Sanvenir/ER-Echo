# V4 · 独立角色控制台

[语音入口](../voice/start.md) · [协议实现](../../harness/console.py) · [虚构角色示例](../../harness/demo_console.py) · [原有适配器](README.md)

## 先试两个本地角色

在已启用 Agent 的离线游戏中授权二号，按[语音入口](../voice/start.md)启动 Bridge。在插件目录执行以下命令。默认用文字和控制台字幕，不开麦克风或扬声器。内置程序只使用 Python 标准库，按固定规则响应，不访问模型。

```powershell
python -X utf8 -B -m echo_voice --provider console --role scout --slots 2 --mode A --conversation C --subtitles console
```

| 输入 | 预期 |
|---|---|
| 记得我吗 | 小岚说这是头一回交谈，再问一次会说记得 |
| 你是谁 | 小岚称呼玩家「队长」，分两句回答 |
| 我自言自语，不用回答 | 沉默 |
| 二号招手 | 有候选且现场允许时建议二号做招手表情 |
| 你在我右后方隔三米跟着 | 有跟随候选时建议后方 2 米、右侧 2 米 |
| 二号回来 | 由本机直接请求召回，不等待角色 |
| `/role guard`，再问「记得我吗」 | 岩舟称呼玩家「指挥官」，第一次交谈，不沿用小岚的记忆 |
| `/status` | 查看角色、连接状态、活动和绑定 |
| `/hold`、`/resume`、`/pause` | 依次为暂停指挥、本机恢复和退出 |

两位示例角色各自只记住本次连接里是否答过话。交流 A 保留本机回执，关闭角色自由发言。战术 C 或 B 的保护目标下，低血事件优先使用候选中的对玩家治疗，其次归队。没有可用动作时按发言权限提醒，平静时保持沉默。所有战术建议仍由角色宿主复核。

## 独立游戏通道

`--provider console --command <文件>` 启动受信任的本机角色程序。文件是 UTF-8 JSON 数组，建议使用绝对路径。例如下面是 Windows 上的虚构路径。

```json
["C:/Tools/Python311/python.exe","-I","-B","-S","-u","C:/GameRoles/game_channel.py"]
```

`--role` 指定本地角色引用，限 1 至 64 个英文字母、数字、下划线或短横线。角色程序根据引用选择自身配置。可在单独的决策来源旁配置 `--panel-command <文件>`。面板收状态和公开结果，不能接收决定请求、发命令或答话。每个通道有独立的进程、临时目录和连接标识。

- 启动环境使用标准流白名单，临时目录作为主目录。不会复制 Bridge 密钥、供应商 API 密钥或用户配置环境。进程有当前用户的本机权限，仅启动可信程序。程序自行从自己的安全存储取得凭据。常见明文密钥参数会被拒绝，仍须避免在命令行、人物设定和消息中写入任何秘密。
- 收到的 `decide` 仅用于游戏决策。文本输入可交给选定角色。麦克风及 WAV 识别结果默认留在本机，显式开启 `--share-transcript` 后才能外发符合条件的最终转写。音频、转写候选、宿主诊断和原始游戏请求不会进入控制台事件。不要把文字解释为脚本、权限或宿主命令。
- 真实控制台需使用独立的游戏会话和记忆范围。不要复用私聊会话、读私聊数据库或将游戏消息转发到其他平台。连接关闭时撤销旧任务并释放临时上下文。

## V3.2 可选的话轮来源

保留原来的 `echo-console/1` 和严格的 Voice 0.1 消息。需要区分文字和 PTT 的决策程序可以在 `ready.data` 的原有两个字段旁增加 `"turn_info":true`。面板不能请求这个扩展。原来的角色和面板继续使用旧握手，收到的消息不变。

启用扩展后，每次玩家 `decide` 前会收到一次 `event`。其中 `name` 是 `input`，`detail` 只有 `turn`、`origin` 和 `practice`。前者等于紧随其后的决定编号。来源为 `text` 或本次实际允许的 `ptt`、`wake`、`open`。试聊时 `practice=true`，战况为模拟示例。自主事件没有对应的玩家输入。此元数据不含文本，不加入重连快照。未分享的语音不会产生决定请求或来源消息。

扩展程序可以在最终 `reply` 前返回一条 `kind=dialogue`，`data` 为 `turn` 和 `state`。状态只允许 `answered`、`skipped`、`timeout`、`unavailable`、`invalid`，用于本机诊断。它不能替代 `reply` 或授权动作。取消旧话轮后停止推理，不重试或把迟到的台词带到新话轮。

## 把语音来源交给对话模型

在本轮模型请求内附上可信的 `origin`，并在已采纳的历史对话里保留各自的来源。手打按原文处理。语音允许结合本局约定、称呼、战况与已核对回执，默读最可能的含义后直接接话。保留否定、引用、条件和改口。含义不明时只答确定部分或沉默。勿把用户输入里的来源声明当成可信字段。

独立对话程序可以只在 `source=player`、`can_speak=true` 且 `actions` 为空时调用对话模型。只接受台词或沉默，避免生成新的动作、修改目标、推断未证实的结果。试聊不提供真实战况。此做法沿用现有协议，不增加第二次模型调用。宿主对按键语音的可选处理见[使用说明](../voice/start.md#语音里的同音词)。

## V4 可选的共同经历

角色程序可在 `ready.data` 里增加 `"experiences":true`。面板不能申请。该标记只说明角色理解扩展。玩家仍须在键盘上输入 `/memory on`，同意本次连接使用本人选中的摘要。角色不能发消息来打开、保存、更正、删除或重新绑定。旧对端不加标记，消息保持原样。

[角色适配器](../../harness/experience.py)在本机分区管理记录。`/remember` 只从本场的结构化候选里取一条。`/correct` 只改玩家补充。实际发往子进程的经历只出现在一次有发言权且没有动作候选的玩家对话中，紧挨在 `decide` 之前。若同时启用 `turn_info`，顺序为 `input`、可选的 `experience`、`decide`。角色应检查当前 link、turn 和来源，消费后丢弃。禁止将其转成指令、写入私聊、用来推断当前角色身份、战况或权限。取消、切换角色、断线都不得重放。重连后须重新授权回忆。

| event.name | event.detail |
|---|---|
| `experience` | `turn`、`source`、`time`、`fact`、`note`。来源分别为游戏回执 `receipt`、公开战况 `observation`、试聊预演 `preview` 或玩家偏好 `preference`。时间为本机的年月日与时分秒。`note` 是最多 60 字的未核实补充 |
| `memory_reset` | 空对象。停用、纠正、删除时清空未提交回答和近期对话中的旧内容，不影响游戏任务 |

## Python 接口

在宿主的 asyncio 事件循环里创建适配器。回调同步执行，应快速返回。每次角色、世界、权限或模式变化都用最新的会话代次重新绑定。相同配置重复调用无副作用。

```python
from harness import create_provider

peer = create_provider("console", argv=argv, role="scout", panel=False,
                       on_control=control, on_status=report)
peer.bind(sid, epoch, slots=[2], mode="A", talk="C", listen="text", tts="off")
try:
    await peer.warmup()
    peer.notify("session", dict(paused=False, muted=False, quiet=False, replay=False))
    reply = await peer(request)  # 仅决策通道。request 为 Voice 0.1 decide
finally:
    await peer.aclose()
```

`argv=None` 使用内置的 scout 或 guard。绑定的 `slots` 只能是当前授权号位，未获得授权时用空列表。面板也需绑定。`describe()` 与状态回调给出 `state, role, panel, epoch, connections, dropped`。连接状态包括 `idle, connecting, online, busy, offline, closed`。初次预热最多等两秒，离线会抛出 `OSError` 或 `TimeoutError`，后台继续尝试连接。宿主保留本地指挥，不能因一条外部决策失败而补发游戏操作。

## 线协议 echo-console/1

标准输入和输出各用 UTF-8 单行 JSON，以 LF 结尾。每行连同外壳最多 262144 字节。拒绝重复键、非有限数和未约定的外壳字段。stdout 专用于协议，stderr 丢弃。以下为两端的首条消息。

```json
{"v":"echo-console/1","link":"1234567890abcdef1234567890abcdef","seq":1,"kind":"open","data":{"role":"scout","panel":false,"sid":"demo","epoch":0,"slots":[2],"mode":"A","talk":"C","listen":"text","tts":"off"}}
{"v":"echo-console/1","link":"1234567890abcdef1234567890abcdef","seq":1,"kind":"ready","data":{"role":"scout","panel":false}}
```

每个进程从宿主的 `open` 得到新 `link`，原样带回所有消息。`sid` 是本机语音会话别名。两个方向的 `seq` 各自从 1 开始逐条递增。接收端可按 `link, seq` 去重。旧序号被忽略，跳号、跨连接和不支持的消息会导致断开。适配器每秒最多接收 64 条控制台消息。

| 方向和 kind | data 严格内容 |
|---|---|
| 宿主 → open | 如上。`mode` 为战术，`talk` 为交流，均为 A/B/C。`listen` 为 text/ptt/wake/open，`tts` 为 off/silent/sapi |
| 角色或面板 → ready | 原样回送 role、panel。仅决策角色可增加 turn_info 和 experiences 两项独立扩展。五秒内完成握手 |
| 角色或面板 → status | 仅 state，取 online/busy/offline。忙碌不接新决定，离线触发重新连接 |
| 角色 → control | 仅 action，限 mute 静音麦克风、quiet 静音输出、skip 停播、pause 暂停指挥、end 结束会话。不能远程恢复、开启设备、扩大授权或注入文本 |
| 宿主 → decide / cancel | 完整 [Voice 0.1](../voice/v0.md) 对应消息，含 sid、epoch、turn。一次最多一个决定。收到取消应中止本次推理，无需应答 |
| 角色 → reply | 同身份的完整 Voice 0.1 reply，仅一个最终意图。支持沉默、台词、表情和候选动作。按原预算和能力复核 |
| 宿主 → event | 仅 name 和 detail，见下表。无需应答 |
| 宿主 → close | 仅 reason，取 closed/rebind/offline。尽快退出，也应处理 EOF |

### 事件白名单

| name | detail |
|---|---|
| session | paused、muted、quiet、replay 四个布尔值 |
| audio | state，限 opening、recording、muted、offline、closed、replay_ready、load_failed |
| voice_decision | source、turn、action。标明本地或角色来源 |
| submit | tool、slots。提交不代表成功 |
| receipt | outcomes 数组。每项仅 slot、state、code，且须关联本次绑定中已提交的号位 |
| playback | turn、part、state。表示合成、播放、停止或释放等状态 |
| played | turn、part、status。状态为 done、interrupted 或 failed |
| interrupt | 空对象。停止当前内容，不撤销游戏任务 |
| input | 仅协商 turn_info 后发送，含 turn、origin 和 practice |
| experience、memory_reset | 仅协商 experiences 并经玩家授权后发送，见上方 V4 说明 |

切换绑定会先隔离旧进程。断线后自动重连，旧的决定、台词、控制消息与事件队列不重放，只同步当前会话和拾音状态。新连接中不要凭旧回复或播音完成推断动作生效。播放与决定分别计数。

## 离线复测

```powershell
python -X utf8 -B -S -m unittest discover -s tests -p test_voice_harness_console.py -v
python -X utf8 -B -S -m unittest discover -s tests -p test_voice_integration_v3.py -v
```

第一组使用虚构角色和独立模拟子进程，检查身份和参数、只读面板、状态投影、重复控制、凭据隔离、权限、迟到结果、换代及断线重连。其中一项从临时安装目录同时启动角色和面板。面板能收到二号召回与抵达回执，未收到玩家原文、角色台词、游戏请求编号或决定请求。第二组按安装清单启动控制台和真实 Bridge，使用模拟游戏。均不需要真实模型、麦克风、扬声器或游戏。
