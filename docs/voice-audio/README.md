# Voice 0.1 · V 侧模拟拾音与播音

[冻结接口](../voice/v0.md) · [实现](../../voice/__init__.py) · [回放测试](../../tests/test_voice_audio.py) · [共享场景](../../tests/fixtures/voice/scenarios.json)

## G 集成

V 仅新增一个运行文件 `voice/__init__.py`。Python 3.11 标准库即可。共享的 `voice_contract.py` 导入 `agent/__init__.py`、`agent/role.py`、`agent/stdio.py`，加载 `docs/agent/v1.schema.json`。这六个文件可单独运行音频模拟。完整控制台还需要 G、R、B 的其余文件。测试和本文不进入运行清单。

- 每个会话创建一个 `FakeAudio(sid, *, clock=perf_counter)`，所有调用都在同一个事件循环上同步完成。时钟单位为秒，消息用 `int(clock() * 1000)`。输入和输出各自递增编号。切换角色或重连用新 sid 和新实例。
- `capture(text, *, turn, epoch, source="text")` 表示一句已经触发并识别完成的输入。将返回的 `start`、`final` 依次交给 R。两条消息同一时刻发出。只有流式入口能区分触发和定稿时间。
- `receive(message)` 接受 `play`、`stop`。收集其返回值，并在循环中调用 `advance()` 收取其余 `played`。插话立刻停播，回报由下一次轮询或有效的 `receive` 取出。按原 sid、epoch、输出 turn 和 part 对应回报。仅供本地记录，不能据此撤销游戏任务或宣告行动成功。
- 现场失效可调用 `set_epoch(new_epoch)` 立即清理未定稿输入和待播分句，收取旧代次回报。收到更高代次的有效输入或播放请求也会切换。暂停时 `close()` 收取剩余回报并永久关闭实例。会话关闭和代次切换由 R 同步作废旧输入。
- 形状错误的 `capture` 或 `receive` 抛出 `ValueError`。重复输入、过时代次、外来会话、未来时间的输出均不接纳。上层负责拦截过期的模型决定，尤其是从未交给 V 且与插话处于同一毫秒的输出。已知编号可预先发 `stop`。

## 复现第 12 场的分句打断

在仓库根目录用 Python 运行。第一句 210 毫秒播完。第二句开始 50 毫秒后插话，再次投递第二句无效。

```python
from voice import FakeAudio
from voice_contract import event

t = 0.0
a = FakeAudio("demo", clock=lambda: t)
first = event("play", "demo", 1, 0, at_ms=0, part=1, text="我听到了。")
assert a.receive(first) == []
t = 0.210
assert a.advance() == [event("played", "demo", 1, 0, at_ms=210, part=1, status="done")]
second = event("play", "demo", 1, 0, at_ms=210, part=2, text="我先过去看看。")
assert a.receive(second) == []
t = 0.260
assert [e["kind"] for e in a.capture("算了，回来", turn=1, epoch=0)] == ["start", "final"]
assert a.advance() == [event("played", "demo", 1, 0, at_ms=260, part=2, status="interrupted")]
assert a.receive(second) == []
t = 1.0
assert a.advance() == a.close() == []
```

模拟每句固定 210 毫秒，取自共享消息示例。每轮按 1 到 16 的连续 part 串行播放，跳号不缓存。已到期的句子按到期时刻回报 `done`，包括恰在结束时停播的情况。完成一句后仍可接下一句。插话、对应的 `stop`、新输出、代次切换或关闭会让剩余已接纳分句各回报一次 `interrupted`，之后拒绝本轮迟到分句。

## 流式识别与故障注入

调用 `begin(turn=1, epoch=0, source="open", speech=True)`，返回空列表表示没触发。若得到 `[start]`，立刻将其交给 R 绑定现场，同时保留 `token = voice_contract.identity(start)`。同一时间只接纳一句。

| 模拟入口 | 触发条件 |
|---|---|
| `ptt` | 检测到人声且 `pressed=True`，松键后由识别端定稿或中止 |
| `wake` | 检测到人声且 `woken=True`，或同一代次上次唤醒定稿后不足 3 秒 |
| `open` | 检测到人声。用 `speech=False` 模拟安静 |

三种入口都在触发前丢弃 `echo=True` 的模拟扬声器回录。玩家重复说出相同文字仍可触发。模拟器不判断指令含义。唤醒词检测、人声检测和回声标记均由回放者提供。

V1 本地识别后端可以持有 `RecognitionSink` 和该句 token，将结果投递回事件循环，依次调用 `partial(token, text)`、`final(token, text)` 或 `abort(token)`，把返回列表交给 R。迟到、跨会话、串话轮和重复定稿返回空列表。非法转写中止本句，不截断文本。无需向后端暴露游戏状态。

- `set_muted(True)` 或 `set_microphone(False)` 清除唤醒窗口并中止未定稿输入。将返回的 `abort` 交给 R。文字入口保持可用。解除静音或恢复设备后需重新触发。
- `set_speaker(False)` 模拟合成或扬声器掉线，未完成分句和离线时新接纳的输出回报 `failed`。恢复用 `set_speaker(True)`，仅播放新的输出。G 可继续展示原文。

## 2026-12-30 执行记录

工作区基于 `c5f78ef` 及未提交的 M4、V0a。开工与回归时 SHA-256 前缀为 `voice_contract.py 48A785DB`、`messages.json 27967D`、`scenarios.json 3E8DF0`。在仓库根目录执行以下命令。

```powershell
python -B -m unittest discover -s tests -p test_voice_contract.py -v
python -B -S -m unittest discover -s tests -p "test_voice_audio*.py" -v
```

| Windows / Python 3.11.9 | 结果 |
|---|---|
| V0a 共享契约 | 11 项通过，0.032 秒 |
| V 模拟回放 | 17 项通过，0.014 秒，覆盖场景 03、05、08、10、12 的音频部分 |
| 含中文和空格的临时目录 | 仅复制上述六个运行文件，独立进程 `python -I -B -S` 指向该目录，验证输入、播完和关闭。另加入测试文件和 `messages.json` 后重跑 17 项通过，0.014 秒 |
| 连续插话 | 三种模式各 30 次，每次排两句，第 125 毫秒插话，延迟 500 毫秒才轮询。共 180 条 `interrupted`，全部记录在触发时刻，重复回报 0 条 |

以上仅为合成时序验证。检测与停播共用模拟时刻，不能推断真实延迟。没有采集、保存、上传或播放音频，没有加载模型。实际识别率、资源占用、回声消除和设备延迟留待实测。游戏命令、真实 Harness、Setup 和 ZIP 由 G 统一验收。
