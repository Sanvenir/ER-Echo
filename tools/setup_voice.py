"""Voice setup for the selected installation. No audio devices or Agent access on import."""
from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time

import agent_setup
import er_echo_setup as setup
from er_echo_setup import tr
from profile_archives import atomic_write
from voice_name import validate_name


PYTHON = "voice_runtime/python/python.exe"
LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 7811


def bundled():
    """The regular Setup and CI builds need to remain usable without the optional bundle."""
    try:
        return (setup.payload_dir() / "shared" / PYTHON).is_file()
    except SystemExit:
        return False


def _start(module, *args, directory=None, console=False, minimize=False):
    # Only execute code in this Setup, even when an old plugin contains its own Python.
    root = (setup.payload_dir() / "shared").resolve()
    exe = root / PYTHON
    if not exe.is_file():
        raise RuntimeError(tr("请将完整语音版 ZIP 解压到新目录，保留 _internal 文件夹。",
                              "Extract the complete Voice ZIP to a new folder, including _internal."))
    command = [str(exe), "-E", "-B", "-S", "-X", "utf8", "-m", module, *args]
    with setup._loader_runtime(elevated=False) as clean:
        env = dict(clean if clean is not None else os.environ)
        env.pop("ER_ECHO_AGENT_DIR", None)
        if directory:
            env["ER_ECHO_AGENT_DIR"] = str(directory)
        if console:
            startup = None
            if minimize and os.name == "nt":
                # Only push-to-talk sessions can be used entirely from the game.
                startup = subprocess.STARTUPINFO()
                startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = 7  # SW_SHOWMINNOACTIVE
            return subprocess.Popen(command, cwd=root, env=env, close_fds=True,
                                    creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup)
        child = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        out, err = child.communicate(timeout=45)
    except subprocess.TimeoutExpired:
        child.kill()
        child.communicate()
        raise RuntimeError(tr("语音检查超时。请重新解压完整包后重试。",
                              "Voice check timed out. Extract the full ZIP and retry.")) from None
    if child.returncode:
        if module == "bridge.agent_server":
            raise RuntimeError(tr("无法创建本机私有目录。请检查本地应用数据目录的写入权限。",
                                  "Could not create the private folder. Check LocalAppData permissions."))
        detail = err.decode("utf-8", "replace").strip().splitlines()
        reason = detail[-1][:200] if detail else str(child.returncode)
        raise RuntimeError(tr("语音运行库或模型加载失败。请完整解压，必要时从下方修复 VC++ x64。\n",
                              "Voice runtime or model failed. Extract the full ZIP and check VC++ x64.\n")
                           + reason)
    return out


def check_environment(model_only=False):
    options = ["--model-only"] if model_only else []
    return json.loads(_start("tools.voice_check", *options))


@dataclass(frozen=True)
class Access:
    enabled: bool
    directory: Path
    port: int
    perception: str = "open"
    legacy_perception: bool = False
    slots: tuple[int, ...] = (1,)
    name: str = ""

    @property
    def slot(self):
        return self.slots[0] if len(self.slots) == 1 else None


def selected(grant, slot=None, name=None, *, slots=None):
    """Preview a grant without granting extra slots or changing any profile."""
    if slots is not None and (slot is not None or name is not None):
        raise ValueError(tr("多号位授权不能同时指定单个队友或昵称。", "Use either a named companion or multiple slots."))
    values = tuple(slots) if slots is not None else grant.slots if slot is None else (slot,)
    if (not values or any(type(n) is not int or not 1 <= n <= 10 for n in values)
            or len(set(values)) != len(values)):
        raise ValueError(tr("请选择 1 到 10 之间的号位，不能重复。", "Choose distinct slots from 1 to 10."))
    if name is None:
        name = grant.name if len(values) == 1 else ""
    if name != "":
        try:
            validate_name(name)
        except ValueError:
            raise ValueError(tr("昵称请用 2 到 16 个中文或英文字母，避开号位和指令词。",
                                "Use 2 to 16 Chinese or English letters, avoiding slot names and commands.")) from None
    return replace(grant, slots=values, name=name)


def _private_path(target):
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    plugin = os.path.normcase(str(target.plugin_dir.resolve()))
    return base / "ER-Echo" / "voice-agents" / sha256(plugin.encode("utf-8")).hexdigest()[:20]


