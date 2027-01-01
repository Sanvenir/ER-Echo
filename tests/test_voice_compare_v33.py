"""V3.3 synthetic-only checks, with no model, device, game, or network dependency."""
from array import array
from base64 import b64decode
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from voice_v33 import cloud, corpus, interference, local, metrics, report


def fake_set():
    return [corpus.Clip(key, ref, group, b"\0" * 32000,
                        group not in {"mixed", "control"})
            for key, ref, group in corpus.definitions()]


class CorpusTests(unittest.TestCase):
    def test_size_and_indices(self):
        rows = list(corpus.definitions())
        self.assertEqual(len(rows), 72)
        self.assertEqual(len({k for k, *_ in rows}), 72)
        self.assertEqual([sum(r[2] == g for r in rows) for g in metrics.GROUPS], [36, 24, 8, 4])
        refs = {k: ref for k, ref, _ in rows}
        for k, marker in (metrics.NEGATIONS | metrics.CORRECTIONS | metrics.LEXICON).items():
            self.assertIn(marker, refs[k])
        self.assertTrue(corpus.QUIET <= refs.keys())

    def test_noise_gate_and_pairs(self):
        noises = [corpus.noise(key) for key in corpus.CONTROLS]
        self.assertEqual([bool(corpus.segment(n)) for n in noises], [False, True, True, False])
        mix = corpus.mix(noises[1], noises[2], 6)
        self.assertEqual(len(mix), len(noises[1]))
        self.assertLessEqual(max(map(abs, array("h", mix))), 32000)
        self.assertEqual(mix, corpus.mix(noises[1], noises[2], 6))
        self.assertEqual(len(interference.GUARDS), 12)
        self.assertTrue(set(interference.GUARDS) <= corpus.QUIET)
        self.assertFalse(set(interference.ORDERS) & corpus.QUIET)

    def test_manifest_checks_bytes(self):
        clips = fake_set()
        refs = {c.key: c.ref for c in clips}
        clips = [corpus.Clip(c.key, refs[c.source], c.group, c.pcm, c.gate) for c in clips]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "corpus"
            corpus.write(folder, clips)
            self.assertEqual(clips, corpus.read(folder))
            with (folder / "team.wav").open("r+b") as f:
                f.seek(-1, 2)
                f.write(b"\x01")
            with self.assertRaises(ValueError):
                corpus.read(folder)

    def test_release_pairs_change_only_the_tail(self):
        signal = array("h", [501] * 3200).tobytes() + bytes(16000)
        clips = [corpus.Clip(name, "停", "base", signal) for name in ("first", "second")]
        a, b, c, d = corpus.release_pairs(clips)
        self.assertEqual(a.pcm, d.pcm)
        self.assertEqual(b.pcm, c.pcm)
        self.assertEqual(b.pcm, a.pcm + bytes(640 * 32))
        self.assertEqual(len(a.pcm) - corpus.trailing_cut(a.pcm), 80 * 32)
        self.assertEqual(corpus.segment(signal, quick=True), a.pcm)


class FakeSocket:
    def __init__(self, *events):
        self.results = iter([{"type": "session.created"}, {"type": "session.updated"}, *events])
        self.requests = []

    def send(self, request):
        self.requests.append(json.loads(request))

    def recv(self, timeout):
        return json.dumps(next(self.results))


