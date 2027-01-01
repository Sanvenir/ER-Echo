# 艾尔登回响 · 安装与排查

## 安装或更新

只在离线单人模式使用。先备份存档，退出游戏，从通知区域退出旧版 Setup，再将新版 Setup ZIP **完整解压到可写目录**，保留 `_internal`。运行 `ER-Echo-Setup.exe`，选原版的 `ELDEN RING\Game` 或法魂的 `Convergence3\ConvergenceER`，点击「一键配置」和「启动游戏」。原版支持 ME2 或 me3，法魂使用自带的 me3。详见 [法魂说明](CONVERGENCE.md)。

已经用 Setup 安装过的玩家可选相同目录重新配置，保留现有队友档案。「仅刷新外观」保留已有等级和装备。菜单语言默认跟随游戏，可在「高级设置」修改。

## 可选的按键语音

完整语音包已带 Python 3.11 x64 和本机识别模型。打开「语音助手」即可「检查环境」「按键试音」或「角色试聊」，无需先安装游戏插件。输入 `/quit` 退出测试。

完成普通安装后，在「安装 / 配置」或「语音助手」勾选 **「启用语音」**，点 **「启动游戏」**。首次默认选择一号，也能在「语音助手」里选择其他队友并取一个对话称呼。统一使用开阔感知，模型能看到你周围 35 米内未交战的敌人，可能提前发现隐藏敌人。也可在游戏关闭时提前点「一键配置语音」。两页共用同一开关，默认关闭，按游戏目录记住。以后只需点「启动游戏」，所选队友出战后即可按住 F3 说话。

退出游戏时，随游戏启动的语音和 Bridge 会自动退出，即使还没进档。取消勾选可停止下次自动启动，保留已有授权。麦克风权限、添加中文音色和修复下载见[语音配置教程](voice/setup.md)。

## 添加角色或恢复已删除的队友

在「队友档案」选中要补充的档案，点 **「导入角色…」**。Setup 会扫描当前游戏版本的存档和「高级设置」里的「额外存档位置」。勾选一名或多名角色后确认。导入只更新所选档案，不会切换游戏正在使用的档案。还没有档案时，先点「新建并扫描存档」。

- 新角色会自动勾选「游戏候选」。已登记的角色会跳过，包括取消了「游戏候选」的队友。
- 已删除的队友默认恢复原有成长、装备和「游戏候选」勾选状态。若原游戏存档里还有该角色，可改选「从存档导入」，使用存档中的等级和装备。

## 设置队伍人数和血条

原版和法魂版都支持 **最多 10 名队友**，不含玩家。新队伍默认 3 人，候选不足 3 人时按实际人数出战。升级后沿用已保存的人数和名单。手动更新时，请同时替换同一版本的 `er_echo.dll` 和 `script\096720_logic.luabnd.dcx`，让大队召回和跟随使用一致的距离。

1. 打开「赐福 → 战友 → 队伍人数」。每点一次加 1 人，10 人后回到 0 人，0 表示不召唤。
2. 进入「出战名单」，点击 1–10 号位切换角色。人数超过候选数时，新增号位会按顺序重复使用已有角色。
3. 返回「战友」，点「立即重新召唤」。1–3 人沿用原生血条和站位，4–6 人按单圈、7–10 人按内外两圈安排出生位置，实际落点会随地形调整。

4–10 人的队伍条通过独立窗口显示在画面左侧。建议使用**无边框窗口**。若看不到血条，请先退出赐福和置物包，切回游戏前台。详见[使用指南](usage.md)。

## 赐福显示「战友（0/10）」

分母 10 表示队友上限。点进「战友」，先看第一项显示什么。

