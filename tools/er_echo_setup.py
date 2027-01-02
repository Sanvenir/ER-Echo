#!/usr/bin/env python3
"""ER Echo 一键安装/配置核心（Me2 原版 · Me3 / Convergence）。

设计目标（2026-11-21 需求）：
  * 用户只输入一个「游戏路径」，剩下的全部自动完成：
      - 识别目标类型（Mod Engine 2 原版 / Mod Engine 3 的 Convergence）
      - 把 mod 文件装到正确位置（不再要求把 exe 放进 Game 目录）
      - 自动导出存档角色并写好 profiles=
      - 自动改好加载器配置（config_eldenring.toml / *.me3），全部带备份
  * 可卸载：恢复备份 + 删掉装进去的目录。

两类目标：

  1) me2 —— Steam 正版游戏目录（含 eldenring.exe）
       <Game>\\mods\\ER-Echo\\...             mod 本体 + ESD（赐福菜单必需）
       <Game>\\config-er-echo.toml            自带的 ME2 配置
       <Game>\\config_eldenring.toml          自动追加 external_dlls / mod_loader（备份）

  2) me3 —— Convergence 3.x 目录（含 me3\\Windows\\me3.exe、mod\\regulation.bin）
       <Conv>\\er-echo\\...                   mod 本体 + ini + profiles
       <Conv>\\me3\\convergence.me3           自动追加 [[natives]]（备份）
       （Convergence 的 talk ESD 会覆盖 m00_00_00_00，本工具默认**不动它**：
         运行时 EzState 注入只需要 ESD 被挂载，Convergence 自己就挂载了。）

命令行：
    er_echo_setup.py --detect  [PATH]          列出检测结果
    er_echo_setup.py --install PATH [--save S] [--force-kind me2|me3] [--loader auto|me2|me3] [--me3 PATH]
    er_echo_setup.py --uninstall PATH
    er_echo_setup.py --launch [PATH] [--launch-admin] [--dry-run] [--me3 PATH]
                                               一键启动（原版 ME2/me3、Convergence me3）
    er_echo_setup.py --selftest OUT            检测 + 报告 payload 是否完整
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field

_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

KIND_ME2 = "me2"
KIND_ME3 = "me3"
KIND_UNKNOWN = "unknown"

TARGET_EDITIONS = {KIND_ME2: "vanilla", KIND_ME3: "convergence"}

KIND_LABEL = {
    KIND_ME2: "Mod Engine 2 (原版 / vanilla)",
    KIND_ME3: "Mod Engine 3 (Convergence 3.x)",
    KIND_UNKNOWN: "未识别",
}
KIND_LABEL_EN = {
    KIND_ME2: "Mod Engine 2 (vanilla)",
    KIND_ME3: "me3 (Convergence 3.x)",
    KIND_UNKNOWN: "Unrecognised",
}

#: 安装器界面语言（`zh` / `en`）。GUI 启动和切换语言时调用；setup_core 自己产出的
#: 日志、状态、错误都跟着切，避免英文界面里冒出中文。CLI 默认中文。
_UI_LANG = "zh"


def set_ui_lang(lang: str) -> None:
    global _UI_LANG
    _UI_LANG = "en" if str(lang or "").lower().startswith("en") else "zh"


def ui_lang() -> str:
    return _UI_LANG


def tr(zh: str, en: str) -> str:
    """按当前界面语言二选一（日志 / 状态 / 错误用）。"""
    return en if _UI_LANG == "en" else zh


def mod_name() -> str:
    return tr("艾尔登回响", "ER Echo")


def kind_label(kind: str) -> str:
    return (KIND_LABEL_EN if _UI_LANG == "en" else KIND_LABEL).get(kind, kind)

#: 官方发布页 / 文档（安装器只跳转，不打包、不再分发这些第三方加载器）
URL_ME2_RELEASES = "https://github.com/soulsmods/ModEngine2/releases"
URL_ME3_RELEASES = "https://github.com/garyttierney/me3/releases"
URL_ME3_DOCS = "https://github.com/garyttierney/me3"
URL_ME3_PROFILES = ("https://github.com/garyttierney/me3/blob/main/"
                    "docs/user-guide/creating-mod-profiles.md")
URL_CONVERGENCE = "https://www.nexusmods.com/eldenring/mods/3419"

ME2_PLUGIN_DIR = pathlib.Path("mods") / "ER-Echo"
ME3_PLUGIN_DIR = pathlib.Path("er-echo")

#: 安装器在插件目录里记录「这次用哪个加载器 + me3.exe 在哪」，启动时照着走
LOADER_MARKER = "er_echo_loader.json"
#: 原版 + me3 时写在游戏根目录的 me3 profile（相对路径）
ME3_VANILLA_PROFILE = "er-echo.me3"

#: 会被写进配置、文件头部注释里出现的标记，用来判断「是否已经装过 / 改过」
MARKER = "er-echo"


# ---------------------------------------------------------------- payload

AGENT_FILES = (
    "bridge/agent_cli.py", "bridge/agent_contract.py", "bridge/agent_local.py",
    "bridge/agent_mcp.py", "bridge/agent_server.py", "bridge/agent_state.py",
    "agent/__init__.py", "agent/__main__.py", "agent/host.py", "agent/role.py", "agent/stdio.py",
    "agent/utility_role.py",
    "agent/skills/er-echo-role/SKILL.md", "tools/agent_setup.py",
    "tools/voice_name.py", "tools/voice_session.py", "tools/voice_game.py", "tools/voice_check.py", "docs/voice/setup.md",
    "docs/agent/v1.schema.json", "docs/agent/start.md",
    "voice_contract.py", "echo_voice.py", "agent/voice_host.py",
    "voice/__init__.py", "harness/__init__.py", "harness/_acp.py",
    "harness/_launch.py", "docs/voice/start.md",
    "voice/capture.py", "voice/asr.py", "voice/live.py", "docs/voice/input.json",
    "agent/voice_context.py", "agent/voice_semantics.py", "agent/voice_tactics.py", "agent/voice_formation.py",
    "agent/voice_scout.py", "voice/context.py",
    "agent/voice_feedback.py", "harness/speech.py", "voice/presentation.py",
    "voice/subtitles.py", "voice/playback.py", "voice/render.py", "voice/echo.py",
    "voice/echo_gate.py", "voice/action_log.py", "voice/player.py", "voice/sensevoice.py",
    "echo_session.py", "agent/voice_social.py", "agent/voice_practice.py", "agent/voice_transcript.py",
    "harness/console.py", "harness/demo_console.py",
    "voice_store.py", "agent/voice_pacts.py", "harness/experience.py", "docs/voice/v4.md",
)
AGENT_PRIVATE_FILES = {"game.key", "endpoint.json"}


def voice_payload_files(payload):
    """An opt-in SenseVoice bundle must contain the launchers and native runtime."""
    shared = payload / "shared"
    launchers = ("Voice-PTT-Test.cmd", "Voice-PTT-Game.cmd", "Voice-Role-Test.cmd")
    if not any((shared / path).exists() for path in (*launchers, "voice_runtime")):
        return ()
    return (*launchers, "voice_runtime/model/model.int8.onnx", "voice_runtime/model/tokens.txt",
            "voice_runtime/python/python.exe", "voice_runtime/python/python311.dll",
            "voice_runtime/python/python311.zip", "voice_runtime/python/python311._pth",
            "voice_runtime/python/LICENSE.txt", "voice_runtime/python/_ctypes.pyd",
            "voice_runtime/python/sqlite3.dll",
            "voice_runtime/deps/numpy/_core/_multiarray_umath.cp311-win_amd64.pyd",
            "voice_runtime/deps/sherpa_onnx/lib/onnxruntime.dll",
            "voice_runtime/deps/sherpa_onnx/lib/_sherpa_onnx.cp311-win_amd64.pyd",
            "voice_runtime/THIRD-PARTY-NOTICES.txt")


def payload_dir() -> pathlib.Path:
    """返回随 exe 一起发布的 payload 目录（不依赖游戏目录）。"""
    cands: list[pathlib.Path] = []
    mei = getattr(sys, "_MEIPASS", None)
    if mei:
        cands.append(pathlib.Path(mei) / "payload")
    if getattr(sys, "frozen", False):
        exe_dir = pathlib.Path(sys.executable).resolve().parent
        cands += [exe_dir / "payload", exe_dir / "_internal" / "payload"]
    elif _HERE.parent.name == "shared" and _HERE.parents[1].name == "payload":
        # The release's Python agent runs directly from payload/shared/tools.
        cands.append(_HERE.parents[1])
    # 源码树里跑：er-echo/build/payload（由 tools/package_payload.ps1 生成）
    cands.append(_HERE.parent / "build" / "payload")
    for c in cands:
        if c.is_dir():
            return c
    raise SystemExit(
        tr("找不到 payload 目录（安装包不完整）。找过：\n  ",
           "Payload folder not found (incomplete installer). Looked in:\n  ")
        + "\n  ".join(str(c) for c in cands))


# ---------------------------------------------------------------- target

@dataclass
class Target:
    kind: str
    root: pathlib.Path                 # 游戏根目录（me2）或 Convergence 根目录（me3）
    game_dir: pathlib.Path | None = None
    me3: pathlib.Path | None = None
    profiles: list[pathlib.Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    archive: pathlib.Path | None = None
    edition_id: str | None = None
    keep_profiles: bool = False

    @property
    def edition(self) -> str:
        return self.edition_id or TARGET_EDITIONS[self.kind]

    @property
    def plugin_dir(self) -> pathlib.Path:
        return self.root / (ME2_PLUGIN_DIR if self.kind == KIND_ME2 else ME3_PLUGIN_DIR)

    @property
    def ini_path(self) -> pathlib.Path:
        return self.plugin_dir / "er_echo.ini"

    def describe(self) -> str:
        if self.kind == KIND_ME2:
            s = tr(f"Mod Engine 2 · 游戏目录 {self.root}",
                   f"Mod Engine 2 · game folder {self.root}")
        elif self.kind == KIND_ME3:
            s = tr(f"Mod Engine 3 · Convergence {self.root}",
                   f"me3 · Convergence {self.root}")
        else:
            return tr("未识别：这里既不是游戏目录，也不是 Convergence 目录",
                      "Unrecognised: neither a game folder nor a Convergence folder")
        if self.notes:
            s += "\n  " + "\n  ".join(self.notes)
        return s


# ---------------------------------------------------------------- 检测

def _reg_paths() -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    try:
        import winreg
    except ImportError:
        return out
    keys = [
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    ]
    for hive, sub, name in keys:
        try:
            with winreg.OpenKey(hive, sub) as k:
                v = winreg.QueryValueEx(k, name)[0]
            p = pathlib.Path(str(v))
            if p.is_dir():
                out.append(p)
        except OSError:
            continue
    return out


def steam_libraries() -> list[pathlib.Path]:
    """Steam 库根目录（含 steamapps 的目录）。"""
    libs: list[pathlib.Path] = []
    for steam in _reg_paths():
        libs.append(steam)
        vdf = steam / "steamapps" / "libraryfolders.vdf"
        if not vdf.is_file():
            continue
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in re.finditer(r'"path"\s+"([^"]+)"', text):
            p = pathlib.Path(m.group(1).replace("\\\\", "\\"))
            if p.is_dir():
                libs.append(p)
    seen: set[str] = set()
    uniq: list[pathlib.Path] = []
    for p in libs:
        k = str(p).lower()
        if k in seen:
            continue
        seen.add(k)
        uniq.append(p)
    return uniq


def find_game_dirs() -> list[pathlib.Path]:
    """所有已安装的 ELDEN RING Game 目录。"""
    out: list[pathlib.Path] = []
    for lib in steam_libraries():
        g = lib / "steamapps" / "common" / "ELDEN RING" / "Game"
        if (g / "eldenring.exe").is_file():
            out.append(g)
    return out


def me3_exe(root: pathlib.Path) -> pathlib.Path | None:
    for cand in (root / "me3" / "Windows" / "me3.exe", root / "me3" / "me3.exe"):
        if cand.is_file():
            return cand
    return None


_ME3_REGISTRY_CACHE: dict = {"at": 0.0, "dirs": []}


def _me3_registry_install_dirs() -> list[pathlib.Path]:
    """从「卸载」注册表项找 me3 的 InstallLocation（官方 installer 会写）。"""
    now = time.time()
    if now - _ME3_REGISTRY_CACHE["at"] < 3.0:
        return list(_ME3_REGISTRY_CACHE["dirs"])
    out: list[pathlib.Path] = []
    try:
        import winreg
    except ImportError:
        return out
    roots = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, sub in roots:
        try:
            with winreg.OpenKey(hive, sub) as key:
                count = winreg.QueryInfoKey(key)[0]
                for i in range(count):
                    try:
                        child = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, child) as k:
                            try:
                                display = str(winreg.QueryValueEx(k, "DisplayName")[0])
                            except OSError:
                                continue
                            low = display.lower()
                            if "me3" not in low and "mod engine 3" not in low:
                                continue
                            try:
                                loc = str(winreg.QueryValueEx(k, "InstallLocation")[0]).strip()
                            except OSError:
                                continue
                            if loc:
                                out.append(pathlib.Path(loc))
                    except OSError:
                        continue
        except OSError:
            continue
    _ME3_REGISTRY_CACHE["at"] = now
    _ME3_REGISTRY_CACHE["dirs"] = list(out)
    return out


def _registry_path_dirs() -> list[str]:
    """用户/机器 PATH。当前进程可能是在 me3 安装前启动的，进程 PATH 是旧的。"""
    out: list[str] = []
    try:
        import winreg
    except ImportError:
        return out
    for hive, sub, name in (
        (winreg.HKEY_CURRENT_USER, r"Environment", "Path"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment", "Path"),
    ):
        try:
            with winreg.OpenKey(hive, sub) as k:
                value = str(winreg.QueryValueEx(k, name)[0])
        except OSError:
            continue
        out += [p for p in value.split(";") if p.strip()]
    return out


def _find_filename_in_dirs(dirs: list[str], filename: str) -> pathlib.Path | None:
    seen: set[str] = set()
    for raw in dirs:
        raw = os.path.expandvars(raw.strip().strip('"'))
        if not raw or raw.lower() in seen:
            continue
        seen.add(raw.lower())
        for cand in (pathlib.Path(raw) / filename,
                     pathlib.Path(raw) / (filename + ".exe")):
            try:
                if cand.is_file():
                    return cand
            except OSError:
                continue
    return None


def find_me3_exe(root: pathlib.Path | None = None,
                 explicit: str | pathlib.Path | None = None) -> pathlib.Path | None:
    """me3.exe 可能在哪：显式路径 / ME3_PATH / 目标目录 / PATH / 注册表安装目录。"""
    cands: list[pathlib.Path] = []

    def add_candidate(value: str | pathlib.Path | None) -> None:
        if value is None:
            return
        p = pathlib.Path(str(value).strip().strip('"'))
        cands.append(p)
        # 允许用户选安装目录而不是 exe
        if p.is_dir():
            cands.extend([p / "bin" / "me3.exe", p / "me3.exe"])

    add_candidate(explicit)
    add_candidate(os.environ.get("ME3_PATH"))
    if root is not None:
        cands += [root / "me3" / "Windows" / "me3.exe",
                  root / "me3" / "me3.exe",
                  root / "me3.exe",
                  root / "bin" / "me3.exe"]
    try:
        which = shutil.which("me3") or shutil.which("me3.exe")
    except OSError:
        which = None
    if which:
        cands.append(pathlib.Path(which))
    for install_dir in _me3_registry_install_dirs():
        cands += [install_dir / "bin" / "me3.exe", install_dir / "me3.exe"]
    for env in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = os.environ.get(env)
        if not base:
            continue
        cands += [pathlib.Path(base) / "Programs" / "me3" / "bin" / "me3.exe",
                  pathlib.Path(base) / "Programs" / "me3" / "me3.exe",
                  pathlib.Path(base) / "me3" / "bin" / "me3.exe",
                  pathlib.Path(base) / "me3" / "me3.exe"]
    # 旧进程 PATH 里没有新装的 me3 时，补查用户/机器注册表 PATH
    from_path = _find_filename_in_dirs(
        list(os.environ.get("PATH", "").split(os.pathsep)) + _registry_path_dirs(), "me3.exe")
    if from_path is not None:
        cands.append(from_path)
    portable = portable_me3_dir()
    if all((portable / path).is_file() for path in PORTABLE_ME3_FILES):
        cands.append(portable / "bin" / "me3.exe")

    seen: set[str] = set()
    for cand in cands:
        key = str(cand).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


PORTABLE_ME3_VERSION = "v0.13.0"
PORTABLE_ME3_URL = ("https://github.com/garyttierney/me3/releases/download/"
                    f"{PORTABLE_ME3_VERSION}/me3-windows-amd64.zip")
PORTABLE_ME3_SHA256 = "a8b693c574106f20532ab1e8b58b2452f37370679b938a884fe75f87f9b68c2b"
PORTABLE_ME3_FILES = ("LICENSE-APACHE", "LICENSE-MIT", "bin/me3_mod_host.dll",
                      "bin/me3-launcher.exe", "bin/me3.exe")


def portable_me3_dir() -> pathlib.Path:
    base = pathlib.Path(os.environ.get("LOCALAPPDATA") or pathlib.Path.home())
    return base / "ER-Echo" / "loaders" / f"me3-{PORTABLE_ME3_VERSION}"


def install_portable_me3(log) -> pathlib.Path:
    target = portable_me3_dir()
    target.mkdir(parents=True, exist_ok=True)
    if not all((target / path).is_file() for path in PORTABLE_ME3_FILES):
        log(tr("正在下载官方便携版 me3…", "Downloading the official portable me3…"))
        try:
            request = urllib.request.Request(PORTABLE_ME3_URL, headers={"User-Agent": "ER-Echo-Setup"})
            with urllib.request.urlopen(request, timeout=25) as response:
                content = response.read(10_000_000)
            if hashlib.sha256(content).hexdigest() != PORTABLE_ME3_SHA256:
                raise ValueError(tr("me3 下载校验失败。", "The me3 download failed verification."))
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                for path in PORTABLE_ME3_FILES:
                    destination = target / path
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
                        temporary = pathlib.Path(stream.name)
                        try:
                            stream.write(archive.read(path))
                            stream.close()
                            temporary.replace(destination)
                        finally:
                            temporary.unlink(missing_ok=True)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            raise ValueError(tr(f"无法配置 me3，请重试或在高级设置中选择本地加载器。\n{exc}",
                                f"Could not set up me3. Retry or select a local loader in Advanced settings.\n{exc}")) from exc
    return target / "bin" / "me3.exe"


def _conv_root_of(p: pathlib.Path) -> pathlib.Path | None:
    """p 本身或其 1~2 层子目录是不是 Convergence 根目录。"""
    if me3_exe(p) and (p / "mod").is_dir():
        return p
    try:
        kids = list(p.iterdir())
    except OSError:
        return None
    for kid in kids:
        if kid.is_dir() and me3_exe(kid) and (kid / "mod").is_dir():
            return kid
        if kid.is_dir():
            for gk in kid.iterdir() if _safe_list(kid) else []:
                if gk.is_dir() and me3_exe(gk) and (gk / "mod").is_dir():
                    return gk
    return None


def _safe_list(p: pathlib.Path) -> bool:
    try:
        next(p.iterdir(), None)
        return True
    except OSError:
        return False


def find_convergence_dirs(extra_roots: list[pathlib.Path] | None = None) -> list[pathlib.Path]:
    """常见位置里找 Convergence 根目录（me3\\Windows\\me3.exe + mod\\）。"""
    roots: list[pathlib.Path] = list(extra_roots or [])
    # 已记录的安装（ini / 注册表样式的小文件）
    for lib in steam_libraries():
        roots.append(lib / "steamapps" / "common")
    for drive in ("D:", "E:", "F:", "C:"):
        for sub in ("Games", "Game", "Mods", "ELDEN RING"):
            p = pathlib.Path(drive + "\\" + sub)
            if p.is_dir():
                roots.append(p)
    out: list[pathlib.Path] = []
    seen: set[str] = set()
    for r in roots:
        if not r.is_dir():
            continue
        found = _conv_root_of(r)
        if found is not None:
            k = str(found).lower()
            if k not in seen:
                seen.add(k)
                out.append(found)
    return out


def me3_profiles(conv: pathlib.Path) -> list[pathlib.Path]:
    d = conv / "me3"
    if not d.is_dir():
        return []
    return sorted([p for p in d.glob("*.me3") if p.is_file()])


def probe(path: str | pathlib.Path) -> Target:
    """把一个用户输入的路径分类成 me2 / me3 目标。"""
    raw = pathlib.Path(str(path).strip().strip('"')).expanduser()
    notes: list[str] = []
    if not raw.exists():
        return Target(KIND_UNKNOWN, raw, notes=[
            tr("路径不存在", "Path does not exist")])

    if (raw / "eldenring.exe").is_file():
        kind = KIND_ME2
        game = raw
        if not (raw / "modengine2_launcher.exe").is_file():
            notes.append(tr("没找到 modengine2_launcher.exe：需要先装 Mod Engine 2",
                    "modengine2_launcher.exe not found: install Mod Engine 2 first"))
        if (raw / "me3").is_dir():
            notes.append(tr("这个目录里也有 me3\\，是不是想装到 Convergence？",
                    "This folder also has me3\\. Install into Convergence instead?"))
        return Target(kind, game, game_dir=game, notes=notes)

    conv = _conv_root_of(raw)
    if conv is not None:
        notes.append(f"me3: {me3_exe(conv)}")
        game = _steam_game_for(conv)
        if game is not None:
            notes.append(tr(f"游戏本体: {game}", f"Game install: {game}"))
        return Target(KIND_ME3, conv, game_dir=game, me3=me3_exe(conv), notes=notes)

    notes.append(tr("看不到 eldenring.exe，也看不到 me3\\Windows\\me3.exe + mod\\",
                    "Neither eldenring.exe nor me3\\Windows\\me3.exe + mod\\ found"))
    return Target(KIND_UNKNOWN, raw, notes=notes)


def _steam_game_for(conv: pathlib.Path) -> pathlib.Path | None:
    games = find_game_dirs()
    return games[0] if games else None


def read_loader_marker(plugin: pathlib.Path) -> dict:
    path = plugin / LOADER_MARKER
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_loader_marker(plugin: pathlib.Path, loader: str,
                        me3_path: pathlib.Path | None = None) -> None:
    plugin.mkdir(parents=True, exist_ok=True)
    data: dict = {"loader": loader}
    if me3_path is not None:
        data["me3_path"] = str(me3_path)
    (plugin / LOADER_MARKER).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def loader_status(path: str | pathlib.Path, loader: str = "auto",
                  me3_path: str | pathlib.Path | None = None) -> dict:
    """目标需要/已有哪些加载器（给安装器做选择、状态和下载引导；只检测，不安装）。

    * 原版（me2）可选 Mod Engine 2 或独立 me3；`preferred` 是当前选择/记录。
    * Convergence（me3）固定用自带 me3；`find_me3_exe` 也会找 PATH / 注册表里的独立 me3。
    """
    t = probe(path)
    out: dict = {
        "kind": t.kind,
        "kind_label": kind_label(t.kind),
        "root": str(t.root),
        "me2": False,
        "me3": False,
        "me3_path": None,
        "mode": None,
        "installed": False,
        "preferred": None,
        "missing": None,
    }
    if t.kind == KIND_UNKNOWN:
        return out

    plugin = t.plugin_dir
    marker = read_loader_marker(plugin)
    out["mode"] = marker.get("loader")
    out["installed"] = (plugin / "er_echo.dll").is_file()
    if t.kind == KIND_ME2:
        out["me2"] = (t.root / "modengine2_launcher.exe").is_file()

    exe = find_me3_exe(t.root, explicit=me3_path or marker.get("me3_path"))
    out["me3"] = exe is not None
    out["me3_path"] = str(exe) if exe is not None else None

    if t.kind == KIND_ME3:
        out["mode"] = "me3"
        out["preferred"] = "me3"
        if not out["me3"]:
            out["missing"] = "me3"
        return out

    want = (loader or "auto").lower()
    if want not in ("auto", "me2", "me3"):
        want = "auto"
    if want == "auto":
        installed_mode = out["mode"] if out["installed"] else None
        if installed_mode == "me3":
            # 按记录走 me3；只有 me3 没了但 ME2 还在时才退回 ME2
            preferred = "me3" if (out["me3"] or not out["me2"]) else "me2"
        elif installed_mode == "me2":
            preferred = "me2" if (out["me2"] or not out["me3"]) else "me3"
        elif out["me2"]:
            preferred = "me2"
        elif out["me3"]:
            preferred = "me3"
        else:
            preferred = "me2"
    else:
        preferred = want
    out["preferred"] = preferred
    if preferred == "me2" and not out["me2"]:
        out["missing"] = "me2"
    if preferred == "me3" and not out["me3"]:
        out["missing"] = "me3"
    return out


# ---------------------------------------------------------------- 存档

# 每个游戏版本声明自己的默认文件名，以及可以覆盖该文件名的启动配置。
# 支持新模组时为它分配独立的版本 ID（也用于档案和装备表）并在此声明规则。
SAVE_FILES = {
    "vanilla": {"er0000.sl2": None},
    "convergence": {
        "er0000.cnv": "me3/convergence.me3",
        "er0000.cnv.co2": "me3/convergence - seamless.me3",
    },
}


def save_names(target: Target | str) -> set[str]:
    edition = target.edition if isinstance(target, Target) else TARGET_EDITIONS[target]
    rules = SAVE_FILES[edition]
    if not isinstance(target, Target):
        return set(rules)
    names = set()
    other_names = {name for key, files in SAVE_FILES.items() if key != edition for name in files}
    for default, profile in rules.items():
        name = default
        if profile is not None and (path := target.root / profile).is_file():
            config = tomllib.loads(path.read_text(encoding="utf-8-sig"))
            name = config.get("savefile", default)
            if (not isinstance(name, str) or not name.strip()
                    or pathlib.PureWindowsPath(name).name != name
                    or name.casefold() in other_names
                    or name.casefold().endswith((".bak", ".tmp", ".vdf"))):
                raise ValueError(tr(f"{path} 的存档文件名与当前游戏版本不匹配。",
                                    f"The save filename in {path} does not match this edition."))
        names.add(name.casefold())
    return names


def matches_save(path: pathlib.Path, names: set[str], *, allow_backup: bool = False) -> bool:
    # Check the resolved name too, so a link cannot disguise another edition's save.
    for candidate in (path, path.resolve()):
        name = candidate.name.casefold()
        if allow_backup:
            name = name.removesuffix(".bak")
        if name not in names:
            return False
    return True


def _check_extra_save(path: pathlib.Path, names: set[str]) -> pathlib.Path:
    if not matches_save(path, names, allow_backup=True):
        raise ValueError(tr(f"存档 {path.name} 与当前游戏版本不匹配。应选：{', '.join(sorted(names))}",
                            f"Save {path.name} does not match this edition. Expected: {', '.join(sorted(names))}"))
    return path.resolve()


def find_saves(target: Target | str, extra: pathlib.Path | None = None) -> list[pathlib.Path]:
    """找出当前版本的所有匹配存档，最近修改的在前。"""
    names = save_names(target)
    base = pathlib.Path(os.environ.get("APPDATA") or pathlib.Path.home()) / "EldenRing"
    folders = [base]
    found = set()
    if extra is not None:
        if extra.is_dir():
            folders.append(extra)
        elif not extra.is_file():
            raise FileNotFoundError(extra)
        else:
            found.add(_check_extra_save(extra, names))
    for folder in folders:
        for path in folder.rglob("*"):
            if path.name.casefold() in names and path.is_file() and matches_save(path, names):
                found.add(path.resolve())
    return sorted(found, key=lambda path: (-path.stat().st_mtime_ns, str(path).casefold()))


def pick_save(kind: Target | str, override: str | None = None) -> tuple[pathlib.Path | None, str]:
    if override:
        path = pathlib.Path(override)
        if not path.exists():
            return None, tr("指定存档不存在", "given save file does not exist")
        if path.is_file():
            return _check_extra_save(path, save_names(kind)), tr("指定存档", "given save file")
        saves = find_saves(kind, path)
    else:
        saves = find_saves(kind)
    if saves:
        return saves[0], tr("当前游戏版本的存档", "save for the selected edition")
    return None, tr("未找到当前游戏版本的存档", "no saves found for the selected edition")


# ---------------------------------------------------------------- 文件操作

def _copy_tree(src: pathlib.Path, dst: pathlib.Path, log) -> None:
    """A locked DLL or missing asset makes an upgrade incomplete."""
    if not src.is_dir():
        raise FileNotFoundError(src)
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.rglob("*"):
        rel = item.relative_to(src)
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(item, target)
        except OSError as exc:
            raise OSError(tr(f"无法写入 {target}，请关闭游戏后重试。{exc}",
                             f"Could not write {target}. Close the game and retry. {exc}")) from exc


def _write_text(path: pathlib.Path, text: str) -> None:
    from profile_archives import atomic_write

    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, text.replace("\r\n", "\n").replace("\n", "\r\n"))


def _backup(path: pathlib.Path, log) -> pathlib.Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bak = path.with_name(path.name + ".bak-er-echo-" + stamp)
    if bak.exists():
        bak = path.with_name(bak.name + f"-{time.time_ns()}")
    shutil.copy2(path, bak)
    log(tr(f"[i] 备份 {path.name} -> {bak.name}",
           f"[i] backup {path.name} -> {bak.name}"))
    return bak


def _latest_backup(path: pathlib.Path) -> pathlib.Path | None:
    cands = sorted(path.parent.glob(path.name + ".bak-er-echo-*"))
    return cands[-1] if cands else None


def _rel(path: pathlib.Path, root: pathlib.Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


# ---------------------------------------------------------------- ini

INI_TEMPLATE = """; ============================================================
; ER Echo —— 由安装器自动生成的配置（DLL 会优先读自己同目录的这份）
; profiles 由安装器/导出工具写入；卸载 = 删掉本目录
; ============================================================

