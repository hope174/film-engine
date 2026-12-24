"""Turning lines of text into speech with Edge TTS, or with a Windows (SAPI)
voice such as Microsoft David, the voice many screen readers use, or with a
local voice that runs on this computer.

Every spoken line is cached by its voice, words and settings, so making a
film again only fetches lines that changed.
"""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time

import edge_tts

from . import local_voices, piper_voices
from .audio import NO_WINDOW
from .errors import FilmError
from .paths import ROOT, TTS_CACHE_DIR
from .voices import SAPI_PREFIX

MAX_AT_ONCE = 8
EARLY_SECONDS = 120   # the longest a film waits for lines that are already being fetched
RETRIES = 5  # the voice service sometimes drops a request; waiting and asking again fixes it
SILENT_RETRIES = 15  # it also sometimes sends back silence for a line that works the next time


def _clamp(value, low, high):
    return max(low, min(high, int(value)))


def speech_settings(rate, pitch):
    return f"{_clamp(rate, -90, 200):+d}%", f"{_clamp(pitch, -100, 100):+d}Hz"


def cache_path(voice, text, rate, pitch, feeling=None):
    if voice.startswith(local_voices.PREFIX):  # local voices have no speed or pitch setting
        return TTS_CACHE_DIR / f"{local_voices.cache_key(voice, text, feeling or 'neutral')}.wav"
    rate_s, pitch_s = speech_settings(rate, pitch)
    if voice.startswith(piper_voices.PREFIX):  # Piper voices have a speed setting but no pitch
        key = hashlib.sha1(f"{voice}|{rate_s}|{text}".encode("utf-8")).hexdigest()[:20]
        return TTS_CACHE_DIR / f"{key}.wav"
    key = hashlib.sha1(f"{voice}|{rate_s}|{pitch_s}|{text}".encode("utf-8")).hexdigest()[:20]
    return TTS_CACHE_DIR / (f"{key}.wav" if voice.startswith(SAPI_PREFIX) else f"{key}.mp3")


async def _speak(text, voice, rate, pitch, path, gate):
    rate_s, pitch_s = speech_settings(rate, pitch)
    async with gate:
        last_error = None
        failures = silences = 0
        while failures < RETRIES:
            temp = path.with_suffix(f".{os.getpid()}.part")   # a film being checked and one being made may want the same line
            try:
                await edge_tts.Communicate(text, voice, rate=rate_s, pitch=pitch_s).save(str(temp))
                os.replace(temp, path)
                return None
            except edge_tts.exceptions.NoAudioReceived:
                silences += 1
                if silences >= SILENT_RETRIES or not any(c.isalnum() for c in text):
                    return f'The voice made no sound for "{text}". Check the line has real words in it.'
                await asyncio.sleep(0.5)
            except Exception as e:  # network trouble: wait and try again
                if path.exists():   # another film maker has just fetched the same line
                    return None
                last_error = e
                failures += 1
                await asyncio.sleep(2.0 * failures)
            finally:
                if temp.exists():
                    temp.unlink()
        return f"Couldn't reach the Microsoft voice service ({last_error}). Check the internet connection."


async def _speak_all(jobs, progress):
    gate = asyncio.Semaphore(MAX_AT_ONCE)

    async def one(job):
        error = await _speak(*job, gate)
        progress()
        return job, error

    return await asyncio.gather(*(one(j) for j in jobs))


def _early_lock():
    """An open file that only one program at a time can have, or None if another has it. Windows lets go of it by itself if
    the program that has it ends in any way."""
    import msvcrt

    TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    file = open(TTS_CACHE_DIR / "early.lock", "a+b")
    try:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        return file
    except OSError:
        file.close()
        return None


def wait_for_early(seconds=EARLY_SECONDS):
    """Wait while the voices of a film are being fetched early, so that no line is asked for twice. Returns the lock,
    or None if it took too long, or this computer has no such locks. Closing it, or forgetting it, lets others in."""
    until = time.monotonic() + seconds
    try:
        while (file := _early_lock()) is None and time.monotonic() < until:
            time.sleep(0.2)
        return file
    except (ImportError, OSError):
        return None