def _read_agent(target):
    ini = target.ini_path
    if not ini.exists():
        ini = target.root / "er_echo.ini"  # Setup migrates this on the first install.
    text = ini.read_bytes().decode("utf-8") if ini.is_file() else ""
    try:
        return text, agent_setup.read_settings(text)
    except ValueError:
        raise ValueError(tr("er_echo.ini 中有多个 [agent]，请只保留一个。",
                            "Keep only one [agent] section in er_echo.ini.")) from None


def access(target, *, multi=False):
    """Read the existing grant. Conversations never silently narrow a group."""
    _, cfg = _read_agent(target)
    if cfg.get("enabled", "false") in ("false", "0"):
        return Access(False, _private_path(target), DEFAULT_PORT)
    perception = cfg.get("perception", "open")
    try:
        slots = agent_setup.parse_slots(cfg.get("slots", ""))
    except ValueError:
        slots = ()
    if (cfg["enabled"] not in ("true", "1") or not slots
            or perception not in ("shared", "open")):
        if not target.ini_path.is_file():
            raise ValueError(tr("已保留手动版的 Agent 授权。请先在安装页一键配置，再回到语音助手关闭旧授权。",
                                "Manual Agent settings preserved. Set up ER Echo first, then disable access here."))
        raise ValueError(tr("已保留自定义 Agent 授权。要改用助手，请先关闭授权。",
                            "Custom Agent access preserved. Disable access before using this assistant."))
    if len(slots) > 1 and (not multi or cfg.get("name")):
        raise ValueError(tr("多号位授权已保留。语音对话和昵称仅支持一位队友，请先关闭多号位授权。",
                            "Multiple grants preserved. Disable them before setting up one voice companion."))
    port = cfg.get("port", str(DEFAULT_PORT))
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError(tr("Agent 端口无效，请关闭授权后重新配置。",
                            "Invalid Agent port. Disable access and set up again."))
    fallback = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "ER-Echo/agent"
    folder = Path(cfg.get("directory") or os.environ.get("ER_ECHO_AGENT_DIR") or fallback)
    # Current DLLs also accept shared as an alias. Upgrade its spelling only
    # during configuration, never from a preview, doctor or game MCP.
    grant = Access(True, folder, int(port), legacy_perception=perception == "shared", slots=slots)
    return selected(grant, name=cfg.get("name", ""))


def _check_perception(requested):
    # Accept old saved launch options without reintroducing a separate mode.
    if requested not in (None, "shared", "open"):
        raise ValueError("Expected open perception")


def _validate_path(target, folder):
    plugin = target.plugin_dir.resolve()
    if (not folder.is_absolute() or folder.drive.startswith("\\\\")
            or folder.resolve().drive.startswith("\\\\") or folder.resolve().is_relative_to(plugin)
            or str(folder).splitlines() != [str(folder)]):
        raise ValueError(tr("Agent 私有目录必须是插件目录外的本机绝对路径。",
                            "Use a local absolute Agent directory outside the plugin."))


def _check_key(folder):
    key = folder / "game.key"
    if (key.is_symlink() or not key.is_file() or key.stat().st_size != 64
            or not re.fullmatch(rb"[0-9a-fA-F]{64}", key.read_bytes())):
        raise ValueError(tr("本机 Agent 凭据缺失或损坏。已保留原目录，请查看配置教程。",
                            "Private Agent key missing or damaged. Folder preserved. See the setup guide."))


def _check_port(port):
    try:
        with socket.socket() as sock:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((LOOPBACK, port))
    except OSError:
        raise RuntimeError(tr(f"端口 {port} 正在使用。请先关闭旧的语音、Bridge、Director 或导表工具。",
                              f"Port {port} is busy. Exit other voice, Bridge, Director or table export tools.")) from None


def require_single_player(target, plan=None):
    if target.kind not in setup.TARGET_EDITIONS:
        raise ValueError(tr("请先选择游戏目录。", "Choose a game folder first."))
    if target.kind == setup.KIND_ME3:
        profile, seamless, _ = setup.pick_me3_profile(target.root)
        if plan is not None and plan.ok:
            profile, seamless = plan.script, plan.seamless
        if seamless or (profile and "seamless" in profile.name.lower()):
            raise ValueError(tr("语音指挥仅限离线单人。请先切换到 Convergence 普通单人配置。",
                                "Voice control is offline only. Select a non-Seamless Convergence installation."))