[ipc]
addr=127.0.0.1:7811
token=change-me

; 仅离线单人。先按 docs/agent/start.md 初始化本机 Bridge，重启游戏后生效。
[agent]
enabled=false

[clone]
; 逗号分隔的队友档案。相对路径先从本 ini 所在目录查找，找不到时兼容游戏工作目录。
; Setup 管理的档案使用绝对路径。
profiles={{PROFILES}}
auto_apply=true
apply_stats=true
; 队友使用和玩家一致的伤害修正（摘掉灵体 296000/20297000 削弱）
player_damage=true
; 玩家升级时队友跟随升级，并写回 profile JSON
auto_level=true

[combat]
; 赐福菜单里也可以开关；这里只是第一次安装的默认值
friendly_fire=false
; 友伤倍率：0.2 = 只有 20% 伤害（菜单打开友伤后生效）
friendly_fire_rate=0.2

[gift]
; 丢装备给队友：置物包里「放置」（或丢弃）武器/防具/护符 → 离玩家最近的在场队友换上它，
; 并写回该队友的 profile JSON。每次放置只触发一次；地上的东西不动，随时可以捡回来。
; 判定依据是「背包里少了这件装备」：存仓库、铁匠强化、箭矢消耗都已排除；
; 但「丢弃」和「出售给商人」同样会让背包变少，也会触发。
gift=true
; 队友离玩家超过这个距离就不给（米）
gift_max_distance=40
; false = 只改内存里的档案，不写回 profile 文件
gift_write_profile=true
; 严格模式：true = 只有地面真的生成了这件物品的实体才算（丢弃/出售不触发，默认）；
; false = 背包里少了就算（丢弃/出售也会给队友）
gift_ground_check=true
gift_animation=60071