| 看到的情况 | 操作 |
|---|---|
| 队伍人数 0/10 | 候选已读入。点击「队伍人数」选择 1 至 10 人，再点「立即重新召唤」。 |
| 提示勾选游戏候选 | 在 Setup「队友档案」选当前档案，至少勾选一个「游戏候选」。有档案但列表为空时点「导入角色…」，没有档案时点「新建并扫描存档」。切换档案时点「使用此档案」，回赐福「立即重新召唤」。 |
| 提示使用手动版导入 | 打开完整的 Setup，选游戏目录，直接到「手动版导入」，无需再次安装或装 Python。指定存档，点「读取存档」，选角色并「导出选中」，确认写入实际加载的 DLL 旁的 `er_echo.ini`，重新进入游戏。 |

手动版导入会备份 ini，用本次导出名单替换原来的个人候选，保留已配置的内置角色。重复导出会另存新文件，旧档案的成长数据仍在原文件里。也可直接在 `[clone]` 下填写 `profiles=profiles/builtin_sanvenir.json` 测试内置队友。相对路径先从 ini 所在目录查找，再尝试游戏工作目录。

## 和其他 DLL 一起启动

退出游戏。按其他模组的说明放好可信的 DLL 和配套资源，放在 ER Echo 插件目录之外。用 Setup 配置好游戏后，打开「高级设置 → 添加模组 DLL…」，选择文件（例如光荣商人的 `ermerchant.dll`），确认弹窗中的配置文件。Setup 会先备份，只加入所选 DLL 的路径。下次从 Setup 启动即可。

