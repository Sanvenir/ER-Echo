# Voice V4 离线验收

2026-12-31 · Windows x64 · Python 3.11 · [试用指南](v4.md) · [回归用例](../../tests/test_voice_v4.py)

## 本次结论

可以用 V4 试聊、检查约定和复盘。实际进档、真人按键、游戏背景音、输出回声及跨次游玩验收留到统一游戏实测。当前的游戏回执来自真实 Bridge 连接的模拟 DLL。试聊只产生预演。没有使用云端模型、真实语音设备或私聊数据。

| 验证范围 | 结果 |
|---|---|
| V4 专项 | 21 项通过。覆盖键盘确认、跨局停用与重绑、撤销、连续三次启动、换角色、换装备、授权收回、重召、断档、分组提交及旧回答隔离 |
| 合成 PTT | 在安装版回放草案、疑问、转述、否定、口令、询问往事和撤销后的口令。只有生效期间完整说「救命」提交了 1 次归队 |
| 回忆 | 选中终态回执后可以跨进程找回，玩家补充可更正，删除后不再召回。低血量未推断脱险，施法结果未知未改为成功。旧角色协议和面板收不到摘要 |
| V3.2.1 兼容 | 用同一批 14 条合成语音分别关闭和开启角色近音处理，共 28 轮符合预期。否定、转述和条件句都未提交动作。SenseVoice 模型与采集、解码、字幕、语境相关的 7 个模块均与 V3.3 安装文件一致 |
| Rust | 127 项通过，1 项按项目设置忽略 |
| Python 扩展回归 | 共 672 个测试方法，670 个通过，1 个可选的 Windows SAPI 识别测试未通过，1 个真实供应商回放未启用。V4 专项包含在总数中 |

### 旧 SAPI 识别器

额外开启 `ECHO_ASR_CONTEXT=1` 后，`WindowsAlternates.test_context_and_warm_crossover` 中两句出现 22 次子测试失败。「小月二号回来」转写正确，置信度约 0.64，低于 0.75 门槛。另一句「就是我现在锁定的那个」被识别为「就说我现在所定的那个」。用 V3.3、V4 各自解压安装的识别模块回放相同音频，两版都重现这两点。保留测试门槛与旧识别器。本次按键语音走本地 SenseVoice。

## 交付与校验

本机包为 `dist/tools/ER-Echo-Setup-0.5.0-V4-Voice.zip`，231,039,435 字节。ZIP 根目录包含试聊与试音入口、V4 说明及原 V3.3 对照报告。未包含角色私有程序、个人配置、凭据、音频样本或回忆数据库。

| 文件 | SHA-256 |
|---|---|
| Setup ZIP | `815f1ef46fc7ad98396c5b549a98cdabb28d3bb3bd149c5da5781329af4894f6` |
| er_echo.dll | `65c5f056f6f1eaf344b7f010ba3949cbef6c3682775e726b6f126947c8c738a5` |
| 096720_logic.luabnd.dcx | `732b7c7b6985389ab13a30f7c87605496909a0fa484547c69dbee2ec5eb6ae50` |

本次没有改动 Lua。构建当前工作区 release DLL，生成含本机 SenseVoice 和 CPU 依赖的 payload，再用 `tools/build_gui_exe.ps1` 打包。重新从 ZIP 解压运行 `--selftest-setup`，392 个文件，零错误。将该 Setup 分别安装到临时 ME2 和 Convergence 目录，比对实际安装的 DLL、AI binder 和全部 Agent 清单文件，校验模型和依赖，均通过。

## 复测

在仓库根目录执行以下命令。未设置 `ECHO_PTT_PLUGIN` 时只跳过需要安装版 SenseVoice 的回放。启用安装版回放时将该变量指向含 `voice_runtime` 的临时插件目录，测试自行创建本地回环 Bridge、临时数据和合成音频。

```powershell
py -3.11 -B -S -X utf8 -m unittest discover -s tests -p test_voice_v4.py -v
py -3.11 -B -S -X utf8 tests/voice_role_trial.py $env:ECHO_PTT_PLUGIN --compare-context
```

统一游戏实测时，先选一条有明确回执的经历保存，退出并再次进档。检查旧约定尚未生效，启用回忆后核对当时事实及玩家补充，再对当前成员重新绑定。最后验证重召、换装和撤权，再分别撤销约定与删除经历。