[summon]
; 保留三个离群野狼载体，运行时用未配置角色的备用行补至 10 个。
buddy_rows=23200000,23200001,23200002
buddy_npc=100000010
buddy_think=100000010
buddy_init=26050
buddy_follow=0
buddy_copy_from=20700001
summon_anywhere=true
stone_range=9999
no_spirit_glow=true
glow_speffects=295000,295200,295190
multi_summon=true
summon_events=true

[tuning]
follow_distance=35.0
auto_recall=false
lost_resummon=true
lost_distance=150
lost_seconds=15

[ai]
infinite_fp=true
think_row=100000010
behavior_row=0
npc_row=0
; 10 个号位中相同的 AI 预设共用一行，旧版默认的三行配置会自动补齐。
teammate_think_rows=100000020,100000030,100000040,100000050,100000060
menu_stop=true
reduce_avoidance=true
gesture_sync=true
autonomy=true
auto_loot=true

[debug]
safe_mode=false
auto_status=true

[ui]
nested_menu=true

[i18n]
; 菜单文案语言（只影响 mod 自己注入的那几行，不影响游戏原版文本）
;   game   = 跟随游戏文本语言（默认/推荐：自动读 Steam 的 per-game 语言）
;   auto   = 跟随 Windows 显示语言
;   zh-CN / zh-TW / en / ja，或任意自定义代码（配合 er_echo_i18n.ini）
language=game
"""


def _set_profiles(text: str, value: str) -> str:
    """只改 `profiles=` 一行（没有 [clone] 段就补一行），其余手改项原样保留。"""
    if re.search(r"(?m)^\s*profiles\s*=", text):
        # 用 lambda 当替换：Windows 路径里的反斜杠不能被当成转义
        return re.sub(r"(?m)^\s*profiles\s*=.*$", lambda _m: "profiles=" + value,
                      text, count=1)
    if "[clone]" in text:
        return text.replace("[clone]\n", "[clone]\nprofiles=" + value + "\n", 1)
    return text.rstrip() + "\n\n[clone]\nprofiles=" + value + "\n"


#: 安装器/CLI 里可选的菜单语言代码（DLL 认的值；显示名在 GUI 的 STRINGS 里）。
MENU_LANGUAGES: tuple[str, ...] = ("game", "auto", "zh-CN", "zh-TW", "en", "ja")
#: 没传/写坏时的菜单语言
DEFAULT_MENU_LANGUAGE = "game"


def normalize_menu_language(value: str | None) -> str:
    """把 `game` / `auto` / `zh_CN` / `CHS` 之类归一成安装器认识的值。"""
    raw = (value or "").strip()
    if not raw:
        return DEFAULT_MENU_LANGUAGE
    low = raw.lower().replace("_", "-")
    if low in ("game", "steam", "follow", "follow-game"):
        return "game"
    if low == "auto":
        return "auto"
    aliases = {
        "zh": "zh-CN", "cn": "zh-CN", "chs": "zh-CN", "zh-cn": "zh-CN",
        "zh-hans": "zh-CN", "zh-sg": "zh-CN",
        "tw": "zh-TW", "cht": "zh-TW", "zh-tw": "zh-TW", "zh-hk": "zh-TW",
        "zh-mo": "zh-TW", "zh-hant": "zh-TW",
        "en": "en", "en-us": "en", "en-gb": "en",
        "ja": "ja", "jp": "ja", "ja-jp": "ja",
    }
    if low in aliases:
        return aliases[low]
    # 其他语言代码原样保留（配合 er_echo_i18n.ini 新增语言）
    if re.fullmatch(r"[A-Za-z0-9-]{1,12}", raw):
        return raw
    return DEFAULT_MENU_LANGUAGE


def set_language(text: str, language: str) -> str:
    """把 ini 的 `[i18n] language=` 改成 `language`，其余行原样保留。"""
    value = normalize_menu_language(language)
    if re.search(r"(?m)^\s*language\s*=", text, re.IGNORECASE):
        return re.sub(r"(?m)^\s*language\s*=.*$",
                      lambda _m: "language=" + value, text, count=1,
                      flags=re.IGNORECASE)
    if re.search(r"(?m)^\s*\[i18n\]\s*$", text, re.IGNORECASE):
        return re.sub(r"(?m)^(\s*\[i18n\]\s*)$",
                      lambda m: m.group(1) + "\nlanguage=" + value, text, count=1,
                      flags=re.IGNORECASE)
    return text.rstrip() + "\n\n[i18n]\nlanguage=" + value + "\n"


def parse_ini_language(text: str) -> str | None:
    """读 ini 里的 `language=`（只认第一处；注释行不算）。"""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith((";", "#", "[")):
            continue
        m = re.match(r"language\s*=\s*(.+)$", line, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return None


def ini_language(ini: pathlib.Path) -> str | None:
    """读某个 er_echo.ini 实际写的菜单语言；文件不在/读不了就 None。"""
    try:
        text = pathlib.Path(ini).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return parse_ini_language(text)


def apply_ini_language(ini: pathlib.Path, language: str, log=print) -> bool:
    """只改现有 ini 的 `[i18n] language=`（改前备份）；返回是否真的改了。"""
    ini = pathlib.Path(ini)
    if not ini.is_file():
        return False
    text = ini.read_text(encoding="utf-8", errors="replace")
    new = set_language(text, language)
    if new == text:
        log(tr(f"[i] {ini}: language={normalize_menu_language(language)} 已经是这个值",
               f"[i] {ini}: language is already {normalize_menu_language(language)}"))
        return False
    try:
        _backup(ini, log)
        _write_text(ini, new)
    except OSError:
        # 文件被标成只读（Steam 校验/搬过目录）时清掉只读再试一次；
        # 目录本身没权限的话这里还会再抛，由调用方（GUI）给管理员入口。
        os.chmod(ini, 0o666)
        _backup(ini, log)
        _write_text(ini, new)
    log(tr(f"[ok] {ini}: [i18n] language={normalize_menu_language(language)}（重启游戏后生效）",
               f"[ok] {ini}: [i18n] language={normalize_menu_language(language)} "
               f"(restart the game to apply)"))
    return True


def write_ini(ini: pathlib.Path, profiles: list[pathlib.Path], log,
              legacy: pathlib.Path | None = None,
              language: str | None = None,
              archive_roster: pathlib.Path | None = None,
              clear_archive: bool = False) -> None:
    value = ",".join(str(p.resolve()) for p in profiles) if profiles else ""
    if ini.is_file():
        text = ini.read_text(encoding="utf-8", errors="replace")
    elif legacy is not None and legacy.is_file():
        # 第一次装成插件布局（mods\ER-Echo\）：旧版平铺在游戏根目录的 er_echo.ini
        # 里可能有玩家手改过的 [i18n] language / [ui] nested_menu 等。整份沿用再
        # 只改 profiles，否则会一律回落到模板默认（language=game），中文菜单会
        # 在换布局后悄悄变英文（2026-11-22 实测）。
        text = legacy.read_text(encoding="utf-8", errors="replace")
        log(tr(f"[i] 沿用旧配置 {legacy}（保留 [i18n] language 等手改项）",
               f"[i] reusing old config {legacy} (keeps [i18n] language and other hand edits)"))
    else:
        text = INI_TEMPLATE.replace("{{PROFILES}}", value)
    text = _set_profiles(text, value)
    if clear_archive or archive_roster is not None:
        text = re.sub(r"(?m)^[ \t]*archive_roster[ \t]*=.*\n?", "", text)
    if archive_roster is not None:
        if any("," in str(path) for path in profiles):
            raise ValueError(tr("档案路径不能含有逗号。", "Archive paths cannot contain commas."))
        setting = "archive_roster=" + str(archive_roster.resolve())
        text, count = re.subn(r"(?m)^(\[clone\])[ \t]*$", lambda m:
                              m[1] + "\n" + setting, text, count=1)
        if not count:
            text = text.rstrip() + "\n\n[clone]\n" + setting + "\n"
    # 语言：显式传了就以传进来的为准（安装器 GUI 的「游戏内菜单语言」），
    # 没传就保留 ini 里原来的值（沿用旧配置时尤其重要）。
    if language is not None:
        text = set_language(text, language)
    if archive_roster is None and not clear_archive:
        _write_text(ini, text)
    else:
        from profile_archives import atomic_write
        ini.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(ini, text)
    log(tr(f"[ok] 写入 {ini}：profiles={value or '(空)'}",
               f"[ok] wrote {ini}: profiles={value or '(empty)'}"))
    log(tr(f"[i] 菜单语言：{ini_language(ini) or '(默认)'}",
               f"[i] menu language: {ini_language(ini) or '(default)'}"))


# ---------------------------------------------------------------- ME2

ME2_CONFIG = """# ============================================================
# ER Echo - 自带的 Mod Engine 2 配置（可插拔，不改 config_eldenring.toml 也能用）
# 用法：双击 mods\\ER-Echo\\launch-er-echo.bat
# 卸载：删掉 mods\\ER-Echo\\ 和本文件。
# ============================================================
[modengine]
debug = false
external_dlls = ["mods/ER-Echo/er_echo.dll"]