| 从 Setup 启动的版本 | 实际读取的配置 |
|---|---|
| 原版 ME2 | `Game\config-er-echo.toml` |
| 原版 me3 | `Game\er-echo.me3` |
| 法魂 | `ConvergenceER\me3\` 下本次选用的 `convergence*.me3` |

切换加载器或启动配置后请重新检查。手动用 ME2 时，合并到启动脚本实际指定的 `external_dlls` 和 `mods` 数组中，保留原有条目，避免同时加载两份 ER Echo。**只加 DLL 会漏掉随行 AI 和赐福菜单资源**，详见下方第 2、3 步。其他模组若替换了相同脚本、赐福菜单或骨灰载体，可能仍会冲突。添加 DLL 不会自动合并这些资源。

## 启动后没有声音

先让游戏进入前台并完成读档。在 Windows 音量合成器里检查 `eldenring.exe` 的静音状态、音量和输出设备。若只有从 Setup 启动才无声，先从托盘退出旧版 Setup，再用完整解压的新版启动。仍有问题时，请记录游戏版本、加载器、使用的配置和直接用相同加载器启动时是否有声。

> **路径约定（2026-11-21 起）**：源码已搬到 `D:\Projects\ER-Echo\`，**不再放在游戏目录里**。
> 下文例子里的 `er-echo\tools\...`、`er-echo\bridge\...` 都指**仓库根目录**
> （即 `D:\Projects\ER-Echo\tools\...`）。脚本会自动探测游戏目录
> （`-GameDir` 参数 → `$env:ER_ECHO_GAME_DIR` → Steam 注册表/libraryfolders.vdf），
> 不需要再靠「脚本自己在 Game\er-echo 里」猜路径。
>
> **已经用安装器装进游戏的**：游戏侧的 `mods\ER-Echo\` 就对应这里的 `er-echo\`。
> 把下文的 `er-echo\...` 换成 `mods\ER-Echo\...`（例如 `er-echo\tools\doctor.ps1` →
> `mods\ER-Echo\tools\doctor.ps1`，`er-echo\docs\` → `mods\ER-Echo\docs\`）。
> 手动包（解压到游戏根目录）则保持 `er-echo\...` 不变。

---

## 0. 一句话兼容性

| 项目 | 要求 | 不满足会怎样 |
|---|---|---|
| 游戏版本 | **1.17.2**：`eldenring.exe` 产品版本 `2.7.2.0`（全球版）或 `2.7.2.1`（日版） | 不加载或闪退（RVA/AOB 全部错位） |
| 系统 | Windows 10/11 x64 | 根本加载不了（DLL 是 x64） |
| 运行库 | 游戏 DLL 仅依赖系统 DLL，完整语音包自带 Python | 语音提示缺少 VC++ 时见[修复步骤](voice/setup.md) |
| 加载器 | 原版用 ME2 或 me3，法魂用自带 me3，确认加载的配置同时包含 DLL 和脚本 | 缺少队友、菜单或随行 AI |
| 网络 | 离线单人，从 Setup 或手动包的离线启动器启动 | 带模组上线有封禁风险 |
| 存档 | 不改 `.sl2`：注入只发生在内存 | 但仍建议先备份 |
| 其他 mod | 不要和改 `m00_00_00_00.talkesdbnd.dcx` 或大改 param 的 mod 混用 | 菜单冲突 / 参数行语义不对 |

**证据（不是猜的）**：

* `mod/vendor/fromsoftware-rs-main/crates/eldenring/src/rva.rs` 里只注册了两个版本：
  `(LANG_ID_EN, "2.7.2.0")` 和 `(LANG_ID_JP, "2.7.2.1")`，其他版本 `rva::get()` 直接 panic；
* `mod/src/ui.rs`、`ezstate.rs` 的 AOB 注释标注「1.17.2 实测」，是逐字节匹配的；
* `er_echo.dll` 使用 Windows 系统库，队伍条所需的 `user32` 和 `gdi32` 随系统提供，无需另装运行库。
* 版本不对时启动路径有 `catch_unwind` 兜底：实测（脱离游戏单独 `LoadLibrary`）
  会写一条 `wait_for_instance panicked（exe 名/版本不匹配）` 然后空转，不会把宿主带崩——
  但仍不要指望它在错版本上能用；
* 赐福菜单靠 `mod/script/talk/m00_00_00_00.talkesdbnd.dcx`（版本绑定的 ESD）。

---

## 1. 全新安装（另一台机器）

下面命令都在**游戏根目录**（和 `eldenring.exe` 同级）执行。
`<Game>` 代表类似 `...\steamapps\common\ELDEN RING\Game` 的路径。

### 第 0 步：备份 + 锁版本 + 先确认「不带 mod 能进标题」

1. **先裸启动一次**：不经过 ME2，直接 `eldenring.exe`，能进标题界面并稳定站 1 分钟。
   如果这一步就崩/秒退，问题在游戏本体或 EAC，不在 mod——先校验文件 / 重装 EAC / 重装游戏
   （详见 §3 的「坑 2」），别往 mod 上找。
2. 退出游戏和 Steam 云同步；备份存档：
   `%APPDATA%\EldenRing\<你的SteamID>\ER0000.sl2`。
3. **别让 Steam 自动更新游戏**：Steam 里对 ELDEN RING 关闭自动更新，或用离线模式。
   一旦更新到 1.17.3+，本 DLL 需要重新逆向 + 重编译才能用。

### 第 1 步：装 ModEngine2

从 [Mod Engine 2 官方 release](https://github.com/soulsmods/ModEngine2/releases) 解压到游戏根目录，确认有：

```
modengine2_launcher.exe
modengine2\bin\modengine2.dll
config_eldenring.toml
launchmod_eldenring.bat          ← 官方版没有 -p；用发布包里的替换（见第 2 步）
launchmod_eldenring_admin.bat    ← 发布包新增，自提权
```

> 下载页：[Mod Engine 2 Releases](https://github.com/soulsmods/ModEngine2/releases)
> （ME2 已停止更新、仓库已归档；继任者是 [me3](https://github.com/garyttierney/me3/releases)）。
> 安装器 exe 的「加载器安装步骤…」里有同样的图文步骤和跳转按钮；
> **安装器不打包、也不分发 ME2 / me3**，只写 ER Echo 文件和配置引用。
> 玩 Convergence 的话**不用装 ME2**：它自带 me3，见 [CONVERGENCE.md](CONVERGENCE.md)。

> **为什么要换 bat**：ME2 2.1.0 的 `-t er` 会去探测 Steam 安装路径，个别机器上直接
> `0xC0000409` 崩在 `ucrtbase.dll`（双击 bat 一闪就没）。发布包的 bat 固定带
> `-p ".\eldenring.exe"`，跳过这段探测。

### 第 2 步：放 mod 文件

把发布包（`ER-Echo-<日期>`）里的内容覆盖进来，至少要有：

```
er_echo.dll                         ← 注入的游戏内逻辑
er_echo.ini                         ← 配置（profiles / 菜单语言）
er_echo_i18n.example.ini            ← 多语言覆盖模板（可选，复制成 er_echo_i18n.ini 才生效）
mod\script\096720_logic.luabnd.dcx   ← 随行 AI 脚本
mod\script\talk\m00_00_00_00.talkesdbnd.dcx   ← 赐福菜单必需（见下）
profiles\builtin_sanvenir.json      ← 内置角色 Sanvenir（彩蛋 / 备用，默认名单里就有）
profiles\profile.example.json       ← 格式示例（不想要可删）
er-echo\tools\...                   ← 导出档案 / IPC 工具
er-echo\bridge\...                  ← LLM 导演（可选）
er-echo\docs\...                    ← 文档
```

> **关于 `mod\script\talk`（实测修正）**：这个 ESD **必须挂载**，否则 EzState 注入会报
> `cannot find grace root list start state`，赐福里不会出现「战友」。
> 也就是说 `config_eldenring.toml` 里要有 `mod_loader` 的 `mods` 条目指向它。
> （早期以为「运行时注入不需要 ESD」，2026-11-21 实测证伪。）

### 第 3 步：确认 `config_eldenring.toml`

下例适用于手动版 ME2。已有其他模组时，在现有数组中分别追加 DLL 和资源目录。如果 `mod` 已挂载，只需保留一份挂载记录。

```toml
[modengine]
debug = false
external_dlls = ["er_echo.dll"]

