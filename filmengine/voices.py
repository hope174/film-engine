"""Finding Edge voices by full name (en-GB-RyanNeural) or short name (Ryan)."""

import asyncio
import json
import re
import subprocess

import edge_tts

from . import local_voices, piper_voices
from .audio import NO_WINDOW
from .errors import FilmError
from .paths import CACHE_DIR

VOICE_CACHE = CACHE_DIR / "voices.json"
FULL_NAME = re.compile(r"^[a-z]{2,3}-[A-Za-z0-9]+(-[A-Za-z0-9]+)*Neural$", re.IGNORECASE)
PREFERRED_LOCALES = ["en-US", "en-GB", "en-AU", "en-CA", "en-IE", "en-NZ", "en-IN", "en-ZA"]

# Microsoft took these off its list in late 2026, but they still speak, and scripts use them. The British ones
# now sound the same as two others: Sonia, Libby and Maisie are Hollie, and Ryan and Thomas are Oliver.
UNLISTED = [{"name": f"en-GB-{name}Neural", "gender": gender, "locale": "en-GB",
             "language": f"{name} - English (United Kingdom)"}
            for name, gender in (("Ryan", "Male"), ("Sonia", "Female"), ("Thomas", "Male"),
                                 ("Libby", "Female"), ("Maisie", "Female"))]
# These speak English too, with the accent of their own country.
UNLISTED += [{"name": f"{locale}-{name}MultilingualNeural", "gender": gender, "locale": locale,
              "language": f"{name} Multilingual - {country}"}
             for locale, name, gender, country in (
                 ("fr-FR", "Vivienne", "Female", "French (France)"), ("fr-FR", "Remy", "Male", "French (France)"),
                 ("de-DE", "Seraphina", "Female", "German (Germany)"), ("de-DE", "Florian", "Male", "German (Germany)"),
                 ("it-IT", "Giuseppe", "Male", "Italian (Italy)"), ("pt-BR", "Thalita", "Female", "Portuguese (Brazil)"))]


def all_voices(refresh=False):
    voices = _listed_voices(refresh)
    known = {v["name"] for v in voices}
    return voices + [v for v in UNLISTED if v["name"] not in known]


def _listed_voices(refresh):
    if VOICE_CACHE.exists() and not refresh:
        try:
            return json.loads(VOICE_CACHE.read_text(encoding="utf-8"))
        except ValueError:
            pass
    try:
        voices = asyncio.run(edge_tts.list_voices())
    except Exception as e:
        raise FilmError(
            "I couldn't get the list of voices from Microsoft. Check the internet connection and try again."
            f"\n(Details: {e})"
        )
    keep = [{"name": v["ShortName"], "gender": v.get("Gender", ""), "locale": v.get("Locale", ""),
             "language": v.get("FriendlyName", "")} for v in voices]
    VOICE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    VOICE_CACHE.write_text(json.dumps(keep, indent=1), encoding="utf-8")
    return keep


def short_name(full):
    """en-GB-RyanNeural -> Ryan ; en-US-AndrewMultilingualNeural -> AndrewMultilingual"""
    for prefix in (SAPI_PREFIX, local_voices.PREFIX, piper_voices.PREFIX):
        if full.startswith(prefix):
            return full[len(prefix):]
    return full.split("-")[-1].removesuffix("Neural")


SAPI_PREFIX = "sapi:"
_sapi_cache = None


def sapi_voices():
    """The Windows voices a screen reader uses, such as Microsoft David Desktop."""
    global _sapi_cache
    if _sapi_cache is None:
        command = ("Add-Type -AssemblyName System.Speech; "
                   "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() | "
                   "Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo.Name }")
        try:
            result = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                                    capture_output=True, text=True, timeout=60,
                                    creationflags=NO_WINDOW)
            _sapi_cache = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        except (OSError, subprocess.SubprocessError):
            _sapi_cache = []
    return _sapi_cache


def _find_sapi(wanted):
    words = wanted.lower().replace(SAPI_PREFIX, "").replace("sapi", "").split()
    for name in sapi_voices():
        if words and all(w in name.lower() for w in words):
            return SAPI_PREFIX + name
    return None


def resolve(voice):
    """Turn what the script wrote into a real voice name. Raises FilmError with suggestions."""
    wanted = voice.strip()
    if wanted.lower().startswith(("local ", local_voices.PREFIX)):
        return local_voices.resolve(wanted[6:])
    if wanted.lower().startswith(("piper ", piper_voices.PREFIX)):
        return piper_voices.resolve(wanted[6:])
    if wanted.lower().startswith(("sapi", "microsoft ", "windows ")):
        found = _find_sapi(wanted.lower().removeprefix("windows "))
        if found:
            return found
        installed = ", ".join(sapi_voices()) or "none"
        raise FilmError(f'There is no Windows voice called "{wanted}". The Windows voices on this computer are: {installed}.')
    voices = all_voices()
    names = {v["name"].lower(): v["name"] for v in voices}

    if wanted.lower() in names:
        return names[wanted.lower()]
    if FULL_NAME.match(wanted):
        raise FilmError(f'There is no voice called "{wanted}". ' + _suggest(wanted, voices))

    matches = [v for v in voices if short_name(v["name"]).lower() == wanted.lower().replace(" ", "")]
    if not matches:
        found = _find_sapi(wanted)  # "David" or "Zira" can mean the Windows voice
        if found:
            return found
        raise FilmError(f'I can\'t find a voice called "{wanted}". ' + _suggest(wanted, voices))

    def rank(v):
        locale = v["locale"]
        return PREFERRED_LOCALES.index(locale) if locale in PREFERRED_LOCALES else len(PREFERRED_LOCALES)

    return sorted(matches, key=rank)[0]["name"]


def _suggest(wanted, voices):
    import difflib
    shorts = sorted({short_name(v["name"]) for v in voices if v["locale"].startswith("en-")})
    close = difflib.get_close_matches(short_name(wanted) if "-" in wanted else wanted, shorts, n=3, cutoff=0.5)
    if close:
        return "Did you mean " + " or ".join(close) + "? Run List voices to see them all."
    return "Run List voices to see every voice you can use."


def describe(v):
    return f'{v["name"]}, {v["gender"].lower()}, {v["locale"]}. Short name: {short_name(v["name"])}'