def _require_closed():
    if setup.game_running():
        raise RuntimeError(tr("请先退出游戏，再修改语音授权。", "Exit the game before changing voice access."))


def configure(target, *, log=print, authorize_only=False, text_only=False, agent_only=False,
              perception=None, slot=None, name=None, slots=None, **options):
    """Preflight only the requested runtime and commit access after installation."""
    require_single_player(target)
    _require_closed()
    if slots is not None and not agent_only:
        raise ValueError("Multiple slots are available only to game MCP")
    original = access(target, multi=slots is not None)
    grant = selected(original, slot, name, slots=slots)
    _check_perception(perception)
    _validate_path(target, grant.directory)
    _check_port(grant.port)
    if agent_only:
        report = None
    elif text_only:
        log(tr("正在验证内置 Python 和文字控制台…", "Checking the bundled Python and text console…"))
        _start("echo_voice", "--help")
        report = None
    else:
        log(tr("正在验证内置 Python 并加载本地识别模型…", "Checking the bundled Python and local model…"))
        report = check_environment()
    if not grant.directory.exists() and grant.directory == _private_path(target):
        if agent_only:
            from bridge.agent_local import initialize

            initialize(grant.directory)
        else:
            _start("bridge.agent_server", "init", directory=grant.directory)
    _check_key(grant.directory)
    _require_closed()
    if authorize_only:
        if not target.ini_path.is_file() or not _current_dll(target):
            raise RuntimeError(tr("安装已变化，请重新配置语音。", "Installation changed. Set up voice again."))
        result = {"plugin": str(target.plugin_dir)}
    else:
        result = setup.install(str(target.root), managed=True, keep_profiles=True, log=log, **options)
    if (Path(result["plugin"]).resolve() != target.plugin_dir.resolve()
            or access(target, multi=slots is not None) != original):
        raise RuntimeError(tr("安装期间目标或授权已变化，请重新检查。", "Target or access changed during setup. Retry."))
    require_single_player(target, setup.plan_launch(target.root))
    _require_closed()
    if not grant.enabled or grant.legacy_perception or grant != original:
        text, _ = _read_agent(target)
        settings = dict(slots=",".join(map(str, grant.slots)), perception=grant.perception,
                        port=grant.port, directory=grant.directory)
        if grant.name:
            settings["name"] = grant.name
        atomic_write(target.ini_path, agent_setup.configure(text, settings))
    return result, report


def disable(target):
    _require_closed()
    if not target.ini_path.is_file():
        raise ValueError(tr("请先选择已安装的游戏。", "Choose an installed game first."))
    text, entries = _read_agent(target)
    if entries.get("enabled", "false") not in ("false", "0"):
        atomic_write(target.ini_path, agent_setup.configure(text, {}))


def _current_dll(target):
    dll = target.plugin_dir / "er_echo.dll"
    bundled_dll = setup.payload_dir() / "shared/er_echo.dll"
    return dll.is_file() and sha256(dll.read_bytes()).digest() == sha256(bundled_dll.read_bytes()).digest()


def _options(role, tts, provider=None, share_transcript=False, listen="ptt"):
    if role not in (None, "scout", "guard"):
        raise ValueError("Unknown built-in role")
    if provider not in (None, "local", "console", "dsh", "mcode"):
        raise ValueError("Unknown companion provider")
    if role and provider not in (None, "console"):
        raise ValueError("Only the built-in console supports a role")
    if type(share_transcript) is not bool or share_transcript and provider != "dsh":
        raise ValueError("Only DSH supports optional transcript sharing")
    if type(tts) is not bool:
        raise ValueError("Expected a Windows speech switch")
    if listen not in ("ptt", "free", "wake") or (listen != "ptt" and not (
            share_transcript or provider == "console" or role)):
        raise ValueError("Continuous listening requires DSH sharing or a built-in voice role")
    options = ["--provider", provider] if provider else []
    if role:
        options.extend(["--role", role])
    if share_transcript:
        options.append("--share-transcript")
    if listen != "ptt":
        options.extend(["--listen", listen])
    if tts:
        options.append("--tts")
    return options


