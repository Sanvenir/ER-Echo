"""Developer-only V3.3 comparison. All commands except an explicit qwen run are local."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from voice_v33 import corpus


def dump(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf8")
    tmp.replace(path)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=["prepare", "sensevoice", "minicpm", "qwen", "report", "simulate",
                                         "sensevoice-stress", "minicpm-stress", "sensevoice-tail"])
    cli.add_argument("--work", type=Path, default=ROOT / "build/v33-qa")
    cli.add_argument("--port", type=int, help="already loaded local MiniCPM Chat worker")
    cli.add_argument("--passes", type=int, choices=range(1, 6), default=3, help="local only")
    cli.add_argument("--allow-upload-synthetic", action="store_true")
    cli.add_argument("--resume", action="store_true", help="local checkpoint after worker restart")
    args = cli.parse_args()
    if args.resume and not args.command.startswith("minicpm"):
        cli.error("--resume is only available for local MiniCPM")
    work = args.work.resolve()
    folder = work / "corpus"
    if args.command == "prepare":
        if folder.exists():
            cli.error("corpus already present")
        corpus.write(folder, asyncio.run(corpus.generate()))
    clips = corpus.read(folder)
    manifest = corpus.manifest(clips)
    digest = manifest["digest"]
    print(f'{len(clips)} clips, {manifest["ms"]} ms, {digest}', flush=True)
    if args.command == "prepare":
        return
    if args.command == "report":
        from voice_v33.report import generate
        generate(work, clips)
        return
    if args.command == "simulate":
        from voice_v33.replay import simulate
        results = asyncio.run(simulate(work, clips))
        dump(work / "simulation.json", results)
        for k in ("guard", "stress", "noise", "ambiguous"):
            rows = [r for r in results if r["group"] == k]
            print(k, len(rows), "with mock calls", sum(bool(r["writes"]) for r in rows))
        return
    if args.command == "qwen":
        if not args.allow_upload_synthetic:
            cli.error("requires separate consent and --allow-upload-synthetic")
        from voice_v33.cloud import run_cloud
        run_cloud(work, clips)
        return
    from voice_v33.local import MiniCPM, SenseVoice, run_local
    prime = clips[0].pcm if args.command.startswith("minicpm") else None
    if args.command.endswith("-stress"):
        from voice_v33.interference import variants
        clips = [trial for *_, trial in variants(clips)]
        digest = corpus.manifest(clips)["digest"]
        args.passes = 1
    if args.command == "sensevoice-tail":
        clips = list(corpus.release_pairs(clips))
        digest = corpus.manifest(clips)["digest"]
        args.passes = 1
    output = work / (args.command + ".json")
    checkpoint = None
    if args.resume:
        checkpoint = json.loads(output.read_text("utf8"))
        if (checkpoint.pop("digest") != digest or checkpoint.pop("engine") != args.command
                or len(checkpoint["rounds"]) > args.passes):
            cli.error("incompatible local checkpoint")
    elif output.exists():
        cli.error("preserve previous measurements, use a fresh --work directory")
    def save(data):
        dump(output, dict(engine=args.command, digest=digest, **data))
    factory = SenseVoice if args.command.startswith("sensevoice") else lambda: MiniCPM(args.port)
    run_local(factory, clips, args.passes, save, resume=checkpoint, prime=prime)


if __name__ == "__main__":
    main()