[extension.mod_loader]
enabled = true
loose_params = false
mods = [ { enabled = true, name = "er-echo", path = "mods/ER-Echo/mod" } ]
"""

#: 原版 + me3 配置在游戏根目录，引用的路径以此文件为基准。
_ME3_MARKER = "# --- ER Echo (added by installer) ---\n"
_VANILLA_HEADER = """profileVersion = "v1"

[[supports]]
game = "eldenring"
"""
_VANILLA_AI = """[[package]]
id = "er-echo"
path = "./mods/ER-Echo/mod"
"""
_VANILLA_NATIVE = """[[natives]]
path = "./mods/ER-Echo/er_echo.dll"
"""
_OLD_VANILLA_MARKER = "# --- ER Echo (added by installer: vanilla + me3) ---\n"
_OLD_VANILLA_PROFILE = (_VANILLA_HEADER + "\n" + _VANILLA_AI + "\n" +
                        _OLD_VANILLA_MARKER + _VANILLA_NATIVE)
ME3_VANILLA_PROFILE_TEXT = (_VANILLA_HEADER + "\n" + _ME3_MARKER + _VANILLA_AI + "\n" +
                            _ME3_MARKER + _VANILLA_NATIVE)


_ME2_DLL = "mods/ER-Echo/er_echo.dll"
_ME2_ASSETS = "mods/ER-Echo/mod"
_ME2_PACKAGE = f'{{ enabled = true, name = "er-echo", path = "{_ME2_ASSETS}" }}'


def _me2_prepend(text: str, section: str, key: str, value: str) -> str:
    """Insert inside the existing array so comments and trailing commas survive."""
    header = re.search(r"(?m)^[ \t]*\[" + re.escape(section) + r"\][ \t]*(?:#.*)?$", text)
    if header is None:
        text = text.rstrip() + f"\n\n[{section}]\n"
        if section == "extension.mod_loader":
            text += "enabled = true\nloose_params = false\n"
        return text + f"{key} = [{value}]\n"
    end = re.search(r"(?m)^[ \t]*\[", text[header.end():])
    body_end = header.end() + end.start() if end else len(text)
    array = re.search(r"(?m)^[ \t]*" + re.escape(key) + r"\s*=\s*\[",
                      text[header.end():body_end])
    if array:
        pos = header.end() + array.end()
        return text[:pos] + value + ", " + text[pos:]
    pos = header.end()
    return text[:pos] + f"\n{key} = [{value}]" + text[pos:]


def _me2_entries(config: dict) -> tuple[list[str], dict, list[dict]]:
    engine = config.get("modengine", {})
    extension = config.get("extension", {})
    loader = extension.get("mod_loader", {}) if isinstance(extension, dict) else None
    if not isinstance(engine, dict) or not isinstance(loader, dict):
        raise ValueError(tr("请检查 ME2 的 modengine 和 mod_loader 配置节。",
                            "Check the ME2 modengine and mod_loader tables."))
    natives = engine.get("external_dlls", [])
    packages = loader.get("mods", [])
    if (not isinstance(natives, list) or any(not isinstance(p, str) for p in natives)
            or not isinstance(packages, list) or any(not isinstance(p, dict) for p in packages)):
        raise ValueError(tr("ME2 的 external_dlls 和 mods 必须是数组。", "Check the ME2 external_dlls and mods arrays."))
    return natives, loader, packages


def _patch_config_eldenring(text: str, root: pathlib.Path | None = None) -> tuple[str, list[str]]:
    """Add the Echo DLL and assets together without enabling disabled mods."""
    text = text.lstrip("\ufeff")
    folder = root or pathlib.Path()
    natives, loader, packages = _me2_entries(tomllib.loads(text))

    def same(path: str, relative: str) -> bool:
        return (folder / path.replace("\\", "/")).resolve() == (folder / relative).resolve()

    changes = []
    echo = [p for p in natives if pathlib.PureWindowsPath(p).name.lower() == "er_echo.dll"]
    if echo and (len(echo) != 1 or not same(echo[0], _ME2_DLL)):
        raise ValueError(tr("ME2 已配置另一份 er_echo.dll，请勿同时加载两份。",
                            "ME2 already references a different or duplicate er_echo.dll."))
    if not echo:
        text = _me2_prepend(text, "modengine", "external_dlls", json.dumps(_ME2_DLL))
        changes.append("modengine.external_dlls += ER Echo")
    assets = [p for p in packages if same(str(p.get("path", "")), _ME2_ASSETS)]
    if (not loader.get("enabled", True) or len(assets) > 1 or any(not p.get("enabled", True) for p in assets)
            or any(p.get("name") == "er-echo" and p not in assets for p in packages)):
        raise ValueError(tr("ME2 已禁用模组资源或 er-echo 路径冲突，请检查 mod_loader。",
                            "Check mod_loader for a disabled or conflicting er-echo package."))
    if not assets:
        text = _me2_prepend(text, "extension.mod_loader", "mods", _ME2_PACKAGE)
        changes.append("extension.mod_loader.mods += ER Echo")
    tomllib.loads(text)
    return text, changes


def _remove_me2_entries(text: str) -> str:
    """Recognise only the literal entries Setup writes, preserving later user edits."""
    natives, _, packages = _me2_entries(tomllib.loads(text))
    for name, items, value, literal in (
            ("external_dlls", natives, _ME2_DLL, json.dumps(_ME2_DLL)),
            ("mods", packages, tomllib.loads("entry=" + _ME2_PACKAGE)["entry"], _ME2_PACKAGE)):
        if value not in items:
            continue
        # Try each exact token. A parsed comparison prevents changing comments,
        # another table, or a similarly named mod. TOML permits a trailing comma.
        for match in re.finditer(re.escape(literal) + r"(?:[ \t]*,[ \t]*)?", text):
            cleaned = text[:match.start()] + text[match.end():]
            try:
                parsed = tomllib.loads(cleaned)
            except ValueError:
                continue
            expected = tomllib.loads(text)
            entries = (expected["modengine"][name] if name == "external_dlls"
                       else expected["extension"]["mod_loader"][name])
            entries.remove(value)
            if parsed == expected:
                text = cleaned
                break
    return text


def install_me2(t: Target, save: pathlib.Path | None, payload: pathlib.Path, log,
                language: str = DEFAULT_MENU_LANGUAGE) -> dict:
    game = t.root
    plugin = game / ME2_PLUGIN_DIR
    result: dict = {"kind": KIND_ME2, "loader": "me2", "root": str(game),
                    "plugin": str(plugin), "changes": []}

    cfg = game / "config-er-echo.toml"
    src = payload / "me2" / cfg.name
    if cfg.is_file():
        dedicated, edits = _patch_config_eldenring(cfg.read_text(encoding="utf-8-sig"), game)
    else:
        dedicated = src.read_text(encoding="utf-8-sig") if src.is_file() else ME2_CONFIG
        edits = [cfg.name]
    log(tr(f"[..] 安装到 {plugin}（加载器：Mod Engine 2）",
               f"[..] installing to {plugin} (loader: Mod Engine 2)"))
    _copy_tree(payload / "shared", plugin, log)
    _copy_tree(payload / "me2" / "plugin", plugin, log)
    write_loader_marker(plugin, "me2")
    result["changes"].append(tr(f"拷贝 payload -> {plugin}",
                                        f"copied payload -> {plugin}"))

    # 自带 ME2 配置（不动 config_eldenring.toml 也能启动）
    if edits:
        if cfg.is_file():
            _backup(cfg, log)
        _write_text(cfg, dedicated)
        result["changes"].append(tr("写出 config-er-echo.toml",
                                        "wrote config-er-echo.toml"))

    main = game / "config_eldenring.toml"
    if main.is_file():
        try:
            new, changes = _patch_config_eldenring(main.read_text(encoding="utf-8-sig"), game)
        except ValueError as exc:
            log(tr(f"[!] 已保留 {main.name} 原样（{exc}）。启动将使用 {cfg.name}。",
                   f"[!] Left {main.name} unchanged ({exc}). Setup uses {cfg.name}."))
        else:
            if changes:
                _backup(main, log)
                _write_text(main, new)
                result["changes"] += [f"config_eldenring.toml: {c}" for c in changes]
    else:
        log(tr("[!] 没找到 config_eldenring.toml（Mod Engine 2 没装？）",
               "[!] config_eldenring.toml not found (is Mod Engine 2 installed?)"))

    log(tr(f"[i] Setup 启动使用 {cfg.name}。要合装其他 DLL，请用「高级设置 → 添加模组 DLL」。",
           f"[i] Setup uses {cfg.name}. Add DLLs under Advanced settings."))
    profiles = _configure_profiles(t, save, payload, log, language)
    result["profiles"] = [str(p) for p in profiles]
    result["launch"] = str(plugin / "launch-er-echo.bat")
    return result


def install_vanilla_me3(t: Target, save: pathlib.Path | None, payload: pathlib.Path,
                        log, me3_path: str | pathlib.Path | None = None,
                        language: str = DEFAULT_MENU_LANGUAGE) -> dict:
    """原版 + 独立 me3：同样装 mods\\ER-Echo，但配置改成游戏根目录的 er-echo.me3。"""
    game = t.root
    plugin = game / ME2_PLUGIN_DIR
    exe = find_me3_exe(game, explicit=me3_path)
    result: dict = {"kind": KIND_ME2, "loader": "me3", "root": str(game),
                    "plugin": str(plugin), "changes": []}

    # Validate the existing profile before touching an installed DLL or its files.
    profile = game / ME3_VANILLA_PROFILE
    old = profile.read_text(encoding="utf-8-sig") if profile.is_file() else ""
    text = old if old.strip() else _VANILLA_HEADER
    block = _me3_profile_additions(profile, text, plugin, vanilla=True)
    log(tr(f"[..] 安装到 {plugin}（加载器：me3）",
               f"[..] installing to {plugin} (loader: me3)"))
    _copy_tree(payload / "shared", plugin, log)
    _copy_tree(payload / "me2" / "plugin", plugin, log)
    result["changes"].append(tr(f"拷贝 payload -> {plugin}",
                                        f"copied payload -> {plugin}"))

    if block:
        if old:
            _backup(profile, log)
        _write_text(profile, text.rstrip() + "\n" + block)
        result["changes"].append(f"{profile.name}: ER Echo")
        log(tr(f"[ok] 已更新 {profile}", f"[ok] updated {profile}"))

    # me3 自己会挂 package；不再改 ME2 的 config_eldenring.toml
    profiles = _configure_profiles(t, save, payload, log, language)
    write_loader_marker(plugin, "me3", exe)
    result["profiles"] = [str(p) for p in profiles]
    result["me3"] = str(exe) if exe is not None else None
    result["me3_path"] = str(exe) if exe is not None else None
    result["launch"] = subprocess.list2cmdline(
        [str(exe or "me3"), "launch", "--online=false", "--auto-detect", "-p", ".\\" + profile.name])
    if exe is None:
        log(tr("[!] 还没找到 me3.exe：装好 me3 后重新点「一键安装」，或把 me3.exe 加到 PATH",
               "[!] me3.exe not found yet: install me3 and click Install again, "
               "or add me3.exe to PATH"))
    return result


# ---------------------------------------------------------------- ME3 / Convergence

_CONV_NATIVE = "[[natives]]\npath = './../er-echo/er_echo.dll'\n"
_CONV_AI = "[[package]]\nid = \"er-echo-command-ai\"\npath = './../er-echo/command-ai'\n"
_ME3_INSTALL_ENTRY = re.compile(
    rf"(?m)^{re.escape(_ME3_MARKER)}(?P<table>"
    r"[ \t]*\[\[(?P<section>natives|package)\]\][ \t]*\n"
    r"(?:[ \t]*(?:id|path|enabled)[ \t]*=[^\n]*(?:\n|$))+)(?=^[ \t]*(?:#|\[|$)|\Z)")


def _me3_profile_additions(profile: pathlib.Path, text: str, plugin: pathlib.Path,
                           *, vanilla: bool = False) -> str:
    config = tomllib.loads(text)
    package_id = "er-echo" if vanilla else "er-echo-command-ai"
    package = plugin / ("mod" if vanilla else "command-ai")
    additions = []
    for section, target, block in (("package", package, _VANILLA_AI if vanilla else _CONV_AI),
                                   ("natives", plugin / "er_echo.dll",
                                    _VANILLA_NATIVE if vanilla else _CONV_NATIVE)):
        entries = config.get(section, [])
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError(f"{profile}: invalid [[{section}]]")
        matches = [entry for entry in entries if isinstance(entry.get("path"), str)
                   and (profile.parent / entry["path"]).resolve() == target.resolve()]
        other = [e for e in entries if e not in matches]
        if section == "package":
            conflict = any(e.get("id") == package_id for e in other)
        else:
            conflict = any(e.get("enabled", True) and
                           pathlib.PureWindowsPath(str(e.get("path"))).name.lower() == "er_echo.dll"
                           for e in other)
        if conflict or len(matches) > 1 or (matches and not matches[0].get("enabled", True)):
            raise ValueError(tr(f"{profile} 中的 {target.name} 已禁用、重复或路径冲突，请检查后重试。",
                                f"Check {profile} for a disabled, duplicate or conflicting {target.name}."))
        if not matches:
            additions.append("\n" + _ME3_MARKER + block)
    block = "".join(additions)
    if block:
        tomllib.loads(text + block)
    return block


def _conv_profile_additions(profile: pathlib.Path, text: str, plugin: pathlib.Path) -> str:
    return _me3_profile_additions(profile, text, plugin)


def _remove_me3_entries(profile: pathlib.Path, text: str, plugin: pathlib.Path,
                        *, vanilla: bool = False) -> str:
    if vanilla:
        # Up to 0.4.0 only the native in this exact stock pair was marked.
        pair = _VANILLA_AI + "\n" + _OLD_VANILLA_MARKER + _VANILLA_NATIVE
        text = text.replace(pair, "", 1)

    def remove(match: re.Match) -> str:
        section = match["section"]
        try:
            entry, = tomllib.loads(match["table"])[section]
        except (ValueError, KeyError):
            return match[0]
        path = entry.get("path")
        if not isinstance(path, str):
            return match[0]
        installed_path = (profile.parent / path).resolve()
        if section == "natives" and installed_path == (plugin / "er_echo.dll").resolve():
            return ""
        if (section == "package" and entry.get("id") == ("er-echo" if vanilla else "er-echo-command-ai")
                and installed_path == (plugin / ("mod" if vanilla else "command-ai")).resolve()):
            return ""
        return match[0]

    return _ME3_INSTALL_ENTRY.sub(remove, text)


def install_me3(t: Target, save: pathlib.Path | None, payload: pathlib.Path, log,
                language: str = DEFAULT_MENU_LANGUAGE) -> dict:
    conv = t.root
    plugin = conv / ME3_PLUGIN_DIR
    result: dict = {"kind": KIND_ME3, "loader": "me3", "root": str(conv),
                    "plugin": str(plugin), "changes": []}
    edits = []
    for prof in me3_profiles(conv):
        text = prof.read_text(encoding="utf-8-sig")
        block = _conv_profile_additions(prof, text, plugin)
        edits.append((prof, text, block))
    if not edits:
        raise ValueError(tr("me3 目录缺少 Convergence 配置", "Missing Convergence me3 profile"))

    log(tr(f"[..] 安装到 {plugin}（加载器：Convergence 自带的 me3）",
               f"[..] installing to {plugin} (loader: me3 bundled with Convergence)"))
    _copy_tree(payload / "shared", plugin, log)
    write_loader_marker(plugin, "me3", find_me3_exe(conv))
    result["changes"].append(tr(f"拷贝 payload -> {plugin}",
                                        f"copied payload -> {plugin}"))

    # Convergence provides the grace ESD. This package contains our AI binder.
    _copy_tree(payload / "me3" / "mod", plugin / "command-ai", log)
    result["changes"].append(tr("挂载随行 AI 脚本包", "mounted companion AI scripts"))

    dll = plugin / "er_echo.dll"
    if not dll.is_file():
        raise SystemExit(tr(f"payload 不完整：缺少 {dll}",
                        f"incomplete payload: missing {dll}"))

    for prof, text, block in edits:
        if not block:
            continue
        _backup(prof, log)
        _write_text(prof, text.rstrip() + "\n" + block)
        result["changes"].append(f"{prof.name}: ER Echo")
        log(tr(f"[ok] 已改 {prof}", f"[ok] patched {prof}"))

    profiles = _configure_profiles(t, save, payload, log, language)
    result["profiles"] = [str(p) for p in profiles]
    conv_me3 = find_me3_exe(conv)
    result["me3_path"] = str(conv_me3) if conv_me3 else None
    result["launch"] = str(conv / "Start_Convergence.bat")
    return result


# ---------------------------------------------------------------- 共用

def _configure_profiles(target: Target, save: pathlib.Path | None, payload: pathlib.Path,
                        log, language: str) -> list[pathlib.Path]:
    import profile_archives as archives

    if target.keep_profiles:
        log(tr("[i] 语音更新保留当前队友、档案和菜单语言。",
               "[i] Keeping companion profiles, archive and menu language for this voice update."))
        return []
    edition = archives.edition(target)
    if target.archive:
        profiles = archives.profile_paths(target, target.archive, candidates_only=True)
    else:
        profiles = _install_profiles(target.plugin_dir / "profiles", save, log,
                                     relative_to=target.game_dir,
                                     table_dir=payload / "tables" / edition,
                                     merge_existing=edition == "vanilla")
    write_ini(target.ini_path, profiles, log, legacy=target.root / "er_echo.ini",
              language=language,
              archive_roster=target.archive.with_name("roster.json") if target.archive else None)
    return profiles


def _install_profiles(dirpath: pathlib.Path, save: pathlib.Path | None, log,
                      relative_to: pathlib.Path | None,
                      table_dir: pathlib.Path | None = None,
                      merge_existing: bool = True) -> list[pathlib.Path]:
    """导出存档角色 + 固定内置档案；失败就留示例档案。

    内置档案（payload `shared\\profiles\\builtin_*.json`）的处理规则：
      * 每次安装都用发布版**覆盖**到 profiles 目录（重装 = 恢复成原版）；
      * 永远追加在名单**末尾**，导出工具只写 `slot<N>_*.json`、不会覆盖它；
      * Convergence 清理「过时 slot*.json」时也不会删它（它不是 slot*）。
    """
    dirpath.mkdir(parents=True, exist_ok=True)
    shared = payload_dir() / "shared" / "profiles"
    builtins: list[pathlib.Path] = []
    for src in sorted(shared.glob("builtin_*.json")):
        dest = dirpath / src.name
        shutil.copy2(src, dest)
        builtins.append(dest)
    if builtins:
        log(tr("[i] 内置档案：%s（固定在 profiles 名单末尾，导出/重装不会覆盖）"
               % ", ".join(p.stem for p in builtins),
               "[i] built-in profile(s): %s (always last in profiles=; "
               "export/reinstall never overwrites them)"
               % ", ".join(p.stem for p in builtins)))

    example = shared / "profile.example.json"
    # 有内置角色时就不需要「示例档案」这个空壳了；老安装已经有这份文件也不影响（不在名单里）。
    if example.is_file() and not builtins and not (dirpath / example.name).is_file():
        shutil.copy2(example, dirpath / example.name)

    written: list[pathlib.Path] = []
    if save is None:
        log(tr("[!] 没有存档，先用内置/示例档案（进游戏后可在导出页换成本人角色）",
               "[!] no save file: using the built-in/example profile "
               "(you can export your own on the Profiles tab later)"))
    else:
        log(tr(f"[..] 解析存档 {save}", f"[..] reading save {save}"))
        try:
            written = _export_via_core_import(save, dirpath, log, table_dir)
        except Exception as exc:  # noqa: BLE001 - 导出失败不该让安装失败
            log(tr(f"[!] 导出失败：{exc}", f"[!] export failed: {exc}"))
        if not written:
            log(tr("[!] 存档里没有可解析的完整角色，先用内置/示例档案",
               "[!] no complete character found in the save; using the built-in/example profile"))

    if not merge_existing and written:
        # Convergence 例外：它的物品 id 和原版不同，旧档案（原版存档导出的）会穿错装备，
        # 所以 me3 目标只保留本次导出的 slot*.json。内置档案不是 slot*，不受影响。
        keep = {p for p in written}
        for stale in dirpath.glob("slot*.json"):
            if stale not in keep:
                stale.unlink(missing_ok=True)
                log(tr(f"[i] 删除过时档案 {stale.name}（Convergence 的 id 和原版不同）",
               f"[i] removed stale profile {stale.name} (Convergence item ids differ from vanilla)"))
        ordered = list(written)
    else:
        ordered = []
        for p in sorted(dirpath.glob("slot*.json")) + written:
            if p not in ordered:
                ordered.append(p)

    for b in builtins:
        if b not in ordered:
            ordered.append(b)

    if not ordered:
        fallback = dirpath / example.name
        if fallback.is_file():
            ordered = [fallback]
    return ordered


def _export_via_core_import(save: pathlib.Path, outdir: pathlib.Path, log,
                            table_dir: pathlib.Path | None = None) -> list[pathlib.Path]:
    import export_profile_from_save as core
    import profile_export_gui as gui

    # 装备/法术 id 表决定「完整」判定：优先用随包发布的对应版本（Convergence 的 id
    # 和原版不同，所以按目标分开），没有再退回自动查找 / 弱校验。
    tables = gui.lookup_tables(table_dir if table_dir and table_dir.is_dir() else None)
    log(tr(f"[i] 参数表：{table_dir} {tables}", f"[i] ID tables: {table_dir} {tables}"))

    rows = gui.scan_save(save, on_slot=lambda slot, ch: log(
        f"  slot {slot}: {ch.get('name')} lv{ch.get('level')}"
        + ("" if ch.get("complete") else tr("  (缺脸/装备)", "  (missing face/equipment)"))))

    good = [r for r in rows if r["ch"].get("complete")]
    if good:
        return gui.export_profiles(save, good, outdir)

    # 一个都不「完整」时不要空手而归：全部导出，但在 ini 里能用就行
    if rows:
        log(tr("[!] 没有通过完整性校验的角色，改为全部导出（外观可能不完整）",
               "[!] no character passed the completeness check; exporting all (looks may be incomplete)"))
        written: list[pathlib.Path] = []
        outdir.mkdir(parents=True, exist_ok=True)
        for r in rows:
            ch = r["ch"]
            prof = core.build_profile(r["slot"], ch, r["payload"], source=save.parent.name)
            out = outdir / f"slot{r['slot']}_{core.sanitize(ch['name'])}.json"
            out.write_text(json.dumps(prof, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written.append(out)
        return written
    return []


# ---------------------------------------------------------------- IPC（导出参数表）

IPC_HOST = "127.0.0.1"
IPC_PORT = 7811
IPC_TOKEN = "change-me"

#: 参数表 dump：命令 → 落盘文件名（DLL 写在它自己的 CWD，也就是游戏根目录）
DUMP_TABLES = (
    ("dump_equip", "er_echo_equip.json"),
    ("dump_magic", "er_echo_magic.json"),
)


def _ipc_line(obj: dict) -> bytes:
    obj = dict(obj)
    obj.setdefault("v", 1)
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return raw + b"\n"


def _ipc_read(conn, timeout: float, buf: bytearray) -> dict | None:
    """Read one v1 frame. Keep partial frames and any following ACK for this socket."""
    deadline = time.monotonic() + timeout
    while b"\n" not in buf:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise socket.timeout()
        conn.settimeout(remaining)
        chunk = conn.recv(65536)
        if not chunk:
            return None
        buf.extend(chunk)
        if len(buf) > 1 << 20 and b"\n" not in buf:
            return None
    end = buf.index(b"\n")
    if end > 1 << 20:
        return None
    line = buf[:end]
    del buf[:end + 1]
    try:
        msg = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return msg if isinstance(msg, dict) else None


def _legacy_export_hint() -> str:
    return tr(
        "导表仅支持 v1。请先停止 Director、角色和 Agent Bridge。若已启用 Agent v2，"
        "请退出游戏，在 DLL 目录运行 python -B -m tools.agent_setup disable 后重启游戏。",
        "Table export requires v1. Stop Director, the role host and Agent Bridge. "
        "If Agent v2 is enabled, quit the game, run python -B -m tools.agent_setup disable "
        "in the DLL folder, then restart the game.")


def ipc_command(cmd: str, args: dict | None = None, wait: float = 25.0,
                host: str = IPC_HOST, port: int = IPC_PORT,
                token: str = IPC_TOKEN, log=print) -> dict:
    """给游戏内 DLL 发一条命令，返回 DLL 的 ack。

    DLL 是 **client**（每 ~2 秒主动拨 127.0.0.1:7811），所以这里要先当 server
    等它上门，再发 hello→welcome 握手，然后发命令。—— 用 dump 前别让
    `bridge/director.py` 占着这个端口。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Windows releases an exclusive port when the listening socket closes,
    # even while the accepted connection is still exporting a table.
    with sock:
        sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
        try:
            sock.bind((host, port))
        except OSError as exc:
            raise SystemExit(tr(f"无法监听端口 {port}。{exc}", f"Cannot listen on port {port}. {exc}")
                             + "\n" + _legacy_export_hint()) from exc
        sock.listen(1)
        sock.settimeout(wait)
        log(tr(f"[..] 等游戏里的 DLL 连上来（{host}:{port}，最多 {wait:.0f} 秒）",
                   f"[..] waiting for the in-game DLL to connect ({host}:{port}, "
                   f"up to {wait:.0f}s)"))
        try:
            conn, _ = sock.accept()
        except socket.timeout:
            raise SystemExit(tr(f"游戏未连接。请确认 er_echo.dll 已加载，旧 IPC 地址为 {host}:{port}。",
                                f"No game connection. Check that er_echo.dll is loaded and legacy IPC uses {host}:{port}.")
                             + "\n" + _legacy_export_hint())

        with conn:
            buf = bytearray()
            try:
                hello = _ipc_read(conn, min(wait, 10.0), buf) or {}
            except OSError as exc:
                raise SystemExit(_legacy_export_hint()) from exc
            if (hello.get("type") != "hello" or type(hello.get("v")) is not int or hello["v"] != 1):
                raise SystemExit(_legacy_export_hint())
            if hello.get("token") != token:
                raise SystemExit(tr("旧 IPC v1 令牌不匹配。请检查 er_echo.ini 中的 [ipc] token 设置。",
                                    "Legacy IPC v1 token mismatch. Check the [ipc] token in er_echo.ini."))
            log(tr(f"[ok] DLL 已连接：{hello.get('client')} v{hello.get('version')}",
                   f"[ok] DLL connected: {hello.get('client')} v{hello.get('version')}"))
            conn.sendall(_ipc_line({"type": "welcome", "token": token,
                                    "pid": 0, "server": "er-echo-setup"}))
            conn.sendall(_ipc_line({"type": "command", "cmd": cmd,
                                    "args": args or {}, "token": token}))
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                try:
                    msg = _ipc_read(conn, deadline - time.monotonic(), buf)
                except OSError:
                    break
                if msg is None:
                    break
                if (type(msg.get("v")) is int and msg["v"] == 1
                        and msg.get("cmd") == cmd and msg.get("type") in ("ack", "error")):
                    return msg
            raise SystemExit(tr(f"{cmd} 没有回执（超时）", f"{cmd}: no reply (timeout)"))


