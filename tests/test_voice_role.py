"""Voice R. A fake clock, public M4 observations and fake providers only."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import voice_contract as wire
from agent.host import Stopped
from agent.replay import exchanges
from agent.role import Role, cast, focus, position
from agent.stdio import encode, history_lines
from agent.voice_host import VoiceHost
from test_role_history import record
from test_role_host import A1, A2, changed
from test_role_magic import A, B, C, MagicTools, magic
from test_role_reliability import full_party
from test_role_tactics import receipt


FOLLOW = "我要引怪，你在我右后方隔三米跟着"
PLAN = position("follow", -2, 2)
RECALL = dict(action="recall")


class VoiceFixture(unittest.IsolatedAsyncioTestCase):
    async def begin(self, *answers, role=A, field=None, provider=None, tools=None, **options):
        self.tools = tools or MagicTools(field or magic())
        self.log, self.inputs, self.now, self.index = [], [], 0., 0
        queue = list(answers)

        async def fake(request):
            wire.validate(request)
            self.inputs.append(deepcopy(request))
            if provider:
                return await provider(request)
            answer = queue.pop(0)
            if isinstance(answer, asyncio.Future):
                answer = await answer
            if isinstance(answer, Exception):
                raise answer
            return wire.respond(request, answer, at_ms=self.ms)

        self.host = VoiceHost(role, self.tools, fake, lambda k, d: self.log.append((k, d)),
                              sid="role", clock=lambda: self.now, timing=True, **options)
        self.addAsyncCleanup(self.host.close)
        await self.host.start()
        await asyncio.sleep(0)

    @property
    def ms(self):
        return int(self.now * 1000)

    async def tick(self, count=1):
        for _ in range(count):
            await self.host.step()
            await asyncio.sleep(0)

    def event(self, kind, **payload):
        return wire.event(kind, "role", self.index, self.host.epoch, at_ms=self.ms, **payload)

    def start_turn(self, source="text"):
        self.index += 1
        self.assertTrue(self.host.feed(self.event("start", source=source)))

    def say(self, text):
        self.start_turn()
        self.assertTrue(self.host.feed(self.event("final", text=text)))

    def out(self, kind):
        return [d for k, d in self.log if k == kind]

    def advance(self, seconds):
        self.now += seconds
        self.tools.field = changed(self.tools.field)
        self.tools.field["context"]["sample_ms"] += int(seconds * 1000)

    def low(self):
        self.tools.events("player_low_hp")
        self.tools.field["player"]["hp"] = 320


class VoiceTest(VoiceFixture):
    async def test_local_recall_only_second_then_review_verified_result(self):
        async def review(req):
            rows = req["view"]["history"]
            return wire.respond(req, dict(say="".join(history_lines(rows))), at_ms=self.ms)

        await self.begin(provider=review)
        self.say("二号回来")
        await self.tick()
        self.assertFalse(self.inputs or self.out("say"))
        write, = self.tools.writes
        self.assertEqual((write["tool"], write["arguments"]["targets"]), ("move", [A2]))
        self.assertEqual(self.out("voice_decision")[0]["source"], "local")
        key = write["arguments"]["request_id"]
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        await self.tick(2)
        self.say("刚才你做了什么")
        await self.tick(2)
        req, = self.inputs
        self.assertEqual((req["source"], req["turn"], req["view"]["actions"]), ("review", 1, []))
        self.assertEqual(self.out("voice_decision")[-1]["input_turn"], 2)
        self.assertIn("2 号的归队记录显示，已到达", self.out("say")[0])
        self.assertEqual(len(self.tools.writes), 1)
        raw = json.dumps(req)
        for private in (key, "Echo", "actor_id", "request_id", "task_id", "controller_id", "context"):
            self.assertNotIn(private, raw)

    async def test_feed_sequence_timestamps_abort_echo_and_duplicate(self):
        await self.begin()
        self.index = 1
        start = self.event("start", source="open")
        final = self.event("final", text="回来")
        for bad in (final, start | dict(at_ms=1), start | dict(sid="other"), start | dict(epoch=1),
                    start | dict(extra=0), start | dict(source="echo"), [], None, {"kind": []}):
            self.assertFalse(self.host.feed(bad))
        self.assertTrue(self.host.feed(start))
        self.assertFalse(self.host.feed(start))
        self.now = .1
        self.assertTrue(self.host.feed(self.event("partial", text="回来")))
        await self.tick()
        self.assertFalse(self.host.feed(final))
        self.assertFalse(self.host.feed(self.event("final", text="回来") | dict(text="X"*513)))
        self.assertTrue(self.host.feed(self.event("abort")))
        self.assertFalse(self.host.feed(self.event("final", text="回来")))
        self.assertFalse(self.host.feed(self.event("play", text="回来", part=1)))
        self.say("回来！")
        self.assertFalse(self.host.feed(self.event("final", text="回来")))
        self.assertFalse(self.host.feed(self.event("partial", text="回")))
        await self.tick()
        self.assertEqual(len(self.tools.writes), 1)
        await self.host.close()
        await self.host.close()
        self.assertFalse(self.host.feed(start | dict(turn=3, at_ms=self.ms)))

    async def test_chat_cannot_be_promoted_to_an_order(self):
        lines = ["别回来", "刚才我喊救命", "如果我说救命呢", "刚才我喊了回来", "别打这个",
                 "要是二号回来就好了", "以后我喊救命就回来", "我自己跟着", "/run 回来", "二号回来？",
                 "“回来”", "刚才你做了什么", "一号你在我右后方隔三米跟着"]
        await self.begin(*[RECALL for _ in lines])
        for text in lines:
            self.say(text)
            await self.tick(2)
            self.assertEqual(self.inputs[-1]["view"]["actions"], [])
        self.assertFalse(self.tools.writes)
        self.say("一号回来")
        await self.tick()
        self.assertFalse(self.tools.writes)

    async def test_late_reply_ignoring_cancellation_cannot_speak_or_move(self):
        for old in (PLAN, dict(say="迟到的台词")):
            blocked = asyncio.Event()
            cancelled = asyncio.Event()

            async def stubborn(req):
                try:
                    await blocked.wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    await blocked.wait()
                return wire.respond(req, old, at_ms=self.ms)

            await self.begin(provider=stubborn)
            self.say("我引怪，你绕到我右后方跟着")
            await self.tick()
            self.now = .18
            self.say("算了，回来")
            try:
                await asyncio.wait_for(self.tick(), .5)
                self.assertTrue(cancelled.is_set())
                self.assertEqual(self.out("voice_decision")[0]["elapsed_ms"], 0)
                self.assertIn("interrupted", self.out("discard"))
            finally:
                blocked.set()
            await self.tick(2)
            self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
            self.assertFalse(self.out("say"))
            self.assertEqual(len(self.inputs), 1)

    async def test_follow_budget_and_fresh_reconsideration(self):
        await self.begin(PLAN)
        self.say(FOLLOW)
        self.now = .08
        await self.tick()
        req, = self.inputs
        self.assertEqual((req["budget_ms"], req["at_ms"], req["text"]), (12000, 0, FOLLOW))
        self.assertEqual(req["view"]["actions"], [position("follow", -2, 0)])
        self.advance(8)
        await self.tick()
        write, = self.tools.writes
        self.assertEqual(write["arguments"]["context"], self.tools.field["context"])
        self.assertEqual(write["arguments"]["plan"], PLAN["plan"])
        self.assertEqual(len(self.out("reconsider")), 1)
        self.assertEqual(self.out("voice_decision")[0]["source"], "provider")
        self.assertEqual(self.out("voice_decision")[0]["elapsed_ms"], 8080)

    async def test_follow_requires_provider_authority_and_right_rear_offset(self):
        for answer in (position("hold", -2, 2), position("follow", -2, -1), position("follow", 2, 3),
                       dict(PLAN, slots=[1]), RECALL, {}):
            await self.begin(answer)
            self.say(FOLLOW)
            await self.tick(2)
            self.assertFalse(self.tools.writes, answer)
        await self.begin(PLAN)
        self.say(FOLLOW)
        await self.tick()
        self.advance(3)
        self.tools.field["abilities"]["position"] = False
        await self.tick()
        self.assertFalse(self.tools.writes)

    async def test_relative_follow_word_order_and_provider_chosen_offsets(self):
        for line, axes in (("帮我跟在左后边两米", (-1, -2)),
                           ("我来引怪，麻烦你在我身后偏右三米跟着我", (-3, 1)),
                           ("我先探路，你跟紧我，保持在右侧四米左右", (0, 4)),
                           ("请二号在我左边跟着", (0, -2)),
                           ("2号，帮我在左前方三米跟着走吧！", (1, -3))):
            with self.subTest(line=line):
                plan = position("follow", *axes)
                await self.begin(plan)
                self.say(line)
                await self.tick()
                self.advance(3.1)
                await self.tick()
                self.assertEqual(self.inputs[0]["text"], line)
                self.assertEqual(self.out("voice_decision")[0]["source"], "provider")
                write, = self.tools.writes
                self.assertEqual(write["arguments"]["targets"], [A2])
                self.assertEqual(write["arguments"]["plan"], plan["plan"])

    async def test_follow_counterexamples_have_no_actions_even_with_a_willing_model(self):
        lines = ("你不是说要跟在左后边两米吗", "如果你在我右后方跟着我", "他要你跟着我",
                 "我说过帮我跟在左后边两米", "一号说，二号跟在我左后边", "你别跟在左后边",
                 "我在你右后方跟着你", "跟在右后边的是谁", "要不要跟着我", "Echo跟在左后边",
                 "我来引怪，麻烦你不要在我身后偏右三米跟着我", "左边或右边跟着我",
                 "跟在左边还是右边", "假如我来引怪，麻烦你跟着我", "跟在后面？",
                 "跟着我前后左右", "我来引怪，如果有危险你再跟着我", "二号和三号在我右后方跟着")
        await self.begin(*(PLAN for _ in lines))
        for line in lines:
            self.say(line)
            await self.tick(2)
            self.assertEqual(self.inputs[-1]["view"]["actions"], [], line)
        self.assertFalse(self.tools.writes)

    async def test_formation_uses_bound_actors_not_identical_names_or_party_order(self):
        field = full_party()
        role = Role((10, 1, 2), "A")
        left = dict(position("follow", -1, -2), slots=[2])
        right = dict(PLAN, slots=[10])
        command = "我来引怪，二号跟在我左后边两米，十号在我右后方三米跟着"
        for answer in (dict(orders=[left, right]), dict(orders=[dict(left, slots=[1]), right]),
                       dict(orders=[dict(left, slots=[10]), dict(right, slots=[2])]), right):
            await self.begin(answer, role=role, field=field)
            self.say(command)
            await self.tick()
            self.advance(4.1)
            await self.tick()
            self.assertCountEqual(self.inputs[0]["view"]["actions"][0]["slots"], [2, 10])
            self.assertNotIn("同一档案", json.dumps(self.inputs, ensure_ascii=False))
            if answer == dict(orders=[left, right]):
                self.assertEqual([w["arguments"]["targets"] for w in self.tools.writes],
                                 [[A2], [dict(slot=10, actor_id="A10")]])
            else:
                self.assertFalse(self.tools.writes, answer)
        await self.begin(role=role, field=field)
        self.say("二号和十号回来")
        await self.tick()
        self.assertEqual(self.tools.writes[0]["arguments"]["targets"],
                         [dict(slot=10, actor_id="A10"), A2])
        await self.begin(role=role, field=field)
        self.say("二号和三号回来")
        await self.tick()
        self.assertFalse(self.tools.writes)

    async def test_new_input_during_dispatch_preserves_first_request_stops_next_group(self):
        tools = MagicTools(magic())
        writes = []

        async def call(tool, **args):
            if tool == "position":
                writes.append(args)
                self.say("二号回来")
            return await tools(tool, **args)

        plans = [dict(PLAN, slots=[slot]) for slot in (1, 2)]
        await self.begin(dict(orders=plans), role=Role((1, 2), "A"), tools=tools)
        self.host.call = call
        self.say("一号和二号在右后方跟着我")
        await self.tick(3)
        self.assertEqual(len(writes), 1)
        self.assertIn(writes[0]["request_id"], self.host.pending)
        self.assertEqual([w["tool"] for w in tools.writes], ["position", "move"])
        self.assertEqual([w["arguments"]["targets"] for w in tools.writes], [[A1], [A2]])

    async def test_control_change_drains_original_receipt_without_review_or_reissue(self):
        await self.begin({})
        self.say("回来")
        await self.tick()
        key, = self.host.pending
        self.tools.events("player_order")
        self.tools.field["context"]["control_seq"] += 1
        await self.tick()
        self.assertTrue(self.host.pending[key].detached)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        await self.tick()
        self.assertEqual(self.tools.calls[-1]["arguments"], dict(request_id=key))
        self.advance(.1)
        self.tools.entries = [record("move", "arrived", key=key, sample=self.tools.field["context"]["sample_ms"])]
        self.say("刚才你做了什么")
        await self.tick(2)
        self.assertEqual(self.inputs[0]["view"]["history"], [])
        self.assertEqual(self.inputs[0]["view"]["result"], [])
        self.assertEqual(len(self.tools.writes), 1)

    async def test_timeout_error_and_no_implicit_retry(self):
        for answer in (asyncio.get_running_loop().create_future(), TimeoutError(), ValueError(), OSError()):
            await self.begin(answer)
            self.say(FOLLOW)
            await self.tick()
            if isinstance(answer, asyncio.Future):
                self.advance(12)
            await self.tick(2)
            self.assertEqual(len(self.inputs), 1)
            self.assertFalse(self.tools.writes)
            self.say("回来")
            await self.tick()
            self.assertEqual(self.tools.writes[0]["tool"], "move")

    async def test_only_original_lock_and_observation_for_instant_actions(self):
        await self.begin(focus("force", "E1"), allow_speech_provider=True)
        original = self.tools.field["context"]
        self.start_turn("ptt")
        self.advance(.2)
        await self.tick()
        self.assertTrue(self.host.feed(self.event("final", text="打这个")))
        await self.tick(2)
        self.assertEqual(self.tools.writes[0]["arguments"]["context"], original)
        for change in ("redirect", "disappeared", "retargeted", "expired"):
            await self.begin(focus("force", "E2" if change == "redirect" else "E1"),
                             allow_speech_provider=True)
            self.start_turn("open")
            self.advance(.1)
            if change == "redirect":
                self.tools.field["player"]["enemy_id"] = "E2"
            elif change == "disappeared":
                self.tools.field["contacts"].pop(0)
            await self.tick()
            self.assertTrue(self.host.feed(self.event("final", text="打这个")))
            await self.tick()
            self.advance(2 if change == "expired" else .1)
            if change == "retargeted":
                self.tools.field["player"]["enemy_id"] = "E2"
            await self.tick()
            self.assertFalse(self.tools.writes, change)
        await self.begin(focus("weights", protect=0, assist=100))
        self.say("始终跟我转火")
        await self.tick(2)
        policy = self.tools.writes[0]["arguments"]["policy"]
        self.assertEqual((policy["mode"], policy["assist"], policy["enemy_id"]), ("weights", 100, None))
        self.assertEqual(self.inputs[0]["view"]["actions"][0]["policy"], policy)

    async def test_lock_changed_and_returned_during_utterance_is_ambiguous(self):
        await self.begin(focus("force", "E1"), allow_speech_provider=True)
        self.start_turn("open")
        self.tools.events("lock_changed", "lock_changed")
        await self.tick()
        self.assertTrue(self.host.feed(self.event("final", text="打这个")))
        await self.tick(2)
        self.assertFalse(self.tools.writes)

    async def test_hidden_contacts_do_not_change_public_request_or_wake_count(self):
        requests = []
        for name in ("wall_clear", "wall_hidden"):
            await self.begin({}, role=C, field=exchanges(name)[0][1]["data"])
            await self.tick(2)
            self.assertEqual(len(self.inputs), 1)
            requests.append(self.inputs[0])
        self.assertEqual(requests[0], requests[1])

    async def test_failed_poll_while_player_speaks_keeps_one_fifo(self):
        await self.begin(PLAN)
        self.say(FOLLOW)
        await self.tick(2)
        original, = self.host.pending
        self.advance(.6)
        busy = False

        async def slow(tool, **args):
            nonlocal busy
            self.assertFalse(busy)
            busy = True
            try:
                if tool == "get_actor":
                    self.assertEqual(args, dict(request_id=original))
                    self.say("算了，回来")
                    await asyncio.sleep(0)
                    self.advance(.5)
                    self.tools.answers.append(dict(ok=False, code="unknown_result"))
                return await self.tools(tool, **args)
            finally:
                busy = False

        self.host.call = slow
        await self.tick(2)
        self.assertEqual([c["tool"] for c in self.tools.writes], ["position", "move"])
        self.assertEqual(self.out("voice_decision")[-1]["elapsed_ms"], 500)
        self.assertIn(original, self.host.pending)

    async def test_abc_initial_low_silent_and_recovery(self):
        for role in (A, Role((2,), "B"), B, C):
            await self.begin({}, RECALL, role=role)
            await self.tick()
            self.low()
            await self.tick()
            self.advance(5)
            await self.tick()
            if role.proactive:
                self.assertEqual([d["action"] for d in self.out("voice_decision")], ["silent", "recall"])
                self.assertEqual([req["turn"] for req in self.inputs], [1, 2])
                self.assertEqual(self.inputs[1]["view"]["events"], ["player_low_hp"])
                self.assertTrue(all(r["source"] == "event" and not r["text"] for r in self.inputs))
                self.assertEqual(self.tools.writes[0]["arguments"]["context"], self.tools.field["context"])
            else:
                self.assertFalse(self.inputs or self.tools.writes)
            self.assertFalse(self.out("say"))
        for hp in (401, 900):
            await self.begin({}, RECALL, role=C)
            await self.tick()
            self.low()
            await self.tick()
            self.advance(2.1)
            self.tools.field["player"]["hp"] = hp
            await self.tick()
            self.assertIn("recovered", self.out("discard"))
            self.assertFalse(self.tools.writes)

    async def test_low_is_not_a_license_to_retimestamp_every_action(self):
        for answer in (cast(101, "player"), PLAN, focus("force", "E1")):
            field = magic()
            field["player"]["hp"] = 200
            await self.begin(answer, field=field, role=C)
            self.advance(2.2)
            await self.tick()
            self.assertFalse(self.tools.writes, answer)
        await self.begin(RECALL, role=C)
        self.advance(2)
        self.tools.field["player"]["hp"] = 200
        await self.tick()
        self.assertFalse(self.tools.writes)

    async def test_new_emergency_preempts_routine_deliberation_only(self):
        for player in (False, True):
            slow = asyncio.get_running_loop().create_future()
            await self.begin(slow, PLAN if player else RECALL, role=C)
            if player:
                self.say(FOLLOW)
                await self.tick()
            self.low()
            await self.tick(2)
            self.assertTrue(slow.cancelled())
            self.assertEqual(self.tools.writes[0]["tool"], "position" if player else "move")
            self.assertEqual(len(self.inputs), 2)

    async def test_boundary_rejects_queued_and_pending_decisions(self):
        for change in ("control_seq", "world_id", "actor", "grants", "perception", "player_order",
                       "gap", "role", "disconnected", "paused"):
            with self.subTest(change=change):
                await self.begin(PLAN)
                self.say(FOLLOW)
                await self.tick()
                self.advance(2.5)
                field = self.tools.field
                if change == "control_seq":
                    field["context"]["control_seq"] += 1
                elif change == "world_id":
                    field["context"]["world_id"] = "W3"
                elif change == "actor":
                    field["grants"][1] = field["party"][1]["target"] = dict(slot=2, actor_id="A4")
                elif change == "grants":
                    field["grants"] = [A1]
                elif change == "perception":
                    field.update(perception="party", contacts=[])
                elif change == "player_order":
                    self.tools.events("player_order")
                elif change == "gap":
                    self.tools.events("hit")
                    self.tools.page["data"]["gap"] = True
                elif change == "role":
                    self.host.role = Role((2,), "A", persona="新角色")
                elif change == "disconnected":
                    self.tools.page = dict(ok=False, code="disconnected")
                elif change == "paused":
                    field["control"] = "paused"
                if change in ("paused", "disconnected"):
                    with self.assertRaises(Stopped):
                        await self.tick()
                else:
                    await self.tick()
                self.assertGreater(self.host.epoch, 0)
                self.assertFalse(self.host.feed(wire.event("start", "role", 2, 0, source="ptt", at_ms=self.ms)))
                self.assertFalse(self.tools.writes or self.out("say"))

    async def test_unknown_write_only_polled_by_id_and_stop_owned_task(self):
        await self.begin()
        self.tools.answers.append(dict(ok=False, code="unknown_result"))
        self.say("回来")
        await self.tick()
        key, = self.host.pending
        self.say("回来")
        await self.tick()
        self.assertEqual(len(self.tools.writes), 1)
        self.advance(.6)
        self.tools.answers.append(receipt([A2], "running", "moving", 2))
        await self.tick()
        self.assertEqual(self.tools.calls[-1]["arguments"], dict(request_id=key))
        self.say("停")
        await self.tick()
        cancel = self.tools.writes[-1]
        self.assertEqual((cancel["tool"], cancel["arguments"]["cancel_id"]), ("cancel", key))

    async def test_mixed_cast_receipts_and_review_cannot_recast(self):
        field = magic()
        field["party"][0]["spells"] = deepcopy(field["party"][1]["spells"])
        heal = cast(101, "player")
        result = receipt([A1, A2], "completed", "effect_observed")
        result["data"]["outcomes"][1].update(state="failed", code="no_fp")
        await self.begin(heal, heal, dict(say="一号观察到了效果，二号蓝量不足。"),
                         field=field, role=Role((1, 2), "A"))
        self.tools.answers.append(result)
        self.say("你们奶我")
        await self.tick(2)
        self.say("刚刚为什么没奶上")
        await self.tick(2)
        req = self.inputs[-1]
        self.assertEqual((req["source"], req["view"]["actions"]), ("review", []))
        self.assertEqual([(h["slot"], h["code"]) for h in req["view"]["history"]],
                         [(1, "effect_observed"), (2, "no_fp")])
        self.assertFalse(self.out("say"))
        self.say("刚才你做了什么")
        await self.tick(2)
        self.assertEqual(self.out("say"), ["一号观察到了效果，二号蓝量不足。"])
        self.assertEqual(len(self.tools.writes), 1)

    async def test_history_fence_and_projection(self):
        await self.begin(dict(say="我还没到。"))
        self.tools.entries = [record("move", "arrived", slot=1, sample=8100),
                              record("move", "moving", sample=8600)]
        self.say("刚才你做了什么")
        await self.tick(2)
        self.assertEqual(self.inputs[0]["view"]["history"],
                         [dict(slot=2, kind="move", code="moving", age_ms=0)])
        self.tools.during_history = lambda f: f.update(changed(f, perception="party", contacts=[]))
        self.say("刚才你做了什么")
        await self.tick()
        self.assertEqual(len(self.inputs), 1)
        self.assertEqual(self.host.epoch, 1)

    async def test_pressure_ten_due_queries_yield_to_local_recall(self):
        team = Role("all", "C")
        plans = [dict(position("hold", 0, i - 5), slots=[i]) for i in range(1, 11)]
        await self.begin(dict(orders=plans), field=full_party(), role=team)
        await self.tick()
        self.assertEqual(len(self.host.pending), 10)
        self.advance(.6)
        self.say("十号回来")
        await self.tick()
        self.assertEqual(self.tools.calls[-1]["tool"], "move")
        self.assertEqual(self.tools.calls[-1]["arguments"]["targets"], [dict(slot=10, actor_id="A10")])
        self.assertEqual(self.tools.calls[-3]["arguments"]["timeout_ms"], 0)
        self.assertFalse(any(c["tool"] == "get_actor" for c in self.tools.calls))

    async def test_provider_cannot_mutate_request_or_reuse_old_identity(self):
        async def forge(req):
            req["view"]["actions"] = [RECALL]
            return wire.respond(req, RECALL, at_ms=self.ms)

        async def wrong(req):
            return wire.respond(req, PLAN, at_ms=self.ms) | dict(turn=17)

        for provider, text in ((forge, "别回来"), (wrong, FOLLOW)):
            await self.begin(provider=provider)
            self.say(text)
            await self.tick(2)
            self.assertFalse(self.tools.writes)
            self.assertIn("model_error", self.out("discard"))

    async def test_protect_event_and_low_recheck_must_still_be_authorized(self):
        for intent in (focus("weights"), focus("force", "E1"), position("hold", -1, 0),
                       position("follow", 0, 6), cast(101, "self")):
            await self.begin(intent, role=B)
            await self.tick()
            self.assertFalse(self.tools.writes, intent)
        await self.begin({}, RECALL, role=B)
        await self.tick()
        self.low()
        await self.tick()
        self.advance(5.2)
        self.tools.field["abilities"]["recall"] = False
        await self.tick()
        self.assertFalse(self.tools.writes)

    async def test_slow_chat_and_new_conversation_on_role_change(self):
        await self.begin(dict(say="还在。"), dict(say="旧台词"), {})
        self.say("今天累不累？")
        await self.tick()
        self.advance(9)
        await self.tick()
        self.assertEqual(self.out("say"), ["还在。"])
        self.say("还在吗？")
        await self.tick()
        self.host.role = Role((2,), "A", persona="另一名队友")
        await self.tick()
        self.say("刚才你做了什么？")
        await self.tick(2)
        self.assertEqual(self.out("say"), ["还在。"])
        self.assertEqual([r["epoch"] for r in self.inputs], [0, 0, 1])
        self.assertEqual(self.inputs[-1]["view"]["persona"], "另一名队友")

    async def test_queued_input_and_speech_drop_at_gap_or_takeover(self):
        for command in ("二号回来", FOLLOW):
            await self.begin()
            self.say(command)
            self.tools.events("player_order")
            await self.tick(2)
            self.assertFalse(self.tools.writes or self.inputs)
        await self.begin(dict(say="旧台词"))
        self.say("接下来怎么走？")
        await self.tick()
        self.tools.events("hit")
        self.tools.page["data"]["gap"] = True
        await self.tick(2)
        self.assertFalse(self.out("say"))

    async def test_history_read_interrupted_by_a_new_final(self):
        await self.begin()
        self.tools.during_history = lambda _: self.say("算了，回来")
        self.say(FOLLOW)
        await self.tick(2)
        self.assertFalse(self.inputs)
        self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])

    async def test_stdio_fake_provider_follow_recall_review(self):
        """No Bridge or port. Use the shared fixture as a real, persistent subprocess."""
        path = Path(__file__).resolve().parent / "fixtures/voice/role.py"
        with TemporaryDirectory(prefix="Voice R 假角色 ") as tmp:
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-B", "-S", str(path), cwd=tmp,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            seen, log = [], []

            async def provider(req):
                seen.append(req)
                child.stdin.write(encode(req))
                await child.stdin.drain()
                return wire.loads(await child.stdout.readline())

            tools = MagicTools(magic())
            host = VoiceHost(A, tools, provider, lambda k, d: log.append((k, d)), sid="pipe")

            async def text(turn, line):
                for kind, body in (("start", dict(source="text")), ("final", dict(text=line))):
                    self.assertTrue(host.feed(wire.event(kind, "pipe", turn, host.epoch, **body)))
                await host.step()
                if host.turn:
                    await asyncio.wait_for(host.turn.task, 4)
                    await host.step()

            try:
                await host.start()
                tools.answers.append(receipt([A2], "running", "following"))
                await text(1, FOLLOW)
                self.assertEqual(tools.writes[0]["arguments"]["plan"], PLAN["plan"])
                original, = host.pending
                tools.answers.append(receipt([A2], "completed", "arrived"))
                await text(2, "算了，回来")
                tools.events("result_changed", request_id=original)
                tools.answers.append(receipt([A2], "preempted", "superseded", 2))
                await host.step()
                self.assertFalse(host.pending)
                await text(3, "刚才你做了什么")
                self.assertEqual([(r["turn"], r["source"]) for r in seen], [(1, "player"), (2, "review")])
                self.assertEqual([w["tool"] for w in tools.writes], ["position", "move"])
                self.assertEqual([v for k, v in log if k == "say"], ["我到过你身边。"])
                self.assertEqual([v["source"] for k, v in log if k == "voice_decision"],
                                 ["provider", "local", "provider"])
            finally:
                await host.close()
                child.stdin.close()
                try:
                    await asyncio.wait_for(child.wait(), 3)
                except TimeoutError:
                    child.kill()
                    await child.wait()
            self.assertEqual(child.returncode, 0)