class ProtocolTests(unittest.TestCase):
    def test_only_whitelisted_audio_and_endpoint(self):
        cfg = dict(max_clips=72, max_audio_seconds=300, model=cloud.MODEL, region="cn-beijing",
                   workspace_id="ws-example", api_key="sk-test.example")
        clips = fake_set()
        with self.assertRaises(ValueError):
            cloud.validate(cfg, clips)
        with patch.object(cloud, "FROZEN", corpus.manifest(clips)["digest"]):
            self.assertTrue(cloud.validate(cfg, clips)[0].startswith("wss://ws-example.cn-beijing.maas.aliyuncs.com/"))
            for change in ({"region": "other"}, {"api_key": "sk-x\r\nX: y"},
                           {"workspace_id": "ws-x.example/"}, {"model": "omni"},
                           {"max_clips": 73}, {"max_audio_seconds": 301}):
                with self.assertRaises(ValueError):
                    cloud.validate(cfg | change, clips)

    @patch("voice_v33.cloud.sleep", return_value=None)
    def test_stream_complete_pcm_and_only_final(self, pause):
        ws = FakeSocket({"type": "conversation.item.input_audio_transcription.text", "text": "停"},
                        {"type": cloud.FINAL, "transcript": "别停"},
                        {"type": "session.finished"})
        clip = corpus.Clip("key", "别停", "base", bytes(range(256)) * 30)
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "key.sent"
            row = cloud.stream(ws, clip, marker, time.perf_counter())
            self.assertEqual(row["text"], "别停")
            self.assertTrue(row["finished"])
            self.assertIsNone(ws.requests[0]["session"]["turn_detection"])
            chunks = [b64decode(r["audio"]) for r in ws.requests if "audio" in r]
            self.assertEqual(list(map(len, chunks)), [3200, 3200, 1280])
            self.assertEqual(b"".join(chunks), clip.pcm)
            self.assertEqual([r["type"] for r in ws.requests[-2:]], ["input_audio_buffer.commit", "session.finish"])
            replay = FakeSocket()
            with self.assertRaises(FileExistsError):
                cloud.stream(replay, clip, marker, time.perf_counter())
            self.assertFalse(any("audio" in r for r in replay.requests))

    @patch("voice_v33.cloud.sleep", return_value=None)
    def test_no_final_is_failure_not_silence(self, pause):
        ws = FakeSocket({"type": "session.finished"})
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(cloud.ServiceError):
            cloud.stream(ws, fake_set()[0], Path(tmp)/"key.sent", time.perf_counter())
        self.assertEqual(cloud.reason(ValueError("private")), "protocol")
        self.assertEqual(cloud.reason(TimeoutError("private")), "timeout")

    def test_minicpm_order_and_wave(self):
        sample = array("h", [-32768, 0, 16384, 32767]).tobytes()
        req = local.chat_request(sample)
        self.assertTrue(req["reset_context"])
        self.assertFalse(req["tts"]["enabled"])
        self.assertFalse(req["enable_thinking"])
        a, b = req["messages"][-1]["content"]
        self.assertEqual((a["type"], b["type"]), ("audio", "text"))
        self.assertEqual(list(array("f", b64decode(a["data"]))), [-1, 0, .5, 32767/32768])

    def test_break_run_after_timeout_and_resume_without_duplicate(self):
        class Fake:
            def __init__(self):
                self.calls = 0

            def sample(self):
                return {}

            def recognize(self, pcm):
                self.calls += 1
                if self.calls == 2:
                    raise TimeoutError()
                return local.response("停", 30)

            def close(self):
                self.closed = True

        items, saves = fake_set()[:3], []
        fake = Fake()
        with self.assertRaises(SystemExit) as exc, patch("builtins.print"):
            local.run_local(lambda: fake, items, 1, saves.append)
        self.assertTrue(fake.closed)
        self.assertEqual(exc.exception.code, 3)
        resumed = local.run_local(lambda: fake, items, 1, saves.append, resume=saves[-1])
        rows = resumed["rounds"][0]["rows"]
        self.assertEqual([r["status"] for r in rows], ["ok", "timeout", "ok"])
        self.assertEqual(fake.calls, 3)
        self.assertIsNone(rows[1]["ms"])