def dump_tables(game_dir: pathlib.Path | None, log=print,
                cmds=DUMP_TABLES) -> dict:
    """进游戏后导出 `er_echo_equip.json` / `er_echo_magic.json` 到游戏根目录。

    这两个表是「装备 id 是否真实存在」的硬校验依据；没有表时导出器只能做弱校验，
    像混搭套装的角色会被误判成「缺装备」而跳过。表跟着当前 `regulation.bin` 走，
    所以 Convergence 存档要在 Convergence 里 dump。
    """
    result: dict = {"files": [], "errors": []}
    for cmd, name in cmds:
        target = (game_dir / name) if game_dir else None
        before = target.stat().st_mtime_ns if target and target.is_file() else None
        log(f"[..] {cmd}")
        ack = ipc_command(cmd, log=log)
        if ack.get("type") == "error" or ack.get("ok") is not True:
            msg = str(ack.get("error") or ack.get("message") or ack.get("detail") or "invalid ACK")
            result["errors"].append(f"{cmd}: {msg}")
            log(tr(f"[!] {cmd} 失败：{msg}", f"[!] {cmd} failed: {msg}"))
            continue
        log(f"[ok] {cmd} -> {ack.get('result') or ack}")
        if target is None:
            continue
        # The current DLL completes its write before sending the ACK. Allow
        # delayed filesystem visibility, but never accept a stale local table.
        for _ in range(20):
            current = target.stat() if target.is_file() else None
            if current and current.st_mtime_ns != before and current.st_size:
                break
            time.sleep(0.25)
        else:
            current = None
        if current:
            size = current.st_size
            result["files"].append({"cmd": cmd, "path": str(target), "size": size})
            log(tr(f"[ok] {target} ({size} 字节)", f"[ok] {target} ({size} bytes)"))
        else:
            result["errors"].append(tr(f"{cmd}: 没看到 {name} 落盘",
                                       f"{cmd}: {name} was not written"))
            log(tr(f"[!] 没看到 {name} 落盘（DLL 的 CWD 可能不在游戏根目录）",
               f"[!] {name} was not written (the DLL CWD may not be the game root)"))
    return result