[extension.mod_loader]
enabled = true
mods = [
  { enabled = true, name = "er-echo", path = "mod" },
]
```

> `mods = []` 时 ME2 不会读 `mod/`，赐福里不会有「战友」——这是最常见的坑。

### 第 4 步：导出你自己的角色档案

可以使用上文的「手动版导入」完成。偏好命令行的玩家也可以使用随包脚本。

```powershell
# 4.1 列出存档里的角色（自动找 %APPDATA%\EldenRing 下最新的 ER0000.sl2）
python er-echo\tools\export_profile_from_save.py --list

# 4.2 导出某个槽（0..9）
python er-echo\tools\export_profile_from_save.py --slot 2 -o profiles\me.slot2.json

# 4.3 想一次导出全部
python er-echo\tools\export_profile_from_save.py --all -d profiles
```

然后改 `er_echo.ini`：

```ini
[clone]
profiles=profiles/me.slot2.json
```

> 不导出也能玩（`profiles` 留空）——但召唤出来的会用**玩家自己**的装备外观，
> 不是「另一个存档的角色」。

### 第 5 步：启动

```powershell
.\launchmod_eldenring.bat
```

**不要**在 Steam 里点「开始游戏」：那会拉起 `start_protected_game.exe`（EAC），
mod 不加载，而且带 mod 存档上线有封号风险。

如果这样启动后**游戏窗口大约 10 秒就消失**（事件查看器里 `eldenring.exe`
`0xc0000005`、偏移 `0x1EBCEF9`），改用管理员版：

```powershell
.\launchmod_eldenring_admin.bat
```

它只是多了一步 UAC 提权：提权后 Steam 的游戏内覆盖层注不进游戏进程，
就不会和 ModEngine2 的钩子在输入层打架。代价是游戏里没有 Steam 覆盖层。
不想每次弹 UAC 的话，也可以改成在 Steam → 设置 → 游戏中 里关掉
「启用 Steam 界面」，然后继续用普通版 bat。

### 第 6 步：验证

先跑自检（只读，游戏不用开）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File er-echo\tools\doctor.ps1
```

