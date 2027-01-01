"""Run inside the supplied interpreter. No live microphone, speaker or game access."""
import asyncio
from contextlib import closing
import json
import sys

from voice import asr, sensevoice


async def _audio():
    from voice.capture import devices
    from voice.render import output_devices, SapiSynth

    result = dict(inputs=[], outputs=[], voices=[], chinese_voice=False)
    try:
        result["inputs"] = [d["name"] for d in devices()]
        result["outputs"] = [d["name"] for d in await output_devices()]
    except OSError:
        pass
    synth = SapiSynth()
    try:
        result["voices"] = json.loads(await asyncio.wait_for(synth._request(list=True), 6))
        # Use the same zh-CN default as playback. Some installed voices are English only.
        pcm = await asyncio.wait_for(synth.synthesize(
            "一号", voice=None, rate=0, volume=55, mood="neutral"), 6)
        result["chinese_voice"] = bool(pcm)
    except (OSError, ValueError, asyncio.TimeoutError):
        pass
    finally:
        await synth.close()
    return result


def check(model_only):
    model = sensevoice.find_model()
    if not model:
        raise OSError("SenseVoice requires the complete Windows x64 voice bundle")
    with closing(asr.load("sensevoice", model)) as decoder:
        decoder.recognize(bytes(16000))
    result = dict(python=sys.version.split()[0], model="SenseVoice", device="CPU")
    if not model_only:
        result.update(asyncio.run(_audio()))
    return result


if __name__ == "__main__":
    print(json.dumps(check("--model-only" in sys.argv)))
