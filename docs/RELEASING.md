# ER Echo 发布手册

## GitHub 语音预览版

`0.6.0-preview.1` 仅在 GitHub 以 Pre-release 发布。对应的 DLL 和 Windows 数值版本为 `0.6.0`，产品版本、发布说明、ZIP 和标签带完整预览号。安装包自带 SenseVoice、Python 和模型许可。预览版只附完整 Setup ZIP 与校验清单，保留原稳定版下载入口。

~~~powershell
$v = '0.6.0-preview.1'
python -B -X utf8 tools/pack_command_ai.py
./mod/build.ps1 -BuildOnly
./tools/package_payload.ps1 -SkipBuild -WithSenseVoice -Version $v
./tools/build_gui_exe.ps1 -SkipPayload -WithSenseVoice -Version $v
$dir = "dist/preview/$v"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
Copy-Item -LiteralPath "dist/tools/ER-Echo-Setup-$v.zip" -Destination $dir
python -B -X utf8 tools/verify_release.py $dir $v
Copy-Item -LiteralPath "$dir/release-checksums.txt" -Destination "docs/RELEASE-CHECKSUMS-$v.txt"
./tools/publish_github_release.ps1 -Version $v -Prerelease -Draft -DryRun
~~~

逐步检查命令结果。提交并推送源码、发布说明和清单，确认工作区干净且获准发布后再去掉 `-DryRun`。核对草稿标签、目标提交、两个文件的字节数和 SHA-256，保留 Pre-release 标记发布。发布后复核下载和稳定版链接。

## 正式版流程（以 0.5.0 为例）

Nexus Mods 和 GitHub Releases 使用同一批 ZIP。以下示例使用 **0.5.0**，版本目录是 `dist\nexus\0.5.0\`。

| 文件 | 用途 | Nexus | GitHub |
|---|---|---|---|
| `ER-Echo-Setup-0.5.0.zip` | 一键配置，含 Setup.exe 和完整运行库 | Main files | 上传 |
| `ER-Echo-0.5.0.zip` | 熟悉加载器配置的玩家手动安装 | Optional files | 上传 |
| `ER-Echo-0.5.0-ESD-fallback.zip` | 原版赐福未显示「战友」入口时的备用 ESD | Optional files | 上传 |
| `release-checksums.txt` | 三个 ZIP 的字节数和 SHA-256，以及 DLL 的 SHA-256 | 核对和审核申诉 | 上传 |

`dist\tools\` 存放 Setup 构建产物，`build\payload\` 是嵌入安装器的文件，`build\nexus-stage\` 是手动包与 fallback 的暂存目录。旧式平铺包和实验插件包见 `tools\package_release.ps1`、`tools\package_plugin.ps1`，用于本地旧布局和插件测试。

此次整理前的 ZIP 按原版本存放在 `dist\nexus\legacy\`，包括上一轮的 `0.3.0` 候选包。正式发布从 `dist\nexus\0.5.0\` 取文件。

## 本地准备

1. 核对 `mod/Cargo.toml`、`mod/Cargo.lock`、[版本说明](RELEASE-NOTES-0.5.0.md)和 [Nexus 页面字段](../nexus/page-fields.md)。后续版本从 Cargo 版本号派生构建目录，发布时显式传相同版本给上传脚本。
2. 从仓库根目录运行构建和干跑。Lua 有改动时使用 `-RebuildAi`，其余构建可以省略该参数。

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_all.ps1 -RebuildAi
   powershell -NoProfile -ExecutionPolicy Bypass -File tools\publish_github_release.ps1 -Version 0.5.0 -DryRun
   ```

3. 构建会检查三个 ZIP 的完整性，解压 Setup 并运行自检，在原版 ME2 和法魂 me3 临时目标里安装并对比 DLL 与 AI binder。干跑会检查三个 ZIP 的字节数和 SHA-256，并列出四个 GitHub 资产及预计使用的提交。
4. 按 [Nexus 发布清单](../nexus/checklist.md) 完成剩余验收。确认后固定版本目录里的 ZIP 和清单，发布和审核使用同一份文件。已发布内容有修改时，升版本并生成新的版本目录。

## 正式发布

收到发布确认后，提交与包对应的源码、版本说明和仓库中的 `nexus/release-checksums.txt`，再将该提交推送到 `origin/main`。保留本地已经验收的 ZIP，提交校验清单后无需重打包。重跑干跑，确认 HEAD、tag、版本和四个资产。若包里的源码或资源有变动，重新构建并验收后再提交。

### GitHub Releases

用具备仓库 Contents 写权限的凭据。脚本依次尝试 `-Token`、`GITHUB_TOKEN`、本机 Git 凭据。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\publish_github_release.ps1 -Version 0.5.0 -Draft
```

脚本确认工作区干净且 HEAD 已推送，创建或复用指向同一提交的 `v0.5.0`，并把四个资产上传到草稿。上传中断时，在同一版本和同一草稿下加 `-UpdateExisting` 补传。保留 `-Draft`，核对草稿正文与四个资产后在网页发布。已有同名 tag 指向其他提交时，先核对该 tag 的来源和状态。

也可以在 GitHub 网页选择指向发布提交的 `v0.5.0`，标题填 `ER Echo 0.5.0`，正文用 [版本说明](RELEASE-NOTES-0.5.0.md)，并附上版本目录中的四个文件。

### Nexus Mods

按 [发布清单](../nexus/checklist.md) 更新页面。文件类别按上表选择，文件描述用 [file-description.md](../nexus/file-description.md)，更新日志用 [changelog.md](../nexus/changelog.md)。若进入审核申诉，用本次清单里的 SHA-256 和原 ZIP。

## 发布后核对

1. 核对两个渠道的版本号与文件名。下载三个 ZIP，对照本地版本目录中的 `release-checksums.txt`。
2. 在 Nexus 页面补上 GitHub 镜像链接，将日期、提交、tag 和两个渠道的链接记入发布记录。
