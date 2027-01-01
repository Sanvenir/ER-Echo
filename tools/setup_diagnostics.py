"""Read-only, shareable Setup checks. Only fixed messages and selected facts leave here."""
from __future__ import annotations

import hashlib
import json

import er_echo_setup as setup
import setup_permissions as permissions
import setup_voice as voice
try:
    import voice_game
except (ImportError, SyntaxError):
    # Missing runtime files must still be reportable by the Setup doctor.
    voice_game = None


_AI = "script/096720_logic.luabnd.dcx"
_REQUIRED = (
    "shared/er_echo.dll", "shared/profiles/profile.example.json",
    "me2/config-er-echo.toml", "me2/plugin/launch-er-echo.bat",
    "me2/plugin/mod/script/talk/m00_00_00_00.talkesdbnd.dcx",
    f"me2/plugin/mod/{_AI}", f"me3/mod/{_AI}",
    *(f"tables/{edition}/er_echo_{table}.json" for edition in ("vanilla", "convergence")
      for table in ("equip", "magic")),
    *(f"shared/{name}" for name in setup.AGENT_FILES),
)
_EXTRACT = "退出托盘中的旧 Setup，将完整 ZIP 解压到个人文档的新文件夹，保留 _internal 后再运行。"
_INSTALL = "退出游戏和旧语音窗口，确认游戏目录后点「一键配置」。"
_SELECT = "选择含 eldenring.exe 的原版 Game 目录，或含 me3 和 mod 的法魂 ConvergenceER 目录。"


def _payload(report, issue):
    state = report["payload"]
    try:
        root = setup.payload_dir()
        extra = setup.voice_payload_files(root)
        files = (*_REQUIRED, *(f"shared/{name}" for name in extra))
        missing = [name for name in files if not (root / name).is_file()]
        private = any(p.name.lower() in setup.AGENT_PRIVATE_FILES for p in root.rglob("*"))
    except (OSError, SystemExit):
        issue("payload_unavailable", "无法读取 Setup 自带的安装文件。", _EXTRACT)
        return None
    state.update(complete=not missing and not private, voice_bundle=bool(extra), missing=missing)
    if missing:
        issue("payload_incomplete", "Setup 缺少安装所需文件。", _EXTRACT)
    if private:
        issue("payload_private_data", "安装包中混入了本机 Agent 私有文件。",
              "停止使用和分享此包，重新获取干净的 Setup ZIP。")
    return root


def _installed(target, payload, report, issue):
    vanilla = target.kind == setup.KIND_ME2
    plugin = target.plugin_dir
    state = report["installation"]
    state["ini"] = target.ini_path.is_file()
    for name, installed, source, label in (
        ("dll", plugin / "er_echo.dll", "shared/er_echo.dll", "插件 DLL"),
        ("ai_binder", plugin / ("mod" if vanilla else "command-ai") / _AI,
         ("me2/plugin/mod/" if vanilla else "me3/mod/") + _AI, "队友 AI 脚本包"),
    ):
        item = state[name] = {"present": installed.is_file(), "matches": None}
        if not item["present"]:
            if name == "dll" or state["dll"]["present"]:
                issue(f"{name}_missing", f"游戏目录缺少{label}。", _INSTALL)
        elif payload and (payload / source).is_file():
            with installed.open("rb") as current, (payload / source).open("rb") as original:
                item["matches"] = (hashlib.file_digest(current, "sha256").digest()
                                   == hashlib.file_digest(original, "sha256").digest())
            if not item["matches"]:
                issue(f"{name}_mismatch", f"已安装的{label}与本次 Setup 不一致。", _INSTALL)
    if state["dll"]["present"] and not state["ini"]:
        issue("ini_missing", "插件目录缺少 er_echo.ini。", _INSTALL)