进游戏后看 `er_echo.log`（UTF-8）：

```
er_echo attached (target exe 2.7.2.0)
i18n: language=zh-CN (source=manifest, er_echo.ini language="game", ...)
ui: message hook installed at ... (rva ...)
ezstate: ...
```

* 坐在赐福，最上面一项是「战友（n/10）」或「Comrades (n/10)」；
* 用一次骨灰，或按 **F8** 手动召唤；
* `er_echo.log` 里应出现 `summon: using profile '...' lv..`。

### 第 7 步（可选）：LLM 导演

```powershell
python er-echo\bridge\director.py --llm mock          # 先跑 mock 自测
python er-echo\bridge\director.py --llm openai --model gpt-4o-mini --api-key $env:OPENAI_API_KEY
```

只用标准库，不需要 `pip install`。

## 1.1 加载器（Mod Engine 2 / me3）：下载页与选择

| 玩法 | 加载器 | 获取方式 | 本工具的做法 |
|---|---|---|---|
| 原版 | **Mod Engine 2** 2.1.0 | [ME2 Releases](https://github.com/soulsmods/ModEngine2/releases) 下载 `ModEngine-*-win64.zip`，解压到游戏根目录（`modengine2_launcher.exe` 与 `eldenring.exe` 同级） | 自动写 ME2 配置，一键启动 |
| Convergence 3.x | **me3**（整合包自带） | [The Convergence](https://www.nexusmods.com/eldenring/mods/3419)；装好后就有 `me3\Windows\me3.exe` | 自动往 `me3\convergence*.me3` 追加引用，一键启动 |
| 原版 + me3 | **me3**（独立安装） | [me3 Releases](https://github.com/garyttierney/me3/releases) 里的 `me3_installer.exe`，或便携版解压到本地目录 | 加载器选「me3（独立安装）」→ 自动写 `<Game>\er-echo.me3`（`[[natives]]` + `[[package]]`）→ 一键启动 |

**ME2 安装步骤（原版）**

1. 打开 [ME2 Releases](https://github.com/soulsmods/ModEngine2/releases)，在 Assets 里下载最新的
   `ModEngine-*-win64.zip`。
2. 解压后把 `modengine2_launcher.exe` 和 `modengine2\` 文件夹放到游戏根目录，
   和 `eldenring.exe` 同级。
3. 回 `ER-Echo-Setup.exe`：游戏路径填 `...\ELDEN RING\Game`，加载器选「Mod Engine 2」或「自动」，
   点「自动检测」→「一键安装」→「一键启动游戏」。
4. 启动后约 10 秒闪退时勾「以管理员身份启动」（Steam 覆盖层 × ME2 钩子的老问题）。

**me3 安装步骤（原版独立安装 / Convergence 自带）**

1. 玩 **The Convergence** 不需要单独装 me3：整合包自带 `me3\Windows\me3.exe`，
   直接把 Convergence 根目录填进安装器即可（加载器会自动固定为 me3）。
2. 只装 me3：打开 [me3 Releases](https://github.com/garyttierney/me3/releases)，下载
   `me3_installer.exe` 按向导安装；或下载便携版解压到本地目录（不要放 OneDrive）。
3. **原版 + me3**：游戏路径填 `...\ELDEN RING\Game`，加载器选「me3（独立安装）」。
   `me3.exe` 路径可以留空（自动查 PATH / 注册表 / 常见目录），找不到就点「浏览…」指定
   （例如 `D:\Games\me3\bin\me3.exe`）。
4. 点「一键安装」：会在游戏根目录生成 `er-echo.me3`
   （`[[natives]]` → `mods\ER-Echo\er_echo.dll`，`[[package]]` → 赐福菜单 ESD），
   并在 `mods\ER-Echo\er_echo_loader.json` 记录这次用 me3。
5. 点「一键启动游戏」：执行
   `me3 launch --auto-detect -p .\er-echo.me3`；装好后命令行手动跑这条也一样。
6. 验证：`me3 info` 正常、游戏能进；`er_echo.log` 里应有 `er_echo attached`。

> 三种组合（原版 + ME2 / 原版 + me3 / Convergence + 自带 me3）都支持「一键安装 + 一键启动」；
> 装完后想换加载器，改下拉再点一次「一键安装」即可（会重写 `er_echo_loader.json` 和对应的 profile）。

> **合规说明**：本仓库和 `ER-Echo-Setup.exe` **不包含、也不分发** Mod Engine 2 / me3 /
> Convergence 的任何文件。安装器只写 ER Echo 自己的文件，并在你已有的加载器配置里追加引用
> （全部带备份）；加载器请从上面的官方页面下载，并遵守各自的许可证。
> 安装器界面里的「获取 Mod Engine 2」「获取 me3」「加载器安装步骤…」就是这几个官方页面的入口。

---

## 2. 换机器迁移清单

| 项目 | 直接拷过去行不行 | 要改什么 |
|---|---|---|
| `er_echo.dll` | ✅ | 版本必须一致 |
| `mod\script\talk\*.dcx` | ✅ | 只对 1.17.2 有效 |
| `config_eldenring.toml` | ✅ | 路径都是相对游戏根目录 |
| `er_echo.ini` | ⚠️ | `profiles=` 换成新机器上你自己导出的 json；想换菜单语言改 `[i18n] language`（`game` = 跟随游戏文本，默认） |
| 作者导出的 profile | ❌ | 那是作者存档里角色的外观/装备，换成你自己的 |
| `er-echo\tools\*.ps1` | ✅ | 都按脚本位置推游戏根目录，不写死盘符 |
| `er-echo\bridge` | ✅ | LLM key 自己配 |
| ME2 本体 | ❌ | 目标机器自己装 |
| 存档 `.sl2` | — | 不要拷别人的存档（会触发存档校验/隔离） |

发布包里的 `tools\` 只保留日常用的部分：`doctor`、`gamedir`、档案导出、IPC 客户端、
`switch_menu_mode`、`reset_to_vanilla`、`diff_profile` / `dump_to_profile` / `make_profile`。
开发/自动化脚本（`auto_start`、`sit_grace`、`press_key`、`shot`、`swap_dll_on_exit`、
`watch_state`、`patch_grace_esd`、`pack_talk_esd`、`build_gui_exe`、`package_*` 等）**只在仓库里**，
发布包已排除——它们会模拟按键/替换 DLL，杀软启发式容易误报，普通用户也用不到。
写死盘符的临时脚本（`live_*.ps1`、`restart_and_test*.ps1`、`restart_and_probe.ps1`、
`analyze_dump.py`、`_probe_magic*.py`）同样只在仓库。

---

## 3. 症状 → 原因 → 处理

| 症状 | 最可能的原因 | 处理 |
|---|---|---|
| 游戏里完全没有变化，`er_echo.log` 也没生成 | DLL 没被注入 | 检查 `external_dlls`；确认是用 bat 启动；看 `modengine2\logs\*.log` 里有没有 `Loaded external DLL ...er_echo.dll` |
| 有 `er_echo.log`，但没有 `attached` | 游戏版本不对 / exe 名不对 | 升级/降级到 1.17.2；看日志里 `CSTaskImp not found` 或 `wait_for_instance panicked` |
| 游戏直接闪退 | 版本不匹配导致 panic，或与其它 DLL mod 冲突 | 先只留 `er_echo.dll` 试；看 `crashdumps\` 和 `er_echo.log` 末尾 |
| 启动约 10 秒后闪退，WER 里 `eldenring.exe` / `0xc0000005` / 偏移 `0x1EBCEF9` | Steam 游戏内覆盖层（`gameoverlayrenderer64.dll`）与 ModEngine2 的钩子在输入层冲突；dump 里的 panic 是 `DLUserInputManagerImpl_win32.cpp(98)` | 用 `launchmod_eldenring_admin.bat`（提权后覆盖层注不进去），或在 Steam → 设置 → 游戏中 关掉「启用 Steam 界面」 |
| 双击 bat 后命令窗一闪就没，事件查看器里 `modengine2_launcher.exe` / `0xC0000409` | ME2 的 `-t er` 会走 Steam 安装路径自动探测，个别机器上这段抛未捕获异常 | 确认启动命令带 `-p ".\eldenring.exe"`（两个 bat 都已带），它会跳过探测 |
| 赐福里没有「战友」 | nested 模式：消息/EzState 钩子没装上（AOB 不匹配）；fallback：`mods = []` 或 ESD 没加载 | 看日志 `ui: message hook installed` / `ezstate:`；fallback 模式下补 `mods`、确认 ESD 在；F8 仍可召唤 |
| 菜单是空白/乱码 | 消息钩子没装上（AOB 不匹配）或语言字体缺字 | 看日志 `message hook installed`；把 `[i18n] language` 改成 `game`（跟随游戏文本语言，默认）或和游戏文本一致的语言 |
| 召唤出来是玩家自己 | `profiles` 为空/路径错 | 重新导出并改 `profiles=` |
| 能召唤但外观不对 | profile 太旧（游戏大版本变了） | 用当前存档重新跑 `export_profile_from_save.py` |
| 游戏目录里没有日志/JSON | 装在 `Program Files` 下没有写权限 | 给目录授权 / 搬出 Program Files / 管理员运行 |
| 卡顿、日志暴涨 | `config_eldenring.toml` 的 `debug = true` | 改 `false`（发布包默认已关） |
| 联机被隔离 | 带着 mod 上线 | 只离线玩；换回干净存档再上线 |

---

## 4. 这个 mod 会往游戏目录写什么

| 文件 | 用途 |
|---|---|
| `er_echo.log`（+ `.1`/`.2`，8 MB 轮转） | 运行日志，排障第一现场 |
| `er_echo_heartbeat.txt` | 上次退出时停在哪一帧/哪个操作（闪退排查） |
| `er_echo_profile.json` / `er_echo_buddies.json` / `er_echo_ride.json` / `er_echo_npc.json` / `er_echo_think.json` / `er_echo_equip.json` / `er_echo_magic.json` | 手动 dump 命令的产物（不自动生成） |
| `er_echo_roster.json` / `er_echo_status.json` / `er_echo_clone_info.json` / `er_echo_weights.json` / `er_echo_summon_state.json` / `er_echo_combat.json` / `er_echo_spirit.json` | 状态 / 名单 / 战斗探针 |
| `er_echo.ini` / `er_echo_i18n.ini` | 只读配置 |

**不写**：`regulation.bin`、`Data*.bdt/bhd`、`.sl2` 存档、`mod\` 下的资源。

---

## 5. 安全与合规

* 只离线；EAC 关闭（`launchmod_eldenring.bat` 直接启动 `eldenring.exe`）。
* 带 mod 的存档上线会被 FromSoftware 隔离（soft-ban），请用干净存档上线。
* 不要分发别人的存档/存档导出物；本仓库的 profile 示例是占位数据。
* 改文件前备份；出问题先删 `er_echo.dll` 再启动一次，确认「游戏本身没问题」。

---

## 6. 升级游戏后要做什么

1. 用 `tools/doctor.ps1` 看版本（会直接报「不受支持」）；
2. 重新确认 RVA/AOB：`docs/implementation-log.md` §1 的工具链 + 重新对偏移；
3. 重编 ESD：`ui/README.md`（`talkesdbnd` 是版本绑定的）；
4. 重新导出 profile（大版本后字段可能变）；
5. 重跑 `tools/verify_after_restart.py` 做回归。
