"""Local session controls. Only keyboard commands can expand a session's permissions."""
import asyncio
from dataclasses import replace
import json
import re

import voice_contract as wire
from agent.role import Role

_DEMO = {
    "scout": dict(name="小岚", mood="happy", pause_ms=160,
                  persona="你是小岚，轻快好奇的斥候。称呼玩家为队长。"),
    "guard": dict(name="岩舟", mood="calm", pause_ms=360,
                  persona="你是岩舟，沉稳寡言的守卫。称呼玩家为指挥官。"),
}
_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")


def profiles(args):
    from tools.voice_name import validate_name
    if args.roles:
        if args.roles.stat().st_size > 65536:
            raise ValueError("role file too large")
        roles = json.loads(args.roles.read_text("utf-8-sig"), object_pairs_hook=wire._unique)
    elif args.provider == "console" and not args.command:
        roles = _DEMO
    else:
        roles = {args.role or "default": {}}
    if type(roles) is not dict or not 1 <= len(roles) <= 32:
        raise ValueError("expected 1..32 local roles")
    for key, row in roles.items():
        if (not _ID.fullmatch(key) or type(row) is not dict
                or row.keys() - {"name", "persona", "voice", "mood", "rate", "pause_ms", "speech_context"}
                or "voice" in row and not wire.printable(row["voice"], 128)
                or "persona" in row and not wire.printable(row["persona"], 1024)
                or row.get("mood", "auto") not in ("auto", "neutral", "calm", "urgent", "happy", "sad")
                or not wire.integer(row.get("rate", 0), -10, 10)
                or not wire.integer(row.get("pause_ms", 0), 0, 3000)):
            raise ValueError("invalid local role")
        if "name" in row:
            validate_name(row["name"])
        if "speech_context" in row:
            # A local profile can name a few common recognition errors. These
            # cannot register wake words or enable sharing, a device or a slot.
            names = row["speech_context"]
            name = row.get("name", "")
            if (not re.fullmatch(r"[\u3400-\u9fff]{2,4}", name)
                    or type(names) is not list or len(names) > 8):
                raise ValueError("invalid speech context")
            for variant in names:
                validate_name(variant)
                if (not re.fullmatch(r"[\u3400-\u9fff]+", variant) or len(name) != len(variant)
                        or sum(a != b for a,b in zip(name, variant)) != 1):
                    raise ValueError("invalid spoken name")
    registered = [v for row in roles.values() for v in row.get("speech_context", [])]
    if (len(set(registered)) != len(registered)
            or set(registered).intersection(row.get("name") for row in roles.values())):
        raise ValueError("conflicting spoken names")
    if args.provider == "console" and not args.command and not roles.keys() <= _DEMO.keys():
        raise ValueError("custom console requires --command")
    if args.role is not None and args.role not in roles:
        raise ValueError("unknown role")
    if nickname := getattr(args, "name", None):
        # Only the user's chosen voice name is shared in the persona.
        # Game profile names remain local, and the slot still comes from grants.
        validate_name(nickname)
        key = args.role or next(iter(roles))
        row = roles[key]
        persona = row.get("persona", args.persona)
        if "name" in row:
            persona = persona.replace(row["name"], nickname)
        persona = f"你的名字是「{nickname}」。这是玩家对你的称呼。用“我”自称，用“你”称呼玩家。" + persona
        if not wire.printable(persona, 1024):
            raise ValueError("persona with nickname exceeds 1024 characters")
        roles = {**roles, key: dict(row, name=nickname, persona=persona)}
    return roles