# ---------------------------------------------------------------- 一键启动

@dataclass
class LaunchPlan:
    """「一键启动」要执行的命令（不真的启动，方便预览/自检）。

    原版（me2）启动的是插件自带 `mods\\ER-Echo\\launch-er-echo.bat`；
    原版 + me3 启动 `<Game>\\er-echo.me3`（`me3 launch -p`）；
    Convergence（me3）直接调 `me3\\Windows\\me3.exe launch -p <convergence*.me3>`，
    和它自己的 `Start_Convergence.bat` 等价（但不会先 taskkill 已在跑的游戏）。
    """

    kind: str
    ok: bool
    reason: str = ""
    method: str = ""                       # "me2-bat" | "me3"
    command: list[str] = field(default_factory=list)
    cwd: pathlib.Path | None = None
    script: pathlib.Path | None = None     # 实际执行/查看的那份（bat 或 .me3）
    admin: bool = False
    seamless: bool = False
    notes: list[str] = field(default_factory=list)
    code: str = ""                         # 失败原因代码：loader-missing / install-missing / ...
    loader: str = ""                       # 缺哪个加载器：me2 / me3

    @property
    def loader_config(self) -> pathlib.Path | None:
        if self.method == "me2-bat" and self.cwd:
            return self.cwd / "config-er-echo.toml"
        return self.script if self.method in ("me3", "me3-vanilla") else None

    @property
    def display_command(self) -> str:
        return subprocess.list2cmdline([str(c) for c in self.command])

    @property
    def summary(self) -> str:
        """给界面/日志看的一行说明（相对路径，不暴露太长的绝对路径）。"""
        if self.script is None:
            return self.display_command
        base = self.cwd or self.script.parent
        try:
            rel = self.script.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            rel = self.script.as_posix()
        if self.method in ("me3", "me3-vanilla"):
            return f"me3.exe launch --online=false --auto-detect -p {rel}"
        return rel


def game_running() -> bool:
    """eldenring.exe 是否正在运行（查不到就当没运行，不阻塞启动）。"""
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq eldenring.exe", "/FO", "CSV", "/NH"],
            capture_output=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return b"eldenring.exe" in out.lower()


def pick_me3_profile(conv: pathlib.Path) -> tuple[pathlib.Path | None, bool, list[str]]:
    """按 Convergence 自己的规则挑 .me3：有 SeamlessCoop 就优先无缝配置。"""
    notes: list[str] = []
    d = conv / "me3"
    seamless = d / "convergence - seamless.me3"
    normal = d / "convergence.me3"
    if (conv / "SeamlessCoop" / "ersc.dll").is_file():
        if seamless.is_file():
            return seamless, True, notes
        notes.append(tr("装了 SeamlessCoop，但没有 convergence - seamless.me3，改用普通配置",
                        "SeamlessCoop is installed but convergence - seamless.me3 is missing; "
                        "using the normal profile"))
    if normal.is_file():
        return normal, False, notes
    for prof in me3_profiles(conv):
        try:
            if "er_echo.dll" in prof.read_text(encoding="utf-8", errors="replace"):
                notes.append(f"没有 convergence.me3，改用 {prof.name}")
                return prof, False, notes
        except OSError:
            continue
    return None, False, notes


def _me2_launch_plan(t: Target, admin: bool) -> LaunchPlan:
    root = t.root
    plugin = root / ME2_PLUGIN_DIR
    if not (root / "eldenring.exe").is_file():
        return LaunchPlan(t.kind, False,
                          tr("不是游戏目录（没有 eldenring.exe）",
                             "not a game folder (no eldenring.exe)"), code="not-game")
    if not (plugin / "er_echo.dll").is_file():
        return LaunchPlan(t.kind, False,
                          tr("还没安装艾尔登回响（先点「一键配置」）",
                             "ER Echo is not installed (click Install first)"),
                          code="install-missing")
    if not (root / "modengine2_launcher.exe").is_file():
        return LaunchPlan(t.kind, False,
                          tr("游戏目录里没有 modengine2_launcher.exe（先装 Mod Engine 2）",
                             "modengine2_launcher.exe not found (install Mod Engine 2 first)"),
                          code="loader-missing", loader="me2")
    if not (root / "config-er-echo.toml").is_file():
        return LaunchPlan(t.kind, False,
                          tr("缺少 config-er-echo.toml（重新点「一键安装」）",
                             "config-er-echo.toml is missing (click Install again)"),
                          code="install-missing")
    try:
        cfg = (root / "config-er-echo.toml").read_text(encoding="utf-8-sig")
        if _patch_config_eldenring(cfg, root)[1]:
            raise ValueError(tr("缺少 ER Echo 的 DLL 或资源目录", "Missing the Echo DLL or assets"))
    except (OSError, ValueError) as exc:
        return LaunchPlan(t.kind, False, f"config-er-echo.toml · {exc}", code="invalid-config")

    notes: list[str] = []
    name = "launch-er-echo-admin.bat" if admin else "launch-er-echo.bat"
    bat = plugin / name
    if admin and not bat.is_file():
        bat = plugin / "launch-er-echo.bat"
        notes.append(tr("安装里没有 admin 版启动脚本，改用普通版 + 提权",
                        "no admin launcher script; using the normal one with elevation"))
    if not bat.is_file():
        return LaunchPlan(t.kind, False,
                          tr(f"缺少启动脚本 {bat}（重新点「一键安装」）",
                             f"launcher script {bat} is missing (click Install again)"),
                          code="install-missing")
    notes.append(tr("加载配置 config-er-echo.toml", "Loading config-er-echo.toml"))
    return LaunchPlan(t.kind, True, method="me2-bat",
                      command=["cmd.exe", "/c", str(bat)], cwd=root,
                      script=bat, admin=admin, notes=notes)


def _me3_vanilla_launch_plan(t: Target, admin: bool,
                             me3_path: str | pathlib.Path | None = None) -> LaunchPlan:
    """原版 + 独立 me3：`<Game>\\er-echo.me3` + me3.exe launch。"""
    root = t.root
    plugin = root / ME2_PLUGIN_DIR
    if not (root / "eldenring.exe").is_file():
        return LaunchPlan(t.kind, False,
                          tr("不是游戏目录（没有 eldenring.exe）",
                             "not a game folder (no eldenring.exe)"), code="not-game")
    if not (plugin / "er_echo.dll").is_file():
        return LaunchPlan(t.kind, False,
                          tr("还没安装艾尔登回响（先点「一键配置」）",
                             "ER Echo is not installed (click Install first)"),
                          code="install-missing")

    marker = read_loader_marker(plugin)
    profile = root / ME3_VANILLA_PROFILE
    if not profile.is_file():
        return LaunchPlan(t.kind, False,
                          tr(f"还没生成 {ME3_VANILLA_PROFILE}（加载器选 me3 重新点「一键安装」）",
                             f"{ME3_VANILLA_PROFILE} was not generated (pick me3 and click Install again)"),
                          code="install-missing")
    try:
        text = profile.read_text(encoding="utf-8-sig")
        if _me3_profile_additions(profile, text, plugin, vanilla=True):
            raise ValueError(tr("缺少 ER Echo 的 DLL 或资源目录", "Missing the Echo DLL or assets"))
    except (OSError, ValueError) as exc:
        return LaunchPlan(t.kind, False, f"{profile.name} · {exc}", code="invalid-config")

    exe = find_me3_exe(root, explicit=me3_path or marker.get("me3_path"))
    if exe is None:
        return LaunchPlan(t.kind, False,
                          tr("没找到 me3.exe（先装 me3，或在安装页指定 me3.exe 路径）",
                             "me3.exe not found (install me3, or pick me3.exe on the Setup tab)"),
                          code="loader-missing", loader="me3")
    return LaunchPlan(t.kind, True, method="me3-vanilla",
                      command=[str(exe), "launch", "--online=false", "--auto-detect", "-p",
                               ".\\" + ME3_VANILLA_PROFILE],
                      cwd=root, script=profile, admin=admin, loader="me3",
                      notes=[f"me3: {exe}"])


def _launch_name(plan: LaunchPlan) -> str:
    if plan.method == "me2-bat":
        return "Mod Engine 2"
    if plan.code == "loader-missing" and plan.loader == "me2":
        return "Mod Engine 2"
    return "me3"


def _prefer_launch(primary: LaunchPlan, fallback: LaunchPlan) -> LaunchPlan:
    if primary.ok:
        return primary
    if fallback.ok:
        fallback.notes.append(
            tr(f"首选 {_launch_name(primary)} 不可用，改用 {_launch_name(fallback)}",
               f"preferred {_launch_name(primary)} unavailable; using {_launch_name(fallback)}"))
        return fallback
    return primary