def _launch(target, me3_path, report, issue):
    plan = setup.plan_launch(target.root, me3_path=me3_path)
    method = plan.method if plan.method in ("me2-bat", "me3", "me3-vanilla") else None
    report["launch"].update(ok=bool(plan.ok), method=method, seamless=bool(plan.seamless))
    if not plan.ok:
        status = setup.loader_status(target.root, me3_path=me3_path)
        if plan.code == "loader-missing" or not (status["me2"] or status["me3"]):
            fix = ("修复法魂整合包自带的 me3，确认选择 ConvergenceER 根目录。"
                   if target.kind == setup.KIND_ME3 else
                   "在高级设置选择独立 me3 并指定 me3.exe，或用「一键配置」安装便携版。")
            issue("loader_missing", "没有找到可用的模组加载器。", fix)
        if plan.code == "invalid-config":
            issue("launch_config_invalid", "加载器配置无效，或没有正确挂载 ER Echo。",
                  "备份并检查加载器配置文件的语法和模组条目，再点「一键配置」。")
        elif plan.code != "loader-missing" and (target.plugin_dir / "er_echo.dll").is_file():
            issue("launch_incomplete", "启动脚本或加载器配置不完整。", _INSTALL)
    try:
        voice.require_single_player(target, plan)
    except ValueError:
        issue("voice_seamless", "当前启动配置不支持语音指挥。",
              "切换到法魂普通离线单人配置，关闭 Seamless 后重试。")


_RECOVERY_REASONS = ("frame_timeout", "session_changed", "world_changed",
                     "not_granted", "disconnected", "unknown_result")
# Do not import the game protocol or read its schema while diagnosing a damaged payload.
_RECOVERY_TOOLS = getattr(voice_game, "RECOVERY_TOOLS", ())


def _read_status(path):
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(1025)
        if len(raw) > 1024:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        stamp = data.get("updated_at")
        return data if type(stamp) is int and 0 < stamp < 2**40 else None
    except (OSError, ValueError, RecursionError):
        return None


def _last_session(directory):
    """Local supervisor status is historical, never proof of a live connection."""
    data = _read_status(directory / "voice-status.json")
    if not data:
        return None
    state, reason, code = data.get("state"), data.get("reason"), data.get("exit_code")
    if (state not in ("waiting", "running", "reconnecting", "stopped", "failed")
            or reason not in ("waiting_for_party", "running", "user_stopped", "game_exited",
                              "game_timeout", "voice_error", "watch_error", *_RECOVERY_REASONS)
            or state == "reconnecting" and (reason not in _RECOVERY_REASONS or code is not None)
            or code is not None and (type(code) is not int or code not in (0, 1, 3))):
        return None
    return dict(state=state, reason=reason, updated_at=data["updated_at"], exit_code=code)


def _last_recovery(directory):
    """Expose only a bounded, fixed-vocabulary summary of the last reconnect."""
    data = _read_status(directory / "voice-recovery.json")
    return voice_game.recovery_item(data) if hasattr(voice_game, "recovery_item") else None


def _access(target, report, issue):
    state = report["voice"]
    try:
        grant = voice.access(target, multi=True)
    except ValueError:
        issue("voice_config_conflict", "现有 Agent 授权与助手预设不兼容，或配置无效。",
              "保留自定义配置的备份，检查 [agent] 是否重复。改用助手时退出游戏，关闭旧授权再配置。")
        return
    state.update(authorized=grant.enabled, port=grant.port,
                 slot=grant.slot if grant.enabled else None, slots=list(grant.slots) if grant.enabled else [],
                 named=bool(grant.name),
                 perception=grant.perception if grant.enabled else None)
    if grant.slot is None:
        issue("voice_multiple_slots", "多队友授权适用于游戏 MCP。语音对话仅支持单人。",
              "仅用游戏 MCP 可保留当前设置。改用语音对话时，请先关闭多号位授权，再选择一位队友。",
              "warning")
    try:
        voice._validate_path(target, grant.directory)
        if grant.enabled or grant.directory.exists():
            voice._check_key(grant.directory)
            state["credentials_valid"] = True
            state["last_session"] = _last_session(grant.directory)
            state["last_recovery"] = _last_recovery(grant.directory)
            state["recovery_history"] = (voice_game.recovery_history(grant.directory)
                                         if hasattr(voice_game, "recovery_history") else [])
    except (OSError, ValueError):
        state["credentials_valid"] = False
        issue("voice_credentials_invalid", "本机 Agent 私有目录或凭据不可用。",
              "退出游戏，按语音教程备份当前安装的私有目录，关闭授权后重新配置。不要分享凭据。")
    try:
        voice._check_port(grant.port)  # exclusive bind and immediate close, never listen
        state["port_available"] = True
    except (OSError, RuntimeError):
        state["port_available"] = False
        issue("voice_port_busy", f"本机端口 {grant.port} 已占用或不可用。",
              "保留正在使用的会话。需要重新启动时，先关闭旧语音、Bridge、Director 或导表工具。",
              "warning")


