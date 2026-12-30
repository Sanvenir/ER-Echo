# V1 Windows 拾音与分段

[使用方法](../voice/start.md) · [拾音实现](../../voice/capture.py) · [设备及分段测试](../../tests/test_voice_capture.py) · [语音入口](../../voice/live.py)

## 玩家端

默认不启用麦克风。指定拾音模式并成功加载本地识别器后，控制台提示是否已经开始采音。WinMM 将声音交给内存中的分段器，格式为 16 kHz、16 位有符号小端、单声道。每帧 20 毫秒，共 640 字节。拾音模块本身不联网、不写录音文件、不调整系统音量。

- **按住说话**使用 `ptt`。默认按住 F3 说话，松开后送识别。麦克风开启期间 Windows 仍在提供帧，未按键的帧直接丢弃。按键期间允许停顿。
- **呼名唤醒**使用 `wake`。**开放拾音**使用 `open`。两者都在本地检测人声，先分段再识别。唤醒词、短时追问、点名和置信度在语音入口判断。能量检测无法区分本人、旁人、游戏对白和扬声器回录。
- **静音**可按默认的 F2 或输入 `/mute`。这会使未结束的识别失效，并请求工作线程释放设备。`/unmute` 恢复正常设备。`/pause` 结束整个控制会话。快捷键在后台也会生效，不会阻止游戏收到同一按键。
- **选设备**可用 `/device 1` 选择枚举编号 1，或用 `/device default` 选择系统默认输入。切换时保持静音设置。断开后进入 `offline`，检查设备后用 `/resume` 手动重试。编号对应的设备名称如已变化，请重新枚举并显式选择。WinMM 名称可能重名或截断，编号可能变化。需要固定来源时，优先明确指定编号。
- **恢复时**按键模式要先松键再重新按下。唤醒和开放拾音需要一段安静后再发话。被打断的话轮不会补发。

可将配置中的 `key` 或 `mute_key` 设置为单个英文字母、数字、`F1` 至 `F24`、`space`、`tab`、`ctrl`、`alt`、`shift`、`mouse1` 至 `mouse5` 或 XInput 按钮。请避开已有游戏快捷键，且两个键不能相同。手柄示例如下。

| 值 | 含义 |
|---|---|
| `xinput:lb`、`xinput:0:lb` | 第一只手柄左肩键 |
| `xinput:1:rs` | 第二只手柄右摇杆按下 |
| `xinput:3:back` | 第四只手柄返回键 |

手柄编号为 0 到 3。按钮支持 `up`、`down`、`left`、`right`、`start`、`back`、`ls`、`rs`、`lb`、`rb`、`a`、`b`、`x`、`y`。XInput 按住说话期间手柄断开会中止拾音。可在重新连接后手动恢复。

## 集成约定

运行清单增加 `voice/capture.py`，只依赖 Python 3.11 标准库。枚举 `devices()` 返回编号和名称，不打开设备。`Capture(mode, callback, *, device=None, key="F3", threshold=400, silence_ms=260, max_ms=8000)` 在 `start()` 之后才尝试打开。工作线程负责设备、按键状态和分段。主循环使用 `set_muted(bool)`、`switch(device)`、`resume()`、`close()` 发出控制请求。可在关闭时用 `await asyncio.to_thread(mic.wait_closed, 2.0)` 等待实际释放。

回调形状为 `callback(generation, kind, data, at_ms)`。用 `loop.call_soon_threadsafe` 立即转交主循环，避免在回调里运行模型或等网络。时间为同机 `perf_counter` 毫秒。每次改变静音、切换、掉线、恢复或关闭都会换代。主循环处理回调、识别完成时均需验证代次，过期结果直接丢弃，换代时还要清除唤醒窗口和未完成话轮。

| 事件 | 语义 |
|---|---|
| `opening`、`recording` | 正在打开、采音已开始 |
| `muted`、`offline`、`closed` | 静音、需手动恢复、已结束 |
| `start` | 确认人声，绑定当前话轮和可见战况 |
| `end` | 仅此事件携带整段 PCM，交给本地识别器 |
| `abort` | 段过短或超长，整体丢弃 |

用 `Segmenter(mode).feed(frame, pressed=held)` 同步复现分段，返回若干 `(kind, data)`。默认按每帧均方根幅度 400 判定活跃，连续 3 帧才开始，最多保留起点之前 5 帧。少于 4 帧活跃音频的段中止。唤醒和开放模式默认连续安静 260 毫秒断句。按键模式等到松开。最长 8 秒，超长整段作废，待松键或安静后再接受新输入。`reset()` 可以主动中止。分段门限是音频幅度，识别置信度由后续引擎另行给出。

## V 侧复验

```powershell
python -B -S -X utf8 -m unittest discover -s tests -p test_voice_capture.py
python -B -S -X utf8 -m unittest discover -s tests -p test_voice_audio.py
python -B -S -X utf8 -m unittest discover -s tests -p test_voice_contract.py
```

Windows / Python 3.11.9，拾音 18 项、模拟音频 17 项、共用契约 11 项全部通过。驱动测试使用假 WinMM，覆盖缓冲区循环、超时、积压、设备启动失败、释放、断开和手动恢复。另通过真实 WinMM 枚举到 4 个输入设备。枚举只读能力信息。

用 [20 条中文合成样例](../../tests/fixtures/voice/samples.json) 的 16 kHz WAV 回放，按入口同样的 20 毫秒帧切分。按键模式每条一段。唤醒和开放模式各有 19 条一段，游戏对白「褪色者啊，前面就是王城」在逗号处切成两段。三种模式的单帧计算时间 P95 分别为 0.021、0.021、0.025 毫秒。数据只覆盖分段器，未计入硬件、断句等待、识别和游戏通信。V 侧未开启真实麦克风，未做物理拔插、实体按键与手柄实测。
