# ER Echo 仓库规则

- 每次修复完成后都要重新打包 Windows Setup，并在交付时提供新生成的 ZIP 路径。Lua 有改动时先重建 AI binder，再用当前工作区编译 DLL、生成 payload，最后用 `tools/build_gui_exe.ps1` 生成含完整运行库的 Setup ZIP。
- 从本次 ZIP 解压运行 Setup 自检，核对实际安装的 DLL 和 AI binder 与本次构建一致。本地打包是修复的交付步骤。发版、上传和打 tag 需要用户明确要求。

## 本机玩家验收

- 交给用户实玩验收时，由 Codex 准备环境、启动 DSH，让 DSH 配置并启动游戏。使用本次已自检的完整 ZIP，复用固定验收工作区。无需用户新建 DSH 工作区、手动解压或排查占用进程。自动化测试仍用独立存档。
- 本机沿用上次已确认的原版 ME3、DSH 一号、自由对话、共享转写和中文播报。已设称呼沿用当前配置。用户另有指定时以本次要求为准，可用 `--slot` 和 `--name` 传入。使用 `python -I -B -X utf8 tests/dsh_acceptance.py --zip "<本次 ZIP>" --game "<原版 Game 绝对路径>" --slot 1 --listen free --tts --apply`。不加 `--apply` 只预检。脚本不随玩家安装包发布。
- 核对本次游戏进程、语音状态和连接，停在标题画面交给用户进档。已启动的验收会话不要自动关闭。遇到占用先查该进程和本轮日志，保留无关工作区和进程，不按进程名或端口批量结束。
