# ER Echo 仓库规则

- 每次修复完成后都要重新打包 Windows Setup，并在交付时提供新生成的 ZIP 路径。Lua 有改动时先重建 AI binder，再用当前工作区编译 DLL、生成 payload，最后用 `tools/build_gui_exe.ps1` 生成含完整运行库的 Setup ZIP。
- 从本次 ZIP 解压运行 Setup 自检，核对实际安装的 DLL 和 AI binder 与本次构建一致。本地打包是修复的交付步骤。发版、上传和打 tag 需要用户明确要求。