def _environment(report, issue):
    if not report["payload"]["complete"]:
        return
    if not report["payload"]["voice_bundle"]:
        issue("voice_bundle_missing", "此包没有内置语音运行库。", "下载完整语音版 Setup ZIP 并解压。")
        return
    try:
        result = voice.check_environment()
        if (result.get("model") != "SenseVoice" or type(result.get("chinese_voice")) is not bool
                or any(not isinstance(result.get(k), list) for k in ("inputs", "outputs"))):
            raise ValueError
    except (OSError, ValueError, RuntimeError, AttributeError, SystemExit):
        issue("voice_runtime_failed", "内置 Python 或语音模型未通过检查。",
              "重新解压完整语音包，必要时在「语音助手」修复 VC++ x64，再点「检查环境」。")
        return
    report["voice"]["environment"] = dict(model="SenseVoice", inputs=len(result["inputs"]),
                                          outputs=len(result["outputs"]),
                                          chinese_voice=result["chinese_voice"])
    if not result["inputs"]:
        issue("voice_no_input", "未检测到录音设备。",
              "在「语音助手」检查麦克风权限，再到声音设置选择并测试输入设备。")
    if not result["outputs"]:
        issue("voice_no_output", "未检测到播放设备。", "在声音设置检查默认输出，或暂时使用字幕。", "warning")
    if not result["chinese_voice"]:
        issue("voice_no_chinese_tts", "Windows 中文播音不可用，仍可使用文字反馈。",
              "在「语音助手」点「添加音色」，安装简体中文桌面语音后再检查。", "warning")


def diagnose(target: setup.Target | None = None, *, me3_path=None, check_voice=False) -> dict:
    """Do not include paths, commands, exception messages, device names or user content."""
    report = dict(issues=[], payload=dict(complete=False, voice_bundle=False), game_running=None,
                  permissions={}, target=dict(recognized=False), launch={}, installation={},
                  voice=dict(authorized=None, credentials_valid=None, port_available=None, environment=None))

    def issue(code, message, fix, severity="error"):
        report["issues"].append(dict(code=code, severity=severity, message=message, fix=fix))

    payload = _payload(report, issue)
    report["game_running"] = setup.game_running()
    if report["game_running"]:
        issue("game_running", "游戏正在运行。", "需要更新插件或修改授权时，先在游戏中保存并正常退出。", "info")
    report["permissions"]["low_integrity"] = permissions.is_low_integrity()
    if report["permissions"]["low_integrity"]:
        issue("low_integrity", "当前 Setup 在低完整性环境中，可能无法写入用户数据。", _EXTRACT)
    if target is None:
        issue("target_not_selected", "未选择目标，已跳过游戏安装和授权检查。", _SELECT, "warning")
    else:
        try:
            current = setup.probe(target.root)
            if (current.kind not in setup.TARGET_EDITIONS or current.kind != target.kind
                    or current.root.resolve() != target.root.resolve()):
                issue("target_unrecognized", "所选目录无效或与游戏版本不一致。", _SELECT)
            else:
                report["target"].update(recognized=True, edition=setup.TARGET_EDITIONS[current.kind])
                blocked = permissions.blocked_install_path(current) is not None
                report["permissions"]["install_blocked"] = blocked
                if blocked:
                    issue("install_access_denied", "当前账户没有所需的安装目录写入权限。",
                          "确认游戏已退出，检查安装目录权限，使用有权管理该游戏的 Windows 账户运行。")
                _installed(current, payload, report, issue)
                _launch(current, me3_path, report, issue)
                _access(current, report, issue)
        except (OSError, ValueError, RuntimeError, SystemExit):
            issue("target_read_failed", "无法读取目标目录或安装配置。", "检查目录访问权限后重新选择游戏目录。")
    if check_voice:
        _environment(report, issue)
    report["ok"] = not any(item["severity"] == "error" for item in report["issues"])
    return report
