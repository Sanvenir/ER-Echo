"""Headless ER Echo Setup entry for local Python 3.11+ and MCP hosts."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


SCRIPT = Path(__file__).resolve()
DEV = SCRIPT.name == "setup_agent.py" and SCRIPT.parent.name == "tools"
ROOT = SCRIPT.parents[1] if DEV else SCRIPT.parent
SHARED = ROOT if DEV else ROOT / "_internal/payload/shared"
MANIFEST = "ER-Echo.files.json"
PROTOCOL = "er-echo.setup/1"


class Problem(Exception):
    def __init__(self, code, fix):
        self.code, self.fix = code, fix


def load_setup():
    # A missing payload must not prevent the independent verify command.
    global setup, voice
    if not (SHARED / "tools/er_echo_setup.py").is_file():
        raise Problem("payload_missing", "完整解压到新目录，保留 _internal，再运行 verify。")
    for folder in (SHARED, SHARED / "tools"):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    import er_echo_setup as setup
    import setup_voice as voice


def local(value):
    path = Path(value)
    if path.drive.startswith("\\\\") or not path.is_absolute() or path.resolve().drive.startswith("\\\\"):
        raise Problem("local_path_required", "请提供本机绝对路径。")
    return path.resolve()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_manifest(folder):
    """Build step only. Include Qt and the installer itself, even if neither will run."""
    entries = {p.relative_to(folder).as_posix(): digest(p) for p in sorted(folder.rglob("*"))
               if p.is_file() and p != folder / MANIFEST}
    (folder / MANIFEST).write_text(json.dumps(entries, indent=2), encoding="utf-8")


def verify():
    try:
        files = json.loads((ROOT / MANIFEST).read_bytes())
        required = {"ER-Echo-Setup.exe", "ER-Echo-Agent.py", "AGENTS.md",
                    "_internal/payload/shared/er_echo.dll", "_internal/payload/shared/tools/er_echo_setup.py"}
        if not isinstance(files, dict) or not required <= files.keys():
            raise ValueError
        missing, changed = [], []
        for name, sha in files.items():
            rel = Path(name)
            if rel.anchor or ".." in rel.parts or ":" in name or not name:
                raise ValueError
            path = ROOT / rel
            try:
                if not path.resolve().is_relative_to(ROOT) or not path.is_file():
                    missing.append(name)
                elif digest(path) != sha:
                    changed.append(name)
            except OSError:
                missing.append(name)
    except (ValueError, TypeError, OSError, RuntimeError):
        raise Problem("manifest_invalid", "校验清单缺失或不可用，请重新解压发行包。") from None
    ok = not (missing or changed)
    return dict(ok=ok, checked=len(files), missing=missing, changed=changed,
                fix=None if ok else "请重新解压到新的本地目录。不要从其他版本单独复制 DLL。")


def runtime():
    # Explicit opt-in. No GUI, no writes to the user's game or Qt preferences.
    if not verify()["ok"]:
        raise Problem("package_damaged", "先运行 verify 定位损坏文件。")
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "qt.json"
        try:
            p = subprocess.run([ROOT / "ER-Echo-Setup.exe", "--selftest-runtime", report],
                               cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=45)
            result = json.loads(report.read_bytes())
            if p.returncode or not result.get("frozen") or result["platform"] != "offscreen":
                raise ValueError
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, AttributeError):
            raise Problem("runtime_failed", "Setup 无法完成 Qt 自检。检查系统运行库、文件权限和安全软件拦截记录。")
    return dict(ok=True, qt="offscreen")


def clients():
    try:
        from harness._launch import command
        return {name: Path(command(name, None)[0]).is_file() for name in ("dsh", "mcode")}
    except (OSError, ValueError, ImportError):
        return {"dsh": None, "mcode": None}


PLAYBACK = dict(
    key="tts", question="是否开启中文语音播报？",
    detail="开启后由 Windows 本机中文音色朗读队友回复。关闭时只看文字或字幕。播报不需要开麦。",
    yes="--tts", no="--no-tts")
TEAMMATE = dict(
    key="teammate", question="想让 AI 控制几号队友？要给这位队友取个昵称吗？",
    detail="首次默认一号，已有授权沿用原号位和昵称。用 --slot 指定 1 到 10 之间的一位队友。"
           "可选 --name 后接 2 到 16 个中英文字，避开号位和指令词。用 --clear-name 清除。"
           "昵称仅用作称呼，不修改游戏档案。",
    default_slot=1, optional=True)
TACTICS = "自由对话和唤醒续聊默认启用自主战术，即使没说话，战况变化也可能消耗模型额度。输入 /mode A 可关闭自主战术。"
PERCEPTION = "统一使用开阔感知，模型能看到玩家周围 35 米内未交战的敌人，可能提前发现隐藏敌人。"
LISTEN = dict(
    key="listen", question="想用哪种语音模式和队友说话？",
    detail="语音在本机识别，仅将转写文字和可见战况交给 DSH，可能产生模型用量。"
           "自由对话和唤醒续聊都会持续拾音，附近人声也可能被转写并分享。F2 静音或恢复。" + TACTICS,
    choices=[
        dict(value="free", label="自由对话（推荐）", detail="共享转写。持续拾音，无需按键或唤醒，默认启用自主战术。",
             args=["--share-transcript", "--listen", "free"]),
        dict(value="wake", label="唤醒续聊", detail="共享转写。持续拾音，叫队友昵称（默认「小月」）后可续聊，默认 15 秒。默认启用自主战术。",
             args=["--share-transcript", "--listen", "wake"]),
        dict(value="ptt", label="F3 按键说话（备用）", detail="仅按住 F3 时收音，松开后共享转写。",
             args=["--share-transcript", "--listen", "ptt"]),
    ])
INPUT = dict(LISTEN, question="是否共享语音转写给 DSH？请选择自由对话、唤醒续聊、F3 或仅文字。",
             choices=[*LISTEN["choices"], dict(value="text", label="仅文字（不共享转写）",
                      detail="键盘输入，不开麦。", args=["--no-share-transcript"])])
FOLLOW_UP = {"dsh": [INPUT, PLAYBACK], "mcode": [PLAYBACK]}


def detect():
    load_setup()
    games = []
    for folder in [*setup.find_game_dirs(), *setup.find_convergence_dirs()]:
        target = setup.probe(folder)
        if target.kind in setup.TARGET_EDITIONS:
            games.append(dict(game=str(target.root), edition=target.edition,
                              installed=(target.plugin_dir / "er_echo.dll").is_file()))
    return dict(ok=True, games=games, clients=clients(), python=sys.version.split()[0],
                perception="open", perception_note=PERCEPTION,
                connection_options=[
                    dict(id="setup", label="仅安装排障"),
                    dict(id="game", label="由当前客户端指挥队友", teammate=TEAMMATE,
                         detail=PERCEPTION + "单人可用 --slot 和 --name。明确授权多位才用 --slots 1 2，不同时设置昵称或角色对话。"),
                    dict(id="conversation", label="让客户端当一位队友的对话模型", teammate=TEAMMATE,
                         detail="角色输入和可见战况会交给所选客户端，可能产生模型用量。" + PERCEPTION,
                         next_step="选中后立即展示 follow_up 对应的问题。DSH 第一题必须列出自由对话、"
                                   "唤醒续聊、F3 和仅文字，第二题问中文播报。同轮询问 teammate 中的可选号位和昵称。"
                                   "等用户明确选择语音设置，不能代选。",
                         follow_up=FOLLOW_UP),
                ])


def doctor(game=None, me3=None, check_voice=False):
    load_setup()
    from setup_diagnostics import diagnose
    target = setup.probe(local(game)) if game else None
    result = diagnose(target, me3_path=local(me3) if me3 else None, check_voice=check_voice)
    result["clients"] = clients()
    return result


def single(game, me3=None, *, installed=False):
    target = setup.probe(local(game))
    if target.kind not in setup.TARGET_EDITIONS:
        raise Problem("unknown_game", "运行 detect 后指定原版 Game 或法魂 ConvergenceER 目录。")
    plan = setup.plan_launch(target.root, me3_path=me3)
    try:
        voice.require_single_player(target, plan)
    except ValueError:
        raise Problem("offline_only", "请切换到离线单人配置，停止 Seamless。") from None
    if installed and not plan.ok:
        raise Problem("launch_unavailable", "运行 doctor --game 检查加载器和插件，再用 setup 修复。")
    return target, plan


def access(target, *, multi=False):
    try:
        grant = voice.access(target, multi=multi)
        voice._validate_path(target, grant.directory)
        if grant.enabled:
            voice._check_key(grant.directory)
        return grant
    except ValueError:
        raise Problem("access_conflict", "请运行 doctor。保留已有自定义授权或损坏的凭据。"
                      "语音对话仅支持单人，多人授权改为单人需先明确关闭旧授权。") from None


async def play_mcp(game):
    """One client, one ephemeral local Bridge. No global endpoint or second daemon."""
    from bridge import agent_mcp
    from bridge.agent_server import Server
    from bridge.agent_state import Bridge

    target, _ = single(game, installed=True)
    grant = access(target, multi=True)
    if not (grant.enabled and target.ini_path.is_file() and voice._current_dll(target)):
        raise Problem("not_authorized", "确认目标后，先使用 setup --agent --apply 安装并授权队友。")
    key = bytes.fromhex((grant.directory / "game.key").read_text(encoding="ascii"))
    server = Server(Bridge(list(grant.slots), grant.perception), key, "mcp")
    try:
        await server.start(grant.port)
    except OSError:
        raise Problem("port_busy", "请先结束旧 Bridge、语音控制台或其他同端口会话。")
    try:
        await asyncio.to_thread(agent_mcp.main, endpoint=server.endpoint)
    finally:
        await server.close()


def listen_mode(args):
    if args.provider == "console" or (args.provider == "dsh" and args.share_transcript):
        return args.listen or "ptt"
    if args.provider == "local" and args.listen in (None, "ptt"):
        return "ptt"
    if args.listen is not None:
        raise Problem("invalid_options", "DSH 拾音需要 --share-transcript。内置示例可选模式，"
                      "local 仅支持 ptt，文字输入请省略 --listen。")
    return "off" if args.provider == "off" else "text"


def conversation(args):
    """Ask in the host UI, never block a shell or turn silence into consent."""
    if not args.agent and any(x is not None for x in (args.perception, args.slot, args.slots, args.name)):
        raise Problem("invalid_options", "设置队友或感知范围需要 setup --agent。")
    if args.slots is not None and (len(args.slots) < 2 or args.provider or args.name is not None):
        raise Problem("invalid_options", "多位队友请用 --agent --slots 1 2。语音、对话和昵称仅支持 --slot 单位队友。")
    if not args.provider:
        if args.tts is not None or args.share_transcript is not None or args.listen is not None:
            raise Problem("invalid_options", "请用 setup --agent --provider dsh 或 mcode 配置对话。")
        return {}
    if not args.agent or (args.provider != "dsh" and args.share_transcript):
        raise Problem("invalid_options", "角色对话需要 --agent，仅 DSH 支持分享转写。")
    # A saved launch may still mean PTT. A new setup must never turn a
    # generic "yes" to sharing into a choice of microphone mode.
    pending = []
    if args.provider == "dsh" and args.listen is None and args.share_transcript is not False:
        pending.append(LISTEN if args.share_transcript else INPUT)
    if args.tts is None:
        pending.append(PLAYBACK)
    if args.listen is not None and not args.share_transcript:
        raise Problem("invalid_options", "语音模式需要明确开启 DSH 转写共享。仅文字请用 --no-share-transcript。")
    if pending:
        return dict(ok=not args.apply, apply=False, provider=args.provider, teammate=TEAMMATE,
                    code="answers_required", pending_questions=pending,
                    next_step="请在本轮直接展示全部待答题和选项，并按 teammate 提示提供可选号位和昵称。不要代选或启动游戏。")
    listen = listen_mode(args)
    argv = [str(Path(sys.executable).resolve()), "-I", "-B", "-X", "utf8", str(SCRIPT),
            "launch", "--game", str(local(args.game)), "--provider", args.provider]
    if args.me3:
        argv.extend(["--me3", str(local(args.me3))])
    if args.share_transcript:
        argv.extend(["--share-transcript", "--listen", listen])
    if args.tts:
        argv.append("--tts")
    return dict(provider=args.provider, share_transcript=bool(args.share_transcript),
                tts=args.tts, listen=listen, launch_argv=argv)


def install(args, target, me3, choices):
    state = setup.loader_status(target.root, loader=args.loader, me3_path=me3)
    if target.kind == setup.KIND_ME3 and args.loader == "me2":
        raise Problem("loader_conflict", "法魂使用随附的 me3。")
    result = dict(ok=True, apply=args.apply, edition=target.edition, loader=state["preferred"],
                  preserve_profiles=target.ini_path.is_file(), authorize_agent=args.agent,
                  may_download_me3=target.kind == setup.KIND_ME2 and not state["me3"] and not me3
                  and (args.loader == "me3" or (args.loader == "auto" and not state["me2"])))
    result.update(choices)
    if args.agent:
        current = access(target, multi=not args.provider and args.slot is None and args.name is None)
        try:
            grant = voice.selected(current, args.slot, args.name, slots=args.slots)
        except ValueError:
            raise Problem("invalid_options", "号位须各不相同。昵称请用 2 至 16 个中英文字，避开号位和指令词。") from None
        result.update(slot=grant.slot, slots=list(grant.slots), name=grant.name,
                      previous_slots=list(current.slots) if current.enabled else [],
                      perception=grant.perception, perception_detail=PERCEPTION)
        if args.provider == "dsh" and choices.get("listen") in ("free", "wake"):
            result["tactics"] = TACTICS
    if args.apply:
        options = dict(log=lambda _: None, loader=args.loader, me3_path=me3)
        if args.agent:
            if grant.slot is None:
                options.update(slots=grant.slots)
            else:
                options.update(slot=grant.slot, name=grant.name)
            voice.configure(target, agent_only=True, **options)
        else:
            setup.install(str(target.root), managed=True, keep_profiles=True, **options)
        result["postcheck"] = doctor(args.game, me3)
        result["ok"] = result["postcheck"]["ok"]
    return result


def action(args):
    # Questions and read-only plans remain available during a game. Never
    # change the active installation or dispatch a second game.
    choices = conversation(args) if args.command == "setup" else {}
    if choices.get("pending_questions"):
        return choices
    me3 = local(args.me3) if getattr(args, "me3", None) else None
    target, plan = single(args.game, me3, installed=args.command == "launch")
    if args.apply and setup.game_running():
        raise Problem("game_running", "请先保存并正常退出游戏。")
    if args.command == "setup":
        return install(args, target, me3, choices)
    if args.command == "disable":
        grant = access(target, multi=True)
        if args.apply and grant.enabled:
            voice._check_port(grant.port)
            voice.disable(target)
        return dict(ok=True, apply=args.apply, previous_access=grant.enabled, key_preserved=True)

    provider = args.provider
    listen = listen_mode(args)
    if provider == "off" and (args.share_transcript or args.role or args.tts):
        raise Problem("invalid_options", "请先选择角色或语音提供程序。")
    if provider != "off":
        try:
            voice._options(args.role, args.tts, provider, args.share_transcript, listen=args.listen or "ptt")
        except ValueError:
            raise Problem("invalid_options", "仅 dsh 可分享外部转写，仅 console 支持 --role。")
        if provider in ("dsh", "mcode") and not clients()[provider]:
            raise Problem("client_missing", "未找到客户端，请按 AGENTS.md 安装并登录，再运行 detect。")
        grant = access(target)
        if args.apply:
            voice._check_port(grant.port)
    result = dict(ok=True, apply=args.apply, edition=target.edition, loader=plan.method,
                  provider=provider, external=provider in ("dsh", "mcode"),
                  microphone=listen not in ("text", "off"), listen=listen,
                  share_transcript=args.share_transcript, tts=args.tts,
                  will_authorize=provider != "off" and not grant.enabled)
    if provider != "off":
        result.update(slot=grant.slot, slots=list(grant.slots), name=grant.name,
                      perception=grant.perception, perception_detail=PERCEPTION)
        if provider == "dsh" and listen in ("free", "wake"):
            result["tactics"] = TACTICS
    if args.apply:
        if provider == "off":
            setup.execute_launch(plan, require_closed=True, log=lambda _: None)
        else:
            child, _ = voice.launch_game(target, me3_path=me3, provider=provider, role=args.role,
                                         tts=args.tts, share_transcript=args.share_transcript,
                                         listen=args.listen or "ptt",
                                         log=lambda _: None)
            result["session_pid"] = child.pid
        result["status"] = "dispatched"
    return result


def client_config(args):
    scope = args.scope
    name = "er_echo_" + scope
    argv = ["-I", "-B", "-X", "utf8", str(SCRIPT)]
    if scope == "game":
        if not args.game:
            raise Problem("game_required", "游戏控制配置需要 --game 指定已授权的安装。")
        target, _ = single(args.game, installed=True)
        grant = access(target, multi=True)
        if not target.ini_path.is_file() or not grant.enabled or not voice._current_dll(target):
            raise Problem("not_authorized", "确认目标后，先使用 setup --agent --apply。")
        argv.extend(["game-mcp", "--game", str(target.root)])
    else:
        if args.game:
            raise Problem("invalid_options", "只读排障配置无需绑定游戏。需要控制时请显式指定 --scope game。")
        argv.append("mcp")
    launch = dict(command=str(Path(sys.executable).resolve()), args=argv)
    if args.client == "dsh":
        config = [{"insert": [{"id": "mcp-server-" + name, "name": "@deepseek-ai/dsh-mcp-manager/server",
                               "config": dict(serverName=name, transport="stdio", **launch)}]}]
    elif args.client == "codex":
        config = (f"[mcp_servers.{name}]\ncommand = {json.dumps(launch['command'], ensure_ascii=False)}"
                  f"\nargs = {json.dumps(argv, ensure_ascii=False)}\n")
    else:
        config = dict(mcpServers={name: launch})
    result = dict(ok=True, scope=scope, client=args.client, config=config)
    if scope == "game":
        result.update(slot=grant.slot, slots=list(grant.slots), name=grant.name)
    if args.output:
        path = local(args.output)
        extensions = {"codex": (".toml",), "dsh": (".yml", ".yaml", ".json"),
                      "mcode": (".json",), "generic": (".json",)}
        if path.suffix.lower() not in extensions[args.client]:
            raise Problem("invalid_extension", "请使用 " + " 或 ".join(extensions[args.client]))
        data = config if isinstance(config, str) else json.dumps(config, ensure_ascii=False, indent=2) + "\n"
        with path.open("x", encoding="utf-8", newline="\n") as f:
            f.write(data)
        result["written"] = str(path)
        if args.client == "dsh":
            from harness._launch import command
            # DSH treats everything after the first web option as app arguments.
            result["start_argv"] = [command("dsh", None)[0], "web", "--patch", str(path),
                                    "--host", "127.0.0.1", "--port", "0"]
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Problem("invalid_arguments", "参数无效，请用 --help 查看用法。")


def arguments(argv):
    cli = Parser(description=__doc__, allow_abbrev=False)
    commands = cli.add_subparsers(dest="command", required=True)

    def add(name, description, game=False):
        p = commands.add_parser(name, help=description, allow_abbrev=False)
        if game:
            p.add_argument("--game", required=True, help="absolute path to Game or ConvergenceER")
        return p

    add("detect", "list local games and available ACP clients")
    add("verify", "check package files without loading Setup")
    add("runtime", "explicitly run the GUI's offscreen Qt self-test")
    diag = add("doctor", "diagnose an installation without changing it")
    diag.add_argument("--game")
    diag.add_argument("--me3")
    diag.add_argument("--voice", action="store_true", help="also load model and enumerate devices, no recording")
    add("mcp", "serve read-only Setup tools on stdio")
    add("game-mcp", "serve gameplay tools for the authorized slots, including writes", True)
    config = add("client", "generate a client fragment, never overwrite existing files")
    config.add_argument("--client", choices=("dsh", "mcode", "generic", "codex"), required=True)
    config.add_argument("--scope", choices=("setup", "game"), default="setup")
    config.add_argument("--game")
    config.add_argument("--output", help="new absolute filename, prints only if omitted")
    inst = add("setup", "preview installation or repair", True)
    inst.add_argument("--agent", action="store_true", help="authorize companions, initially slot 1")
    target = inst.add_mutually_exclusive_group()
    target.add_argument("--slot", type=int, choices=range(1, 11), help="a single companion slot")
    target.add_argument("--slots", nargs="+", type=int, choices=range(1, 11),
                        help="two or more distinct slots for game MCP only")
    naming = inst.add_mutually_exclusive_group()
    naming.add_argument("--name", help="optional spoken alias, 2 to 16 Chinese or English letters")
    naming.add_argument("--clear-name", dest="name", action="store_const", const="")
    # Old Agent setup snippets are still accepted. All use open perception.
    inst.add_argument("--perception", choices=("open", "shared"), help=argparse.SUPPRESS)
    inst.add_argument("--loader", choices=("auto", "me2", "me3"), default="auto")
    inst.add_argument("--provider", choices=tuple(FOLLOW_UP), help="prepare a single-companion conversation")
    inst.add_argument("--share-transcript", action=argparse.BooleanOptionalAction, help="share text from local ASR with DSH")
    inst.add_argument("--tts", action=argparse.BooleanOptionalAction, help="Windows Chinese speech playback")
    launch = add("launch", "preview an offline launch", True)
    launch.add_argument("--provider", choices=("off", "dsh", "mcode", "local", "console"), default="off")
    launch.add_argument("--role", choices=("scout", "guard"))
    launch.add_argument("--tts", action="store_true")
    launch.add_argument("--share-transcript", action="store_true", help="share text from local ASR with DSH")
    disable = add("disable", "preview disabling access and restoring legacy IPC", True)
    for cmd in (inst, launch):
        cmd.add_argument("--me3", help="absolute path to standalone me3.exe")
        cmd.add_argument("--listen", choices=tuple(item["value"] for item in LISTEN["choices"]),
                         help="DSH setup requires an explicit mode with --share-transcript. "
                              "Free and wake listen continuously and may share nearby speech. F2 mutes.")
    for cmd in (inst, launch, disable):
        cmd.add_argument("--apply", action="store_true", help="perform the operation; default is preview only")
    return cli.parse_args(argv)


def guarded(fn):
    # Never echo raw exceptions, ini contents, installation logs or user credentials.
    try:
        return fn()
    except Problem as exc:
        return dict(ok=False, code=exc.code, fix=exc.fix)
    except FileExistsError:
        return dict(ok=False, code="exists", fix="文件或目录已存在，保留原件。请检查并改用新文件名。")
    except PermissionError:
        return dict(ok=False, code="access_denied", fix="检查目录写入权限。不要关闭系统防护。")
    except (ImportError, SyntaxError):
        return dict(ok=False, code="module_missing", fix="使用 Python 3.11+ 运行 verify 检查完整性。")
    except (Exception, SystemExit):
        return dict(ok=False, code="operation_failed",
                    fix="运行 verify 和 doctor --game 检查包体与目标。若尝试过启动，请先检查游戏是否已运行。")


READ_TOOLS = {
    "setup_detect": ("List local game paths and DSH / MiniMax availability. No account access.", {}, detect),
    "setup_verify": ("Check files against the package manifest without starting Setup.", {}, verify),
    "setup_doctor": ("Diagnose installation, loader, DLL, AI and Agent state. Does not record or change files.",
                     {"game": {"type": "string", "description": "Absolute local Game or ConvergenceER path."}},
                     doctor),
}


def serve():
    # No generic CLI passthrough here. Remote callers cannot select --apply, a
    # program, an output path, game control, microphone or transcript sharing.
    initialized = ready = False
    for raw in sys.stdin.buffer:
        rid = None
        try:
            req = json.loads(raw)
            if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
                raise TypeError
            method = req["method"]
            if "id" not in req:
                if method == "notifications/initialized" and initialized:
                    ready = True
                continue
            if type(req["id"]) not in (int, str):
                raise TypeError
            rid = req["id"]
            params = req.get("params", {})
            if not isinstance(params, dict):
                raise TypeError
            if method == "initialize" and not initialized:
                version = params.get("protocolVersion")
                versions = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
                response = dict(protocolVersion=version if version in versions else versions[0],
                                serverInfo=dict(name="er-echo-setup", version="1.0"),
                                capabilities={"tools": {"listChanged": False}})
                initialized = True
            elif method == "ping":
                response = {}
            elif method == "tools/list" and ready:
                response = dict(tools=[dict(name=name, description=desc,
                                inputSchema=dict(type="object", properties=props, additionalProperties=False))
                                for name, (desc, props, _) in READ_TOOLS.items()])
            elif method == "tools/call" and ready:
                _, props, handler = READ_TOOLS[params["name"]]
                values = params.get("arguments", {})
                if not isinstance(values, dict) or values.keys() - props.keys() or not all(
                        isinstance(v, str) and v for v in values.values()):
                    raise TypeError
                with redirect_stdout(io.StringIO()):
                    data = guarded(lambda: handler(**values))
                response = dict(content=[dict(type="text", text=json.dumps(data, ensure_ascii=False))],
                                structuredContent=data, isError=not data["ok"])
            else:
                raise LookupError
            result = {"result": response}
        except (KeyError, TypeError):
            result = {"error": dict(code=-32602, message="Invalid request or arguments")}
        except (ValueError, RecursionError):
            result = {"error": dict(code=-32700, message="Parse error")}
        except LookupError:
            result = {"error": dict(code=-32601, message="Unsupported method or not initialized")}
        print(json.dumps(dict(jsonrpc="2.0", id=rid, **result), ensure_ascii=False), flush=True)


def run(args):
    if args.command == "verify":
        return verify()
    if args.command == "runtime":
        return runtime()
    if args.command == "mcp":
        return serve()
    if args.command == "detect":
        return detect()
    if args.command == "doctor":
        return doctor(args.game, args.me3, args.voice)
    load_setup()
    if args.command == "client":
        return client_config(args)
    if args.command == "game-mcp":
        return asyncio.run(play_mcp(args.game))
    return action(args)


def main(argv):
    sys.dont_write_bytecode = True
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    stdio = argv[:1] in (["mcp"], ["game-mcp"])
    if sys.version_info < (3, 11):
        result = dict(ok=False, code="python_version", fix="使用 Python 3.11 或更高版本，或包内解释器。")
    else:
        try:
            args = arguments(argv)
        except Problem as exc:
            result = dict(ok=False, code=exc.code, fix=exc.fix)
        else:
            if stdio:
                result = guarded(lambda: run(args))
                if result is None:
                    return 0
            else:
                with redirect_stdout(io.StringIO()):
                    result = guarded(lambda: run(args))
    print(json.dumps(dict(schema=PROTOCOL, **result), ensure_ascii=False), file=sys.stderr if stdio else sys.stdout)
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