def _me3_launch_plan(t: Target, admin: bool,
                     me3_path: str | pathlib.Path | None = None) -> LaunchPlan:
    conv = t.root
    exe = t.me3 or find_me3_exe(conv, explicit=me3_path)
    if exe is None:
        return LaunchPlan(t.kind, False,
                          tr("没找到 me3\\Windows\\me3.exe（Convergence 装得不对？）",
                             "me3\\Windows\\me3.exe not found (bad Convergence install?)"),
                          code="loader-missing", loader="me3")
    if not (conv / ME3_PLUGIN_DIR / "er_echo.dll").is_file():
        return LaunchPlan(t.kind, False,
                          tr("还没安装艾尔登回响（先点「一键配置」）",
                             "ER Echo is not installed (click Install first)"),
                          code="install-missing")

    profile, seamless, notes = pick_me3_profile(conv)
    if profile is None:
        return LaunchPlan(t.kind, False,
                          tr("me3\\ 下没有可用的 *.me3 配置",
                             "no usable *.me3 profile under me3\\"),
                          code="install-missing")
    # 选中的配置里必须有我们追加的 [[natives]]；没有就退到另一份有它的（双配置只装了一半的情况）
    candidates = [profile] + [p for p in me3_profiles(conv) if p != profile]
    chosen: pathlib.Path | None = None
    for cand in candidates:
        try:
            text = cand.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        try:
            if not _conv_profile_additions(cand, text.lstrip("\ufeff"), t.plugin_dir):
                chosen = cand
                break
        except ValueError as exc:
            notes.append(f"{cand.name} · {exc}")
    if chosen is None:
        return LaunchPlan(t.kind, False,
                          tr(f"{profile.name} 等 me3 配置里没有 er_echo.dll 条目（重新点「一键安装」）",
                             f"no er_echo.dll entry in {profile.name} and other me3 profiles "
                             f"(click Install again)"),
                          code="install-missing")
    if chosen != profile:
        notes.append(tr(f"{profile.name} 里没有 er_echo.dll，改用 {chosen.name}",
                        f"{profile.name} has no er_echo.dll; using {chosen.name}"))
        seamless = False
    profile = chosen

    # me3 的 -p 相对它的 CWD（Convergence 根目录），照抄 Start_Convergence.bat 的写法
    rel = profile.relative_to(conv).as_posix().replace("/", "\\")
    return LaunchPlan(t.kind, True, method="me3",
                      command=[str(exe), "launch", "--online=false", "--auto-detect", "-p", ".\\" + rel],
                      cwd=conv, script=profile, admin=admin, seamless=seamless, notes=notes)


def plan_launch(path: str | pathlib.Path, admin: bool = False,
                me3_path: str | pathlib.Path | None = None) -> LaunchPlan:
    """算出「一键启动」该跑什么，但不执行（界面预览 / --dry-run / 自检用）。

    原版目标会同时算 ME2 和 me3 两条链：按安装时记录的 loader 优先，另一条可用时兜底。
    """
    t = probe(path)
    if t.kind == KIND_UNKNOWN:
        return LaunchPlan(KIND_UNKNOWN, False,
                          tr(f"无法识别目标：{t.root}",
                             f"unrecognised target: {t.root}"), code="unknown")
    if t.kind == KIND_ME3:
        return _me3_launch_plan(t, admin, me3_path)

    me2_plan = _me2_launch_plan(t, admin)
    me3_plan = _me3_vanilla_launch_plan(t, admin, me3_path)
    mode = read_loader_marker(t.plugin_dir).get("loader")
    if mode == "me3":
        return _prefer_launch(me3_plan, me2_plan)
    if mode == "me2":
        return _prefer_launch(me2_plan, me3_plan)
    if me2_plan.ok:
        return me2_plan
    if me3_plan.ok:
        return me3_plan
    # 还没装过 / 两条都不可用：me3 已在但还没生成 profile 时，提示去安装（选 me3）
    if me2_plan.code == "loader-missing" and me3_plan.code == "install-missing":
        return me3_plan
    return me2_plan


def find_installed_targets() -> list[Target]:
    """所有「已装 ER Echo」的目标（原版 mods\\ER-Echo 或 Convergence er-echo）。"""
    out: list[Target] = []
    for game in find_game_dirs():
        if (game / ME2_PLUGIN_DIR / "er_echo.dll").is_file():
            out.append(probe(game))
    for conv in find_convergence_dirs():
        if (conv / ME3_PLUGIN_DIR / "er_echo.dll").is_file():
            out.append(probe(conv))
    return out


def add_mod_dll(plan: LaunchPlan, dll: pathlib.Path, log=print) -> bool:
    """Register one explicitly selected local DLL in the profile used by Launch."""
    config = plan.loader_config
    if not plan.ok or config is None:
        raise ValueError(plan.reason or tr("请先配置游戏。", "Set up the game first."))
    dll = dll.resolve(strict=True)
    if dll.suffix.lower() != ".dll" or not dll.is_file() or dll.name.lower() == "er_echo.dll":
        raise ValueError(tr("请选择其他模组的 DLL 文件。", "Select a different mod's DLL."))
    text = config.read_text(encoding="utf-8-sig")
    data = tomllib.loads(text)
    me2 = plan.method == "me2-bat"
    entries = ([{"path": path} for path in _me2_entries(data)[0]]
               if me2 else data.get("natives"))
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ValueError(f"{config}: invalid [[natives]]")
    found = False
    for entry in entries:
        path = entry.get("path")
        if not isinstance(path, str):
            continue
        installed = (config.parent / path.replace("\\", "/")).resolve()
        if installed == dll:
            if not entry.get("enabled", True):
                raise ValueError(tr(f"{dll.name} 在 {config.name} 中已被禁用。",
                                    f"{dll.name} is disabled in {config.name}."))
            if found:
                raise ValueError(tr(f"{config.name} 已重复引用 {dll.name}。",
                                    f"{config.name} contains multiple entries for {dll.name}."))
            found = True
            continue
        if installed.name.casefold() == dll.name.casefold() and entry.get("enabled", True):
            raise ValueError(tr(f"{config.name} 已引用另一份同名 DLL，路径为 {installed}",
                                f"{config.name} already references a different copy at {installed}"))
    if found:
        return False
    path = json.dumps(_rel(dll, config.parent), ensure_ascii=False)
    if me2:
        new = _me2_prepend(text, "modengine", "external_dlls", path)
    else:
        new = text.rstrip() + f"\n\n[[natives]]\npath = {path}\n"
    tomllib.loads(new)
    _backup(config, log)
    _write_text(config, new)
    return True


def _loader_environment(bundle: pathlib.Path, env: dict[str, str]) -> dict[str, str]:
    """Remove only the paths provided by the frozen Setup runtime."""
    result = env.copy()
    for name in ("PATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH",
                 "QML2_IMPORT_PATH", "QML_IMPORT_PATH"):
        if name not in env:
            continue
        entries = env[name].split(os.pathsep)
        keep = [p for p in entries if not pathlib.Path(p.strip('"')).is_relative_to(bundle)]
        if keep:
            result[name] = os.pathsep.join(keep)
        else:
            result.pop(name, None)
    return result


