"""Replay V3.3 SenseVoice results into the existing fake role tools, entirely offline."""
from . import corpus, interference, metrics
from .report import read


async def simulate(work, clips):
    from test_voice_transcript import Reading, magic
    from voice.live import Gate, Settings, directed

    main = read(work / "sensevoice.json")
    if main["engine"] != "sensevoice":
        raise ValueError("unexpected engine")
    runs = metrics.analyze(clips, main, corpus.manifest(clips)["digest"])
    cases = []
    for c, r in zip(clips, runs[0]["rows"], strict=True):
        if c.group == "control":
            tag = "noise"
        elif c.source in corpus.QUIET:
            tag = "guard"
        elif c.key in {"heal", "healing_sound", "wake_heal", "mix_heal_two", "mix_corrected", "recall"}:
            tag = "ambiguous"
        else:
            continue
        cases.append((c, tag, c.key, r["raw"]))

    if (work / "sensevoice-stress.json").is_file():
        secondary = read(work / "sensevoice-stress.json")
        variants = list(interference.variants(clips))
        if secondary["engine"] != "sensevoice-stress" or secondary["digest"] != corpus.manifest(
                [c for *_, c in variants])["digest"]:
            raise ValueError("unexpected stress comparison")
        for (_, _, original, trial), r in zip(variants, secondary["rounds"][0]["rows"], strict=True):
            if trial.key != r["key"]:
                raise ValueError("unexpected trial")
            if original.key in interference.GUARDS:
                cases.append((original, "stress", trial.key, r["text"]))

    results = []
    for c, tag, key, raw in cases:
        for hp in ((120, 750) if tag == "ambiguous" else (120,)):
            fixture = Reading()
            name = "小月" if c.group == "base" else "小岚"
            gate = Gate("ptt", Settings(engine="sensevoice", name=name), sensevoice_ptt=True)
            text, reason, _ = gate.hypotheses(((raw, None),), 0, 0)
            if reason == "unclear_name":
                text = directed(raw, name)[0]
            rec = dict(key=key, group=tag, hp=hp, reason=reason, gate=c.gate, writes=[], candidates=0)
            if c.gate and text:
                field = magic()
                field["player"]["hp"] = hp
                field["party"][1]["name"] = name
                await fixture.setup(dict(say="嗯。"), field=field)
                try:
                    await fixture.hear(text, near=reason == "unclear_name")
                    rec.update(writes=[m["tool"] for m in fixture.tools.writes],
                               candidates=sum(len(q["view"]["actions"]) for q in fixture.inputs))
                finally:
                    await fixture.host.close()
            results.append(rec)
    return results