class SessionOptions:
    def __init__(self, console):
        self.cli = console
        a = self.args = console.args
        self.roles = profiles(a)
        self.key = a.role or next(iter(self.roles))
        self.name = None
        self.peer = self.panel = None
        self.status = {}
        self.stamp = None
        self.started = False
        self.switching = None

    def role(self, mode, goal):
        return Role(self.args.slots, mode, goal,
                    self.roles[self.key].get("persona", self.args.persona),
                    tactical=(self.args.provider in ("dsh", "mcode") and mode in ("A", "C")
                              and self.args.slots != "all" and len(self.args.slots) == 1))

    def audio_settings(self, cfg):
        self.name = cfg.name
        return replace(cfg, name=self.roles[self.key].get("name", cfg.name))

    def speech_context(self):
        a = self.args
        if (a.provider != "console" or not a.share_transcript or a.context != "on"
                or self.cli.host.conversation not in ("B", "C")):
            return None
        aliases = self.roles[self.key].get("speech_context")
        return tuple(aliases) if aliases is not None else None

    def voice(self):
        row = self.roles[self.key]
        if self.cli.replies and (row or len(self.roles) > 1):
            self.cli.replies.set_role(voice=row.get("voice"), mood=row.get("mood", self.args.mood),
                                      rate=row.get("rate"), pause_ms=row.get("pause_ms", 0))

    def connect(self, command):
        from harness import create_provider
        a = self.args
        if a.panel_command:
            self.panel = create_provider("console", argv=command(a.panel_command),
                                         role=self.key, panel=True, on_status=self.changed)
        if a.provider == "console":
            self.peer = create_provider("console", argv=command(a.command), role=self.key,
                                        on_status=self.changed, on_control=self.control)
            return self.peer
        if a.provider != "local":
            return create_provider(a.provider, argv=command(a.command), model=a.model)
        return None

    def notebook(self):
        from agent.voice_pacts import Pacts
        from harness.experience import Journal
        from voice_store import directory
        provider = self.args.provider
        if self.peer:
            provider = "console-demo" if self.peer.demo else ("console", self.peer.argv)
        # Keep the original unnamed slot-2 notebook reachable. New bindings
        # never inherit that role's pacts or memories. Only the digest is used
        # for the folder name, never a player-supplied string.
        slot_key = self.args.slots
        nickname = getattr(self.args, "name", None)
        identity = self.key if slot_key == (2,) and not nickname else (self.key, slot_key, nickname)
        folder = directory(provider, identity, self.args.role_test)
        if self.peer:
            self.peer.journal = Journal(folder, self.args.role_test)
        free = self.args.provider == "dsh" and self.args.share_transcript and len(slot_key) == 1
        return Pacts(folder, self._display, free_available=free)

    def _display(self, state, message, **details):
        # Free text belongs solely on the local interactive console. Never
        # include phrases, observations or supplements in diagnostic events.
        if self.args.json:
            self.cli.report("notebook", dict(state=state, **details))
        else:
            self.cli.err.send(message)

    def _memory(self, action, arg):
        from harness.experience import describe, valid_note
        book, peer = self.cli.host.pacts, self.peer
        show = self._display
        if action == "/recent" and not arg:
            rows = [f"{k} · {describe(row)}" for k, row in book.recent.items()]
            show("recent", "\n".join(rows) or "暂无可保存的记录。", count=len(rows),
                 ids=list(book.recent))
            return
        if not peer or not peer.journal:
            show("unavailable", "共同经历需要支持 V4 的角色控制台。本地约定仍然可用。")
            return
        journal = peer.journal
        if action == "/memory" and arg in ("on", "off"):
            if arg == "on" and (self.cli.host.paused or not peer.memory_available):
                show("unavailable", "当前角色尚未连接或不支持共同经历，未启用。")
                return
            if peer.recalling:
                self.cli.host.clear_recall()
            if not peer.set_recall(arg == "on"):
                show("unavailable", "角色连接已变化，未启用。")
                return
            show("memory", "本次连接已允许在询问往事时向角色提供相关摘要和玩家补充。"
                 "使用外部模型时也会交给该模型。用 /memory off 停用。"
                 if peer.recalling else "已停用共同经历。已保存的记录可用 /memories 查看。",
                 enabled=peer.recalling)
            return
        if action == "/memories" and not arg:
            rows = journal.table.rows()
            lines = [f"{n} · {describe(row)}" for n, row in rows.items()]
            show("memories", "\n".join(lines) or "尚未保存共同经历。",
                 count=len(rows), ids=list(rows), enabled=peer.recalling)
            return
        value, _, note = arg.partition(" ")
        note = note.strip()
        if (not re.fullmatch(r"[1-9]\d{0,8}", value) or action not in ("/remember", "/correct", "/forget")
                or action == "/forget" and note or not valid_note(note)):
            raise ValueError("invalid memory command")
        n = int(value)
        if action == "/remember":
            if not peer.recalling:
                show("disabled", "共同经历未启用。用 /memory on 允许本次连接使用选中的摘要。")
                return
            if n not in book.recent:
                show("missing", "找不到该候选记录，请用 /recent 核对。")
                return
            key = journal.save(book.recent[n], note)
            if not key:
                show("conflict", "该经历已保存或已达 128 条上限。")
                return
            del book.recent[n]
            show("saved", f"已保存共同经历 {key}。用 /memories 查看，/forget {key} 删除。", id=key)
            return
        if not journal.table.change(n, dict(note=note) if action == "/correct" else None):
            show("missing", "找不到该共同经历。")
            return
        if peer.recalling:
            self.cli.host.clear_recall()
            peer.set_recall(True)
        if action == "/correct":
            show("corrected", f"已更新经历 {n} 的玩家补充，原始记录保留。", id=n)
        else:
            show("forgotten", f"已删除经历 {n}。", id=n)

    def _notebook_command(self, line):
        from voice_store import StoreError
        parts = line.split(maxsplit=1)
        action, arg = parts[0], parts[1] if len(parts) == 2 else ""
        try:
            if action == "/v4" and not arg:
                help_text = ("键入或按 F3 说「以后我喊救命就回来」起草。/agree 仅本场，/agree keep 保存模板。\n"
                             "/pacts 查看，/bind 编号 重绑，/revoke 放弃草案，/revoke 编号 撤销。\n"
                             "/recent 查看本次接管的近期记录。")
                if self.cli.host.pacts.free_available:
                    help_text += ("\n自由对话输入 /pacts on，试说「以后我喊月光就回来」。核对草案后 60 秒内键入 "
                                  "/agree，再说「口令月光」，由 DSH 判断是否归队。仅限本场，/pacts off 关闭。")
                if self.peer and self.peer.journal:
                    help_text += ("\n/memory on 允许角色在相关对话中读取选中摘要和补充。"
                                  "/remember 候选编号 [补充] 保存，/memories 查看，/correct 编号 [补充] 更正，"
                                  "/forget 编号 删除，/memory off 停用。")
                else:
                    help_text += "\n当前入口未接入跨局共同经历。"
                self._display("help", help_text)
            elif action in ("/pacts", "/agree", "/bind", "/revoke"):
                if action == "/pacts" and arg == "on" and (
                        not self.cli.speech or self.cli.speech.mode != "free"):
                    self._display("unavailable", "请先选择 DSH 自由对话并允许共享转写。")
                    return True
                self.cli.host.pacts.manage(self.cli.host, action, arg)
            elif action in ("/recent", "/memory", "/memories", "/remember", "/correct", "/forget"):
                self._memory(action, arg)
            else:
                return False
        except StoreError:
            self._display("storage_error", "无法读写本地记录，请检查文件或稍后重试。本场短令仍可用。")
        except ValueError:
            self._display("invalid", "用 /v4 查看格式。玩家补充限 60 个字，请使用纯文本。")
        return True

    def peers(self):
        return [p for p in (self.peer, self.panel) if p is not None]

    def notify(self, kind, data):
        if self.started:
            for peer in self.peers():
                peer.notify(kind, data)

    def flags(self):
        s, out = self.cli.speech, self.cli.replies
        return dict(paused=self.cli.host.paused, muted=bool(s and s.muted),
                    quiet=bool(out and out.quiet), replay=bool(s and s.waves))

    def sync(self, *, force=False):
        if not self.started or not self.peers() or self.cli.quit.is_set():
            return
        c, h = self.cli, self.cli.host
        settings = dict(slots=[t["slot"] for t in h.targets] if h.ready else [],
                        mode=h.role.mode, talk=h.conversation or "C",
                        listen=c.speech.mode if c.speech else "text", tts=self.args.tts, role=self.key)
        flags = self.flags()
        stamp = (h.epoch, settings, flags)
        if not force and stamp == self.stamp:
            return
        self.stamp = stamp
        for peer in self.peers():
            peer.bind(c.sid, h.epoch, **settings)
            peer.notify("session", flags)

    async def start(self):
        self.started = True
        self.sync()
        # Launch after the Bridge grants are known. Even a missing peer has
        # a bounded startup and continues retrying without owning game I/O.
        async def warmup(peer):
            try:
                await asyncio.wait_for(peer.warmup(), 2.5)
            except (OSError, TimeoutError, ValueError):
                self.cli.report("provider_error", dict(stage="panel" if peer is self.panel else "console"))
        await asyncio.gather(*(warmup(peer) for peer in self.peers()))

    def changed(self, data):
        if self.cli.quit.is_set():
            return
        key = "panel" if data["panel"] else "console"
        old = self.status.get(key, {})
        self.status[key] = data
        self.cli.report("channel", data)
        if key == "console" and old.get("state") in ("online", "busy") and data["state"] not in ("online", "busy"):
            self.cli.host.reset_provider()
        if data["state"] == "online" and self.started:
            peer = self.panel if data["panel"] else self.peer
            peer.notify("session", self.flags())

    def control(self, action):
        if self.cli.quit.is_set() or not self.started:
            return
        # No arbitrary commands, text injection, resume, or device activation.
        line = {"pause": "/hold", "quiet": "/quiet", "mute": "/mute",
                "skip": "/skip", "end": "/quit"}.get(action)
        if line:
            self.cli.input(line)

    def describe(self):
        h = self.cli.host
        return dict(mode=h.role.mode, goal=h.role.goal, conversation=h.conversation,
                    role=self.key, paused=h.paused, activity=h.activity(),
                    share_transcript=h.allow_speech_provider, practice=self.args.role_test,
                    speech_context=bool(self.cli.speech and self.cli.speech.gate.sensevoice_ptt
                                        and self.speech_context() is not None),
                    listen=self.cli.speech.mode if self.cli.speech else "text",
                    channels={k: v for k, v in self.status.items()})

    def _switched(self, task):
        if task.cancelled():
            return
        ok = not task.exception() and task.result()
        if task is self.switching and not self.cli.quit.is_set():
            self.sync()
            self.cli.report("listening" if ok else "rejected", self.cli.speech.mode if ok else "listen")

    def configure(self, line):
        c, h = self.cli, self.cli.host
        if self._notebook_command(line):
            return True
        fields = line.split()
        action = fields[0]
        if action not in ("/mode", "/conversation", "/role", "/listen", "/hold", "/resume", "/reconnect"):
            return False
        if action in ("/hold", "/resume", "/reconnect") and len(fields) == 1:
            if action == "/resume" and not h.paused and c.speech and c.speech.mic:
                return False  # Recover a disconnected microphone as in V1.
            if action == "/reconnect":
                h.reconfigure(reset=True)
            else:
                h.reconfigure(paused=action == "/hold")
        elif action == "/mode" and len(fields) in (2, 3):
            if self.args.role_test and fields[1:] != ["A"]:
                raise ValueError("preview only supports mode A")
            if self.args.provider == "local" and fields[1:] != ["A"]:
                raise ValueError("no decision provider")
            h.reconfigure(role=self.role(fields[1], fields[2] if len(fields) == 3 else None))
        elif action == "/conversation" and len(fields) == 2 and fields[1] in ("A", "B", "C"):
            h.reconfigure(conversation=fields[1])
        elif action == "/role" and len(fields) == 2 and fields[1] in self.roles:
            self.key = fields[1]
            h.reconfigure(role=self.role(h.role.mode, h.role.goal), reset=True)
            h.companion_name = self.roles[self.key].get("name", self.name)
            h.pacts = self.notebook()
            self.voice()
            if c.speech:
                name = self.roles[self.key].get("name", self.name)
                self.switching = c.speech.switch(c.speech.mode, name=name)
                self.switching.add_done_callback(self._switched)
        elif action == "/listen" and len(fields) == 2 and c.speech:
            if fields[1] not in ("text", "ptt", "wake", "open", "free"):
                raise ValueError("listen mode")
            self.switching = c.speech.switch(fields[1])
            self.switching.add_done_callback(self._switched)
            h.reconfigure(reset=True)
        else:
            raise ValueError("invalid switch")
        c.sync_epoch()
        self.sync()
        c.report("session", self.describe())
        return True