@contextmanager
def _loader_runtime(elevated: bool):
    # On Windows PyInstaller's SetDllDirectory and Qt paths reach external
    # children. Restore Setup's own runtime immediately after spawning.
    bundle = getattr(sys, "_MEIPASS", None)
    if os.name != "nt" or not bundle:
        yield None
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetDllDirectoryW.argtypes = [wintypes.DWORD, wintypes.LPWSTR]
    kernel.GetDllDirectoryW.restype = wintypes.DWORD
    kernel.SetDllDirectoryW.argtypes = [wintypes.LPCWSTR]
    kernel.SetDllDirectoryW.restype = wintypes.BOOL
    previous = ctypes.create_unicode_buffer(32768)
    if kernel.GetDllDirectoryW(len(previous), previous) >= len(previous):
        raise OSError("DLL directory path too long")
    env = _loader_environment(pathlib.Path(bundle), dict(os.environ))
    # ShellExecuteW has no env parameter. Limit the temporary changes to
    # variables that actually contain a bundled path.
    changed = {k: v for k, v in os.environ.items() if elevated and v != env.get(k)}
    if not kernel.SetDllDirectoryW(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        for key in changed:
            if key in env:
                os.environ[key] = env[key]
            else:
                os.environ.pop(key, None)
        yield env
    finally:
        os.environ.update(changed)
        if not kernel.SetDllDirectoryW(previous.value or None):
            raise ctypes.WinError(ctypes.get_last_error())


def _run_detached(plan: LaunchPlan, log=print) -> None:
    cmd = [str(c) for c in plan.command]
    cwd = str(plan.cwd) if plan.cwd is not None else None
    if plan.admin and os.name == "nt":
        # 提权：ShellExecuteW 的 runas 会走 UAC；bat 仍然交给 cmd /c
        import ctypes

        file = cmd[0]
        params = subprocess.list2cmdline(cmd[1:]) or None
        with _loader_runtime(elevated=True):
            rc = int(ctypes.windll.shell32.ShellExecuteW(None, "runas", file, params, cwd, 1))
        if rc == 1223:                       # ERROR_CANCELLED：UAC 被点了「否」
            raise SystemExit(tr("已取消管理员权限请求，游戏没有启动",
                        "administrator request cancelled; the game was not started"))
        if rc <= 32:
            raise SystemExit(tr(f"提权启动失败（ShellExecuteW 返回 {rc}）",
                        f"elevated launch failed (ShellExecuteW returned {rc})"))
        log(tr("[i] 已请求管理员权限（UAC 允许后才会真正启动）",
               "[i] requested administrator rights (the game starts after UAC is accepted)"))
        return
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if os.name == "nt" else 0
    with _loader_runtime(elevated=False) as env:
        subprocess.Popen(cmd, cwd=cwd, creationflags=flags, close_fds=True, env=env)


def launch(path: str | pathlib.Path, admin: bool = False, dry_run: bool = False,
           log=print, me3_path: str | pathlib.Path | None = None) -> dict:
    """一键启动：原版（ME2 / 独立 me3）与 Convergence（自带 me3）自动走各自的启动链。

    返回可 JSON 序列化的结果（命令行、CWD、是否无缝、是否提权…）。
    `dry_run=True` 只算命令、不启动，测试/自检用。
    """
    plan = plan_launch(path, admin=admin, me3_path=me3_path)
    return execute_launch(plan, dry_run=dry_run, log=log)


def execute_launch(plan: LaunchPlan, *, dry_run=False, log=print, require_closed=False) -> dict:
    """Run the exact loader profile that the caller checked."""
    if not plan.ok:
        raise SystemExit(plan.reason)
    running = game_running()
    if running and require_closed:
        raise SystemExit(tr("游戏已在运行。请退出游戏后再启动带语音的会话。",
                            "The game is already running. Exit it before launching with voice."))
    if running:
        log(tr("[!] eldenring.exe 已经在运行：再启动可能失败；先关掉当前游戏",
               "[!] eldenring.exe is already running; close it before launching again"))
    for note in plan.notes:
        log(f"[i] {note}")
    log(tr(f"[..] 启动（{kind_label(plan.kind)}）：{plan.display_command}",
               f"[..] launching ({kind_label(plan.kind)}): {plan.display_command}"))
    if not dry_run:
        _run_detached(plan, log)
        log(tr("[ok] 已发出启动命令", "[ok] launch command sent"))
    return {
        "kind": plan.kind,
        "kind_label": KIND_LABEL[plan.kind],
        "method": plan.method,
        "command": plan.command,
        "cwd": str(plan.cwd) if plan.cwd is not None else None,
        "summary": plan.summary,
        "display": plan.display_command,
        "admin": plan.admin,
        "seamless": plan.seamless,
        "code": plan.code,
        "loader": plan.loader,
        "game_running": running,
        "dry_run": dry_run,
        "notes": plan.notes,
    }


# ---------------------------------------------------------------- 入口

def install(path: str, save_override: str | None = None, log=print,
            force_kind: str | None = None, loader: str = "auto",
            me3_path: str | pathlib.Path | None = None,
            language: str = DEFAULT_MENU_LANGUAGE, managed: bool = False,
            archive: pathlib.Path | None = None, keep_profiles: bool = False) -> dict:
    payload = payload_dir()
    if any(p.name.lower() in AGENT_PRIVATE_FILES for p in payload.rglob("*")):
        raise SystemExit(tr("安装包中包含 Agent 私有凭据。请使用干净的 Setup 压缩包。",
                            "Private Agent credentials in payload. Use a clean Setup ZIP."))
    for need in ("shared/er_echo.dll", "me2/config-er-echo.toml",
                 "me2/plugin/mod/script/096720_logic.luabnd.dcx",
                 "me2/plugin/mod/script/talk/m00_00_00_00.talkesdbnd.dcx",
                 "me3/mod/script/096720_logic.luabnd.dcx",
                 *(f"shared/{name}" for name in (*AGENT_FILES, *voice_payload_files(payload)))):
        if not (payload / need).is_file():
            raise SystemExit(tr(f"payload 不完整，缺少 {payload / need}",
                        f"incomplete payload: missing {payload / need}"))
    t = probe(path)
    if force_kind:
        t.kind = force_kind
    if t.kind == KIND_UNKNOWN:
        raise SystemExit(tr(f"无法识别目标：{path}\n{t.describe()}",
                        f"unrecognised target: {path}\n{t.describe()}"))
    if (managed and t.kind == KIND_ME2 and loader in ("auto", "me3") and not me3_path
            and not find_me3_exe(t.root, explicit=read_loader_marker(t.plugin_dir).get("me3_path"))
            and (loader == "me3" or not (t.root / "modengine2_launcher.exe").is_file())):
        me3_path = install_portable_me3(log)
        loader = "me3"

    import profile_archives as archives

    t.keep_profiles = keep_profiles and t.ini_path.is_file()
    t.archive = None if t.keep_profiles else archive or archives.active_archive(t)
    if managed and not t.archive and not t.keep_profiles:
        existing = archives.archive_list(t) if not t.ini_path.is_file() and not save_override else []
        t.archive = existing[0] if existing else archives.create_archive(
            t, tr("默认档案", "Default archive"),
            pathlib.Path(save_override) if save_override else None, log=log,
            migrate=not bool(save_override))
    if t.keep_profiles:
        save, why = None, ""
    elif t.archive:
        archives.profile_paths(t, t.archive)
        save, why = None, ""
    else:
        save, why = pick_save(t, save_override)
        log(tr(f"[i] 存档：{save if save else '(无)'}  ({why})",
               f"[i] save: {save if save else '(none)'}  ({why})"))

    if t.kind == KIND_ME2:
        if not (t.root / "eldenring.exe").is_file():
            raise SystemExit(tr(f"不是游戏目录（没有 eldenring.exe）：{t.root}",
                        f"not a game folder (no eldenring.exe): {t.root}"))
        choice = (loader or "auto").lower()
        if choice not in ("auto", "me2", "me3"):
            choice = "auto"
        if choice == "auto":
            marker = read_loader_marker(t.plugin_dir).get("loader")
            me2_ok = (t.root / "modengine2_launcher.exe").is_file()
            me3_ok = find_me3_exe(t.root, explicit=me3_path) is not None
            if marker == "me3" and me3_ok:
                choice = "me3"
            elif marker == "me2" and me2_ok:
                choice = "me2"
            elif me2_ok:
                choice = "me2"
            elif me3_ok:
                choice = "me3"
            else:
                choice = "me2"
        log(tr(f"[i] 加载器：{'me3（独立安装）' if choice == 'me3' else 'Mod Engine 2'}",
               f"[i] loader: {'me3 (standalone)' if choice == 'me3' else 'Mod Engine 2'}"))
        if choice == "me3":
            res = install_vanilla_me3(t, save, payload, log, me3_path=me3_path,
                                      language=language)
        else:
            res = install_me2(t, save, payload, log, language=language)
    else:
        res = install_me3(t, save, payload, log, language=language)

    res.setdefault("loader", "me3" if t.kind == KIND_ME3 else "me2")
    res["loader_label"] = "me3" if res["loader"] == "me3" else "Mod Engine 2"
    res["kind_label"] = kind_label(t.kind)
    res["ini"] = str(t.ini_path)
    res["menu_language"] = ini_language(t.ini_path) or normalize_menu_language(language)
    res["save"] = str(save) if save else None
    res["save_note"] = why
    res["archive"] = str(t.archive) if t.archive else None
    log(tr("[done] 安装完成", "[done] install finished"))
    return res


def uninstall(path: str, log=print) -> dict:
    t = probe(path)
    if t.kind == KIND_UNKNOWN:
        raise SystemExit(tr(f"无法识别目标：{path}", f"unrecognised target: {path}"))
    res: dict = {"kind": t.kind, "removed": [], "restored": []}

    if t.kind == KIND_ME2:
        main = t.root / "config_eldenring.toml"
        bak = _latest_backup(main)
        if bak is not None and main.is_file():
            # A player may have added another mod since installing Echo. Only
            # copy the backup over an unchanged file, otherwise edit in place.
            current = main.read_text(encoding="utf-8-sig")
            try:
                original = bak.read_text(encoding="utf-8-sig")
                installed, _ = _patch_config_eldenring(original, t.root)
                if installed == current:
                    shutil.copy2(bak, main)
                    res["restored"].append(f"{main} <- {bak.name}")
                else:
                    cleaned = _remove_me2_entries(current)
                    if cleaned != current:
                        _write_text(main, cleaned)
                        res["restored"].append(str(main))
            except ValueError as exc:
                log(tr(f"[!] 保留 {main.name}，请检查 ER Echo 条目（{exc}）。",
                       f"[!] Kept {main.name}. Check ER Echo entries ({exc})."))
        cfg = t.root / "config-er-echo.toml"
        if cfg.is_file():
            text = cfg.read_text(encoding="utf-8-sig")
            try:
                if text.strip() == ME2_CONFIG.strip():
                    cfg.unlink()
                    res["removed"].append(str(cfg))
                else:
                    cleaned = _remove_me2_entries(text)
                    if cleaned != text:
                        _write_text(cfg, cleaned)
                        res["restored"].append(str(cfg))
            except ValueError as exc:
                log(tr(f"[!] 保留 {cfg.name}（{exc}）。", f"[!] Kept {cfg.name} ({exc})."))
        profile = t.root / ME3_VANILLA_PROFILE
        if profile.is_file():
            text = profile.read_text(encoding="utf-8-sig")
            if text.strip() in (ME3_VANILLA_PROFILE_TEXT.strip(), _OLD_VANILLA_PROFILE.strip()):
                profile.unlink()
                res["removed"].append(str(profile))
            else:
                cleaned = _remove_me3_entries(profile, text, t.plugin_dir, vanilla=True)
                if cleaned != text:
                    tomllib.loads(cleaned)
                    _write_text(profile, cleaned.rstrip() + "\n")
                    res["restored"].append(str(profile))
    else:
        for prof in me3_profiles(t.root):
            # A 0.2 upgrade backup already contains the 0.1 DLL reference.
            # Remove the installer-owned entries from the current profile so later edits survive.
            text = prof.read_text(encoding="utf-8-sig")
            cleaned = _remove_me3_entries(prof, text, t.plugin_dir)
            if cleaned != text:
                _write_text(prof, cleaned.rstrip() + "\n")
                res["restored"].append(str(prof))

    plugin = t.plugin_dir
    if plugin.is_dir() and plugin.parent in (t.root, t.root / "mods"):
        shutil.rmtree(plugin)
        res["removed"].append(str(plugin))
        log(tr(f"[ok] 删除 {plugin}", f"[ok] removed {plugin}"))
    for r in res["restored"]:
        log(tr(f"[ok] 恢复 {r}", f"[ok] restored {r}"))
    return res


def selftest(out_path: str) -> int:
    info: dict = {"payload": None, "targets": [], "saves": [], "errors": []}
    try:
        p = payload_dir()
        info["payload"] = str(p)
        files = sorted(str(x.relative_to(p)).replace("\\", "/") for x in p.rglob("*") if x.is_file())
        info["payload_files"] = files
        if any(name.rsplit("/", 1)[-1].lower() in AGENT_PRIVATE_FILES for name in files):
            info["errors"].append("Private Agent credentials in payload")
        for edition in ("vanilla", "convergence"):
            for table in ("er_echo_equip.json", "er_echo_magic.json"):
                if f"tables/{edition}/{table}" not in files:
                    info["errors"].append(f"payload missing {edition}/{table}")
        if any(name.startswith("me3/mod/script/talk/") for name in files):
            info["errors"].append("Convergence AI package contains a talk ESD")
        for need in ("shared/er_echo.dll", "shared/profiles/profile.example.json",
                     "me2/config-er-echo.toml", "me2/plugin/launch-er-echo.bat",
                     "me2/plugin/mod/script/096720_logic.luabnd.dcx",
                     "me3/mod/script/096720_logic.luabnd.dcx",
                     "me2/plugin/mod/script/talk/m00_00_00_00.talkesdbnd.dcx",
                     *(f"shared/{name}" for name in (*AGENT_FILES, *voice_payload_files(p)))):
            if need not in files:
                info["errors"].append(f"payload 缺少 {need}")
        if voice_payload_files(p) and not info["errors"]:
            import setup_voice
            try:
                info["voice"] = setup_voice.check_environment(model_only=True)
            except (OSError, ValueError, RuntimeError) as exc:
                info["errors"].append(str(exc))
    except SystemExit as exc:
        info["errors"].append(str(exc))
    # 菜单语言：模板默认值 + 三种编辑路径（已有 language= / 只有 [i18n] / 完全没有）
    info["menu_language_template"] = parse_ini_language(INI_TEMPLATE)
    checks = [
        ("replace", INI_TEMPLATE, "zh-CN"),
        ("insert", "[clone]\nprofiles=foo.json\n", "ja"),
        ("append", "[ipc]\naddr=127.0.0.1:7811\n", "game"),
        ("alias", INI_TEMPLATE, "CHS"),
    ]
    for name, text, lang in checks:
        want = normalize_menu_language(lang)
        edited = set_language(text, lang)
        got = parse_ini_language(edited)
        info.setdefault("menu_language_checks", []).append(
            {"case": name, "want": want, "got": got})
        if got != want:
            info["errors"].append(f"set_language/{name}: got {got!r}, want {want!r}")
        if "profiles=foo.json" in text and "profiles=foo.json" not in edited:
            info["errors"].append(f"set_language/{name}: 把 profiles 行改坏了")

    def _target_entry(kind: str, path: pathlib.Path, extra: dict | None = None) -> dict:
        entry: dict = {"kind": kind, "path": str(path)}
        if extra:
            entry.update(extra)
        plan = plan_launch(path)
        entry["launch"] = {
            "ok": plan.ok,
            "method": plan.method,
            "command": plan.command,
            "reason": plan.reason,
            "code": plan.code,
            "loader": plan.loader,
            "seamless": plan.seamless,
        }
        entry["loader"] = loader_status(path)
        return entry

    for g in find_game_dirs():
        info["targets"].append(_target_entry(KIND_ME2, g))
    for c in find_convergence_dirs():
        info["targets"].append(_target_entry(
            KIND_ME3, c, {"profiles": [p.name for p in me3_profiles(c)]}))
    info["saves"] = [str(save) for kind in TARGET_EDITIONS for save in find_saves(kind)[:5]]
    pathlib.Path(out_path).write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if not info["errors"] else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ER Echo installer core")
    ap.add_argument("--detect", nargs="?", const="", metavar="PATH")
    ap.add_argument("--install", metavar="PATH")
    ap.add_argument("--uninstall", metavar="PATH")
    ap.add_argument("--dump-tables", nargs="?", const="", metavar="PATH",
                    help="给运行中的游戏发 dump_equip/dump_magic（PATH 可选，用来定位游戏根目录）")
    ap.add_argument("--launch", nargs="?", const="", metavar="PATH",
                    help="一键启动（PATH 可选；原版走 ME2 bat，Convergence 走 me3）")
    ap.add_argument("--launch-admin", "--admin", action="store_true", dest="launch_admin",
                    help="提权启动（UAC）")
    ap.add_argument("--dry-run", action="store_true", help="只打印启动命令，不真的启动")
    ap.add_argument("--save")
    ap.add_argument("--loader", choices=["auto", "me2", "me3"], default="auto",
                    help="原版加载器（auto = 有 ME2 用 ME2，否则有 me3 用 me3）")
    ap.add_argument("--me3", metavar="PATH", help="独立 me3.exe（或安装目录）路径")
    ap.add_argument("--menu-language", metavar="LANG", default=DEFAULT_MENU_LANGUAGE,
                    help="游戏内菜单语言：game（跟随游戏，默认）/ auto（跟随系统）/ "
                         "zh-CN / zh-TW / en / ja / 自定义代码")
    ap.add_argument("--set-language", nargs=2, metavar=("INI", "LANG"),
                    help="只改现有 er_echo.ini 的 [i18n] language=（不重装）")
    ap.add_argument("--force-kind", choices=[KIND_ME2, KIND_ME3])
    ap.add_argument("--archive", action="store_true", help="Use the managed Setup archive workflow")
    ap.add_argument("--selftest", metavar="OUT")
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest(args.selftest)
    if args.set_language:
        ini, lang = args.set_language
        ok = apply_ini_language(pathlib.Path(ini), lang, log=print)
        print(json.dumps({"ini": str(ini), "language": normalize_menu_language(lang),
                          "changed": ok}, ensure_ascii=False))
        return 0 if ok or pathlib.Path(ini).is_file() else 1
    if args.detect is not None:
        if args.detect:
            t = probe(args.detect)
            print(t.describe())
            print(json.dumps({"kind": t.kind, "root": str(t.root)}, ensure_ascii=False))
        games = find_game_dirs()
        convs = find_convergence_dirs()
        print(tr("Steam 游戏目录：", "Steam game folders:"))
        for g in games:
            print("  ", g)
        print(tr("Convergence：", "Convergence:"))
        for c in convs:
            print("  ", c, [p.name for p in me3_profiles(c)])
        return 0
    if args.install:
        res = install(args.install, args.save, log=print, force_kind=args.force_kind,
                      loader=args.loader, me3_path=args.me3,
                      language=args.menu_language, managed=args.archive)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.uninstall:
        res = uninstall(args.uninstall, log=print)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.dump_tables is not None:
        game = None
        if args.dump_tables:
            t = probe(args.dump_tables)
            game = t.game_dir or (t.root if t.kind == KIND_ME2 else None)
        if game is None:
            games = find_game_dirs()
            game = games[0] if games else None
        res = dump_tables(game, log=print)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if not res["errors"] else 1
    if args.launch is not None:
        path = args.launch
        if not path:
            cands = find_installed_targets()
            if not cands:
                raise SystemExit(tr(
                    "没找到已安装的艾尔登回响（原版 mods\\ER-Echo / Convergence er-echo）；"
                    "用 --launch <游戏路径> 指定",
                    "no installed ER Echo found (vanilla mods\\ER-Echo / Convergence er-echo); "
                    "pass --launch <game path>"))
            path = str(cands[0].root)
        res = launch(path, admin=args.launch_admin, dry_run=args.dry_run, log=print,
                     me3_path=args.me3)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