def speak_early(requests):
    """Fetch the lines that come from the voice service and aren't saved yet. Trouble is left for the make to explain."""
    lock = wait_for_early()
    if lock is None:
        return
    with lock:
        online = [r for r in requests if not r[1].startswith((SAPI_PREFIX, local_voices.PREFIX, piper_voices.PREFIX))]
        try:
            synthesize(online)
        except FilmError:
            pass


def start_early(script_path):
    """Begin speak_early for a film in a program of its own, and don't wait for it."""
    start = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "filmengine"]
    try:
        subprocess.Popen(start + ["speak-early", str(script_path)], cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except OSError:
        pass   # the make fetches them


SAPI_SCRIPT = r"""
Add-Type -AssemblyName System.Speech
$jobs = Get-Content -Raw -Encoding UTF8 $args[0] | ConvertFrom-Json
foreach ($job in $jobs) {
    $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $s.SelectVoice($job.voice)
    $s.Rate = $job.rate
    $s.SetOutputToWaveFile($job.path)
    $s.Speak($job.text)
    $s.Dispose()
}
"""


def _speak_sapi(jobs):
    """All Windows-voice lines in one PowerShell run. SAPI has no pitch setting."""
    job_file = TTS_CACHE_DIR / "sapi-jobs.json"
    script_file = TTS_CACHE_DIR / "sapi-speak.ps1"
    job_file.write_text(json.dumps([
        {"voice": voice[len(SAPI_PREFIX):], "rate": _clamp(round(rate / 10), -10, 10),
         "path": str(path), "text": text}
        for text, voice, rate, pitch, path in jobs]), encoding="utf-8")
    script_file.write_text(SAPI_SCRIPT, encoding="utf-8")
    result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                             "-File", str(script_file), str(job_file)], capture_output=True, text=True,
                            creationflags=NO_WINDOW)
    missing = [job for job in jobs if not job[4].exists()]
    if missing:
        raise FilmError(f'The Windows voice could not say "{missing[0][0]}".\n{result.stderr.strip()[:500]}')


def synthesize(requests, progress=lambda done, total: None, warn=lambda message: None):
    """requests: list of (text, voice, rate, pitch), plus a feeling for local voices.
    Returns {request: audio file path}."""
    TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    paths = {r: cache_path(r[1], r[0], *r[2:]) for r in requests}
    new = [r for r in dict.fromkeys(requests) if not paths[r].exists()]
    local = {paths[r]: (r[0], r[1], (r[4] if len(r) > 4 else None) or "neutral", paths[r])
             for r in new if r[1].startswith(local_voices.PREFIX)}
    todo = [(r[0], r[1], r[2], r[3], paths[r]) for r in new if not r[1].startswith(local_voices.PREFIX)]
    piper = [(job[0], job[1], job[2], job[4]) for job in todo if job[1].startswith(piper_voices.PREFIX)]
    todo = [job for job in todo if not job[1].startswith(piper_voices.PREFIX)]
    windows = [job for job in todo if job[1].startswith(SAPI_PREFIX)]
    online = [job for job in todo if not job[1].startswith(SAPI_PREFIX)]
    if windows:
        _speak_sapi(windows)
    done = [0]
    total = len(online) + len(local) + len(piper)

    def tick():
        done[0] += 1
        progress(done[0], total)

    if piper:
        piper_voices.speak(piper, tick)
    if local:
        for text in local_voices.speak(list(local.values()), tick):
            warn(f'Please listen to this line, it may not have come out right: "{text}"')
    if online:
        results = asyncio.run(_speak_all(online, tick))
        errors = [error for _, error in results if error]
        if errors:
            raise FilmError(errors[0] if len(errors) == 1 else
                            f"{len(errors)} lines could not be spoken. The first problem was:\n{errors[0]}")
    return paths