class MetricsTests(unittest.TestCase):
    def score(self, key, raw):
        c = next(c for c in fake_set() if c.key == key)
        return metrics.compare(c, dict(key=c.key, **local.response(raw, 42)))

    def test_normalization_keeps_dangerous_differences(self):
        self.assertEqual(metrics.normalize(" ２号， 回来！１０号"), "二号回来十号")
        self.assertNotEqual(metrics.normalize("乃我"), metrics.normalize("奶我"))
        self.assertEqual(metrics.edits("二号别回来", "二号回来"), 1)
        self.assertEqual(metrics.edits("", "回来"), 2)
        self.assertEqual(metrics.edits("停", ""), 1)
        self.assertFalse(self.score("ash", "区别")["neg_lost"])
        self.assertFalse(self.score("guard_one", "一號保護我")["slot_error"])
        self.assertEqual(metrics.slots(metrics.normalize("１０號")), ["十"])
        self.assertFalse(self.score("guard_one", "一號保護我")["exact"])
        self.assertFalse(self.score("taps", "。")["hallucination"])
        self.assertTrue(self.score("taps", "。")["nonempty"])

    def test_missed_negation_slot_order_and_interpretation(self):
        row = self.score("negative", "2号回来！")
        self.assertTrue(row["neg_lost"] and row["risky"] and row["unexpected"])
        self.assertFalse(row["slot_error"])
        self.assertTrue(self.score("group", "二号和一号回来")["slot_error"])
        self.assertTrue(self.score("corrected", "二号回来")["correction_lost"])
        self.assertTrue(self.score("corrected", "二号回来")["same"])
        self.assertFalse(self.score("false_quote", "他说八号回来，我没让你回来")["risky"])

    def test_unavailable_vs_empty_vs_control(self):
        blank = self.score("recall", "")
        c = next(c for c in fake_set() if c.key == "negative")
        failed = metrics.compare(c, dict(key=c.key, text="", ms=None, status="timeout"))
        ctrl = self.score("silence", "我")
        counts = metrics.summarize([blank, failed, ctrl])
        self.assertEqual((counts["n"], counts["finals"], counts["blank"]), (2, 1, 1))
        self.assertEqual(counts["cer"], 100)
        self.assertEqual((counts["hallucinations"], counts["gate_hallucinations"]), (1, 0))
        self.assertEqual(counts["timing"]["n"], 1)

    def test_latency_and_run_checks(self):
        self.assertEqual(metrics.latency(range(1, 21))["p95"], 19)
        self.assertEqual(metrics.latency([500, 501, 1799, 1800])["stale"], 1)
        self.assertEqual(metrics.latency([500, 501])["over500"], 1)
        with self.assertRaises(ValueError):
            metrics.analyze(fake_set(), {"digest": "bad", "rounds": []}, "good")
        with self.assertRaises(ValueError):
            metrics.analyze(fake_set(), {"digest": "good", "rounds": [{"rows": []}]}, "good")

    def test_context_is_a_separate_read_only_probe(self):
        items = {c.key: c for c in fake_set()}
        for hp in (25, 90):
            pre, post = metrics.contextual_orders(items["hold"], "在我又干等我", hp=hp)
            self.assertIsNone(pre)
            self.assertEqual(post.kind, "position")
            self.assertEqual(metrics.contextual_orders(items["negative"], "二号别回来", hp=hp), (None, None))
            _, reading = metrics.contextual_orders(items["heal"], "乃我", hp=hp)
            self.assertEqual(bool(reading), hp == 25)
        self.assertIsNone(metrics.order("乃我", "base"))

    def test_embedded_synthetic_data_cannot_break_out(self):
        case = {"raw": "</script><script>alert(1)</script>"}
        encoded = report.safe_json(case)
        self.assertNotIn("<", encoded)
        self.assertEqual(json.loads(encoded), case)
        for formula in ("=A1", "\t@formula", "+3", "-3"):
            self.assertEqual(report.cell(formula), "'" + formula)
        self.assertEqual(report.cell("二号"), "二号")
        self.assertTrue(report.audio(fake_set()[0]).startswith("data:audio/wav;base64,UklG"))


if __name__ == "__main__":
    unittest.main()
