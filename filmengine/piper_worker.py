"""Speaks a list of lines with Piper. Run by piper_voices.py inside Piper's own Python."""

import json
import os
import sys
import wave

from piper import PiperVoice, SynthesisConfig

jobs = json.load(sys.stdin)
loaded = {}
for job in jobs:
    voice = loaded.get(job["model"])
    if voice is None:
        voice = loaded[job["model"]] = PiperVoice.load(job["model"])
    config = SynthesisConfig(length_scale=voice.config.length_scale / job["speed"])
    temp = job["path"] + ".part"
    with wave.open(temp, "wb") as out:
        voice.synthesize_wav(job["text"], out, syn_config=config)
    os.replace(temp, job["path"])
    print("done", flush=True)
