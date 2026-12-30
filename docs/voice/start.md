# Voice V0 · 持续文字指挥

V0 用文字代替语音输入，角色回答显示在终端。模拟播放仅用于验证打断，不采音、不发声。默认关闭。普通游玩无需安装模型或启用此功能。

## 第一次试用

1. 按 [Agent 快速接入第 1 节](../agent/start.md) 配置离线单人游戏，保持 `serve --control session --slots 2 --perception shared` 的 Bridge 窗口开启。
2. 启动游戏，进档，确认二号存活且已出战。若在用旧角色入口，先结束它。每次只运行一个控制会话。
3. 在含 `er_echo.dll` 的插件目录开启第二个 PowerShell 窗口，使用 Python 3.11 运行下方命令。

```powershell
python -B -m echo_voice --mode A --slots 2 --provider local
```

等待「文字指挥已就绪」，输入「二号回来」并回车。用 `/status` 查当前队伍，`/pause`、`/quit` 或 Ctrl+C 关闭控制会话。重新执行命令才恢复。关闭角色不会关闭 Bridge。完整停用见 [Agent 快速接入](../agent/start.md)。

本地模式只处理「回来」「归队」「停」「停下」及相应的号位指令，不会启动外部角色。「停」撤销自己的任务，`/pause` 释放整个会话。需要自然语言时先退出本地模式。下列入口分别启动一个会话，按本机已有的模型账号选择其一。模型可能产生用量。启用外部角色后，玩家输入、角色设定和筛选过的战况会交给所选提供方，其会话记录和网络处理取决于该端设置。不要在输入中粘贴密钥或隐私内容。

DeepSeek Harness 需要能启动 ACP 并已登录。默认查找系统路径上的 dsh 和标准安装位置的桌面版，使用账户 Flash 模型。MiniMax Code 需要已登录的 mcode 命令行，支持 ACP。可在下面的命令后追加 `--command .\provider.json` 指定启动参数。示例文件内容为 `["node","D:\\Tools\\mcode\\cli.js","acp"]`，请用实际路径。不要附带密钥、旧会话编号或额外工具。宿主已有的聊天窗口不会被接管。

```powershell
python -B -m echo_voice --mode A --slots 2 --provider dsh
python -B -m echo_voice --mode B --goal protect --slots 2 --provider mcode
python -B -m echo_voice --mode C --slots 2 --provider dsh --persona "你是随队斥候。无事安静，低血时优先回来支援。"
```

- A 只听令。B 可按保护目标行动。C 可在玩家沉默时根据事件自主判断。切换时先暂停再重启。用 `--slots 2,3` 或 `--slots all` 只能在 Bridge 已授权的范围内选择。
- 可以试「我要引怪，你在我右后方隔三米跟着」，再输入「算了，回来」。以玩家身体朝向为准。看每人的回执，`following` 表示跟随中，`completed / arrived` 表示到达。玩家手势会抢占任务。过期、受阻或角色换人后不补发旧命令。
- 试问「刚才你做了什么」。模型用本次会话的公开记录回答。自由文本未必准确，复核时以逐人回执为准。
- 需要接自己的常驻程序时用 `--provider stdio --command .\provider.json`。文件为 UTF-8 JSON 参数数组，例如 `["python","-B","C:\\LocalAgent\\companion.py"]`。每次从 stdin 收一行 Voice 0.1 decide，向 stdout 回一行 reply 并 flush。使用同机单调毫秒时钟，接口函数见 [voice_contract.py](../../voice_contract.py)。只运行可信的本机程序。此入口与 M4 的按次 `--model` 不通用。
- 只开放已识别的明确战术，例如相对跟随、对锁定目标集火、请求治疗和招手。执行能力取决于实时观察、授权和装备。闲聊、否定和未识别的句式不提供指挥候选。语义不确定时试用更短的说法。模型超时或没有有效结果时仍可以输入本地短令。
- 添加 `--timing` 检查推理和回执耗时，或用 `--json` 在标准错误中读取结构化本机诊断。标准输出仅有角色台词。管道程序应持续读取两个输出流，输入使用 UTF-8、换行定稿，关闭输入会结束控制。慢读可能丢弃诊断或台词。回执和诊断包含本次任务信息，不要直接上传。
