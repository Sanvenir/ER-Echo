# V1 和 V1.5 本机中文识别

[识别接口](../../voice/asr.py) · [采集与分段](capture.md) · [回归测试](../../tests/test_voice_asr.py) · [合成样本](../../tests/fixtures/voice/samples.json)

## 选择后端

优先试 Windows 自带的简体中文识别器。V1 默认用 `sapi`，只依赖 Windows PowerShell 5.1、.NET Framework 的 System.Speech 和已安装的桌面中文识别器。启动角色前可在 PowerShell 里检查是否列出 `zh-CN`。

```powershell
powershell.exe -NoProfile -Command 'Add-Type -AssemblyName System.Speech; [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | Select-Object Id,Culture,Description'
```

`sapi` 使用自由听写和战术词表，支持角色唤醒名、中文号位、全体及两个号位组成的分组。它会为整句打分。保留原文供后续筛选，不自动把「乃我」「来我」改成「奶我」。识别器只读一段 [PCM 内存流](https://learn.microsoft.com/en-us/dotnet/api/system.speech.recognition.speechrecognitionengine.setinputtoaudiostream?view=netframework-4.8.1)，没有设备句柄。Windows 可能只返回前半句话。为避免漏掉后面的改口，宿主会检查识别片段前后是否仍有声音。检测采用 40 ms 边界余量和 20 ms 的能量窗，存在嘈杂环境误拒或极轻声漏检的可能。

另外提供两个 CPU 识别后端。安装包不含模型或第三方 Python 依赖。需要自行选用时，以下命令在仓库根目录的独立 PowerShell 窗口执行。会下载公开的 Windows Python 3.11 x64 运行库和选定模型到 `build/voice-asr`，不修改系统 Python。使用其它目录时请相应修改路径。仅在安装时联网，正式识别不自动下载或上传数据。

- [SenseVoice 简体中文模式](https://k2-fsa.github.io/sherpa/onnx/sense-voice/pretrained.html) 使用 `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17`，模型文件约 239 MB。
- [Paraformer 中文小模型](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/offline-paraformer/paraformer-models.html) 使用 `sherpa-onnx-paraformer-zh-small-2024-03-09`，模型文件约 82 MB。

```powershell
$engine = 'paraformer'  # 也可改为 sensevoice
$names = @{
    paraformer = 'sherpa-onnx-paraformer-zh-small-2024-03-09'
    sensevoice = 'sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17'
}
$checksums = @{
    paraformer = 'DA92B3DB5218C5BE53AAD53E57D1B6E63E7FC98A0E054FBDD6DBE18E9C6B1450'
    sensevoice = '7D1EFA2138A65B0B488DF37F8B89E3D91A60676E416F515B952358D83DFD347E'
}
$name = $names[$engine]
$dir = [IO.Directory]::CreateDirectory('build/voice-asr').FullName
$archive = Join-Path $dir "$name.tar.bz2"
python -m pip install --only-binary=:all: --target "$dir/deps" sherpa-onnx==1.13.8 numpy==2.3.5
if ($LASTEXITCODE) { throw 'pip failed' }
curl.exe --fail --location --proto '=https' -o $archive "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$name.tar.bz2"
if ($LASTEXITCODE -or (Get-FileHash -LiteralPath $archive).Hash -ne $checksums[$engine]) { throw 'check model archive' }
tar.exe -xf $archive -C $dir "$name/model.int8.onnx" "$name/tokens.txt"
if ($LASTEXITCODE) { throw 'model files missing' }
$env:PYTHONPATH = Join-Path $dir 'deps'
$env:ECHO_ASR_MODEL = Join-Path $dir $name
@{ engine=$engine; model=$env:ECHO_ASR_MODEL; allow_unscored=$false } | ConvertTo-Json
```

最后一行输出供 V1 配置使用。保持本窗口下的 `PYTHONPATH` 有效。两个 ONNX 后端本轮均没有可靠的整句置信度，也不注入 SAPI 热词。默认收到无分数结果会拒绝执行。建议先按下节只测识别，在了解误听风险后才考虑显式启用 `allow_unscored`。开放拾音无法凭同音字区分说话人，谨慎使用。

## 在仓库复现

```powershell
python -B -S -m unittest discover -s tests -p test_voice_asr.py -v
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/voice_samples.ps1 -Destination build/voice-samples
$env:ECHO_ASR_BENCH = 'sapi' # 测 ONNX 时改为上节设置的 $engine
python -X utf8 -B -S -m unittest discover -s tests -p test_voice_asr.py -k SyntheticSpeech -v
Remove-Item Env:ECHO_ASR_BENCH
```

默认测试含六项，用独立假进程检查中文、标点、号位、静音、截断、异常、超时和清理。另有一项需要显式选择引擎，按文件读取合成语音，不使用麦克风、扬声器、游戏或外部角色。进程启动后按同一顺序运行 20 条样本，计时从 PCM 就绪到本地解码返回，包括进程间传输。P50 与 P95 使用向上取整的样本排名，第一个请求也计入。没有计入语音活动检测、按键松开、宿主筛选、游戏写入或动作时间。

| 2026-12-30 Windows 本机 | 初始化 ms | 逐字一致 | P50 ms | P95 ms | 最慢 ms |
|---|---:|---:|---:|---:|---:|
| Windows SAPI，MS-2052-80-DESK | 1674 | 17/20 | 84 | 181 | 195 |
| SenseVoice，双线程 | 1490 | 15/20 | 96 | 118 | 155 |
| Paraformer，双线程 | 1568 | 15/20 | 33 | 44 | 56 |

- 三端均正确识别「二号回来」「全体回来」「小月二号回来」「一号和二号回来」「二号别回来」「他说二号回来」。SAPI 的 13 条高分样本通过 0.75 分数线。单字「停」整段输入时只有 0.56 分，经过分段器裁剪后另测为 0.91 分。真实麦克风表现需要另验。
- 三端都误听游戏对白、同音人名和「黄金树立誓」。两个 ONNX 引擎还误听了「奶我」「小月奶我」，例如「乃我」。仅有精确文本匹配也不能推断授权或执行成功。
- SAPI 最初在「二号回来」后停顿再说「二号别回来」时，只返回 0.99 分的前句。加入识别时间窗检查后，两段合成语音间额外增加 100、260、450、700、1000、1800 ms 静音的六种情况均被拦截。仅尾部静音仍保留原指令。
- 本次识别器启动或识别失败不会回退到云端。实测混用 Paraformer 模型和 SenseVoice 引擎时，原生库会终止所在进程。现将三个后端都放在独立常驻进程，错配测试中控制程序收到 `OSError`。初始化最多等 12 秒，每次识别最多等 5 秒，关闭时等待或终止本次子进程。角色宿主还会更早丢弃过期结果。

## 代码交接

只需额外安装 `voice/asr.py`。在同一工作线程调用 `load(engine, model=None, *, hotwords=(), context_enabled=False)`，`hotwords` 传角色名列表。返回实例的 `recognize(pcm)` 接收 16 kHz、单声道、有符号小端 16 位 PCM 字节，返回 `(text, confidence)`。空结果为 `("", None)`，未知分数为 `None`，不伪造分数。释放时调用 `close()`。无效参数、引擎不可用或超时分别抛出 `ValueError`、`OSError` 或 `TimeoutError`。默认日志不输出音频、识别原文和命令行中的私有数据。

## V1.5 多候选和连续指令

**复测提醒。** 下表为首轮结果。长时间重复合成回放后，同一连读唤醒样本在开关两侧都出现低分拒绝，长句确认也有误识别。详见[最终复测与两段唤醒](../voice/v15.md#连续回放后的识别限制)。建议先说「小月」，再说「二号回来」。

开启上下文时，SAPI 另加载一个低优先级语法，用于听清「先别管他」「还是让二号去」「刚才那个」「锁定的那个」等需要参考上一轮的说法。它保留自由听写和原有短令语法。角色宿主仍需检查原指令、授权和锁定。识别器本身不能确定「那个」指的是谁。

每个语音片段选择以下一种调用，避免二次识别。

- `recognize(pcm)` 沿用 V1，只返回第一条识别结果，不读取候选列表。
- `recognize_candidates(pcm)` 返回最多五个不同文本组成的元组，第一项是同次解码的原文与分数，其后是同次 [SAPI Alternates](https://learn.microsoft.com/en-us/dotnet/api/system.speech.recognition.recognitionresult.alternates?view=netframework-4.8.1)。无结果或检测到截断时返回空元组。SAPI 原始分数达到 0.75 时不提取或传输备选。此处 0.75 仅用于选择是否读取候选，真正允许执行的分数线由语音设置和宿主判断。两个 ONNX 后端只返回一个无分数结果，绝不补写其它转录。
- 候选按识别器给出的先后顺序提供。实测原文「二号别回来」约 0.539 分，备选「二好别回来」约 0.543 分，「二号比回来」约 0.492 分。分数不能单独决定是否改字、去掉否定或扩大指令对象。

### 合成语音对照

在同一台 Windows 机器上，使用[原有 20 句](../../tests/fixtures/voice/samples.json)与[上下文 16 句](../../tests/fixtures/voice/context.json)各一次。关闭上下文时原文逐字匹配 26/36，开启后 29/36，其中 12 条有多条真实转录。下表是选取的原始分数，保留三位小数。表中分数反映模型自己的估计，不代表指令正确率。

| 输入 | 关闭上下文 | 开启上下文 |
|---|---:|---:|
| 二号去打那个骑士 | 0.136 | 0.977 |
| 就是我现在锁定的那个 | 0.273 | 0.978 |
| 锁定的那个 | 0.080 | 0.902 |
| 先别管他 | 0.343 | 0.841 |
| 还是让二号去 | 0.080 | 0.970 |
| 刚才那个 | 0.243 | 0.976 |
| 小月先别管他 | 0.344 | 0.951 |

上述七句在开启后均逐字匹配。转述、条件句与否定例均未被听成对应的独立指令。「不要叫二号停下」仍误听为「不要找二号停下」。「一号保护我」仍可能听成「你好保护我」。两句分别标作「乃我」与「奶我」的合成音频在本机的 19520 个采样点**完全相同**。识别器能在两者上都给出高分「奶我」。对人工输入的「乃我」做澄清，并不能保证这段声音在开放麦克风里可安全区分。

另将「二号回来」「全体回来」「小月二号回来」轮流送入两个已预热进程，每句十次，开关每轮交换先后。36 条基础回放之后，每组 30 次都识别出正确、高分的短令。仅从 PCM 提交到解码返回，关闭时 P50 / P95 / 最慢为 103.5 / 156.8 / 175.1 ms，开启时为 114.3 / 164.4 / 167.9 ms。此轮 P95 相差 7.6 ms。单轮没有隔离整机负载，是否稳定回退还要看相同负载下的全链路配对复测。

在仓库根目录运行以下命令。输入只来自合成 WAV。测试不会打开麦克风，也不使用真实模型账号。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/voice_samples.ps1 -Destination build/voice-context -Context
$env:ECHO_ASR_CONTEXT = '1'
python -X utf8 -B -S -m unittest discover -s tests -p test_voice_asr_context.py -v
Remove-Item Env:ECHO_ASR_CONTEXT
```

### 模型卡住和断线时的本地短令

[故障对照](../../tests/test_voice_harness_context.py)从临时安装目录启动真实文字控制台、角色宿主、两种 Harness 配置和 Bridge。模型端是本机独立假 ACP 进程，游戏端是回环上的模拟 DLL。每场先确认二号正在右后跟随，再让第二个站位请求只返回半条消息。卡住的进程在收到取消后才补发旧结果，另一种进程直接退出。分别插入「停」与「二号回来」，再向新会话追问，核对执行目标和请求 ID。

下表每格是**关闭 / 开启**上下文的一对实测毫秒数。计时从输入本地文字到 Bridge 写出，不含语音、真实模型、游戏移动和最终回执。

| 配置与故障 | 停 | 二号回来 |
|---|---:|---:|
| DSH 卡住 | 174.5 / 195.4 | 194.8 / 175.7 |
| DSH 断线 | 133.2 / 151.4 | 142.6 / 146.9 |
| MiniMax Code 卡住 | 137.5 / 147.0 | 170.0 / 162.0 |
| MiniMax Code 断线 | 140.9 / 159.6 | 128.5 / 128.4 |

首次对照中，模拟游戏的快照与回执并发发送，导致测试程序等待的已收帧数被跳过。将本测试的模拟 DLL 写入串行化后，16 场复验全部通过。每场只有初次跟随和本地抢占两笔写入，目标均为二号。「停」只撤销对应的原任务。旧回复没有覆盖新指令，新会话能正常回答追问。正式 Harness 和 Bridge 均未为这个测试修改。

```powershell
$env:ECHO_ACP_CONTEXT = '1'
python -X utf8 -B -S -m unittest discover -s tests -p test_voice_harness_context.py -v
Remove-Item Env:ECHO_ACP_CONTEXT
```

默认回归只跑开启上下文的八场。与真实模型、真人语音及游戏实测结果分开记录。