def _companion_args(grant):
    return ["--perception", grant.perception, "--slot", str(grant.slot),
            *(["--name", grant.name] if grant.name else [])]


def start(mode, target=None, *, role=None, tts=False, slot=None, name=None):
    """Independent test and manual consoles do not follow the game process."""
    if mode == "mic":
        return _start("echo_voice", "--ptt-test", "--asr", "sensevoice", console=True)
    options = _options(role, tts)
    if mode == "role":
        grant = selected(Access(False, Path(), DEFAULT_PORT), slot, name)
        if tts:
            options.append("sapi")
        options.extend(["--slots", str(grant.slot)])
        if grant.name:
            options.extend(["--name", grant.name])
        return _start("echo_voice", "--role-test", "--listen", "ptt", "--asr", "sensevoice",
                      "--share-transcript", "--ptt-diagnostics", "--player-subtitles", "console",
                      *options, console=True)
    if mode != "game" or not target:
        raise ValueError("Invalid voice session")
    require_single_player(target, setup.plan_launch(target.root))
    grant = access(target)
    if (not target.ini_path.is_file() or not grant.enabled or not _current_dll(target)
            or selected(grant, slot, name) != grant):
        raise ValueError(tr("请先退出游戏，点击「一键配置语音」更新并授权。",
                            "Exit the game and click Set up voice to update and authorize."))
    _validate_path(target, grant.directory)
    _check_key(grant.directory)
    _check_port(grant.port)
    options.extend(_companion_args(grant))
    return _start("tools.voice_session", "--port", str(grant.port), *options,
                  directory=grant.directory, console=True)


def launch_game(target, *, admin=False, me3_path=None, role=None, tts=False,
                provider=None, share_transcript=False, listen="ptt", perception=None,
                slot=None, name=None, log=print):
    """Launch once. Only a successful dispatch gets a game-bound voice process."""
    options = _options(role, tts, provider, share_transcript, listen)
    text_only = provider in ("dsh", "mcode") and not share_transcript
    plan = setup.plan_launch(target.root, admin=admin, me3_path=me3_path)
    if not plan.ok:
        raise SystemExit(plan.reason)
    require_single_player(target, plan)
    if not bundled():
        raise RuntimeError(tr("请使用完整语音版 ZIP。", "Use the complete Voice ZIP."))
    grant = access(target)
    requested = selected(grant, slot, name)
    _check_perception(perception)
    current = target.ini_path.is_file() and _current_dll(target)
    report = None
    if not grant.enabled or not current or grant.legacy_perception or grant != requested:
        # A normal installation only needs credentials and the [agent] entry.
        # For older plugins retain the exact loader, archive and game language.
        _, report = configure(target, log=log, authorize_only=current, text_only=text_only, slot=slot, name=name,
                              loader="me2" if plan.method == "me2-bat" else "me3", me3_path=me3_path)
        plan = setup.plan_launch(target.root, admin=admin, me3_path=me3_path)
        require_single_player(target, plan)
        grant = access(target)
        if (grant != replace(requested, enabled=True, legacy_perception=False) or not _current_dll(target)):
            raise RuntimeError(tr("语音授权未生效，请重新配置。", "Voice access did not apply. Set up voice again."))
    _validate_path(target, grant.directory)
    _check_key(grant.directory)
    _check_port(grant.port)
    options.extend(_companion_args(grant))
    game_dir = target.root if target.kind == setup.KIND_ME2 else target.game_dir
    if game_dir:
        options.extend(["--game-exe", str((game_dir / "eldenring.exe").resolve())])
    since = time.time_ns()
    setup.execute_launch(plan, log=log, require_closed=True)
    try:
        child = _start("tools.voice_session", "--port", str(grant.port), "--game-since-ns", str(since),
                       *options, directory=grant.directory, console=True, minimize=not text_only)
    except (OSError, RuntimeError) as exc:
        raise RuntimeError(tr("已发出游戏启动命令，但语音未启动。", "Game launch requested, but voice did not start.")
                           + f"\n{exc}") from None
    return child, report
