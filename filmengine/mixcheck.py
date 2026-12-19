"""The mix check: a plain-words report on how loud everything is, written at the end of
the timeline, so someone who can't listen can still find sounds that are too loud,
too quiet, or moments of dead silence.

Levels are compared with the voices, not with an absolute scale: "6 dB louder than the
voices" means the same whatever the final film volume is.
"""

import numpy as np

from .audio import SAMPLE_RATE

BLOCK = SAMPLE_RATE // 20  # 50 ms

# How far from the voices something can be before the report mentions it, in dB.
SOUND_TOO_LOUD = 4.0
SOUND_TOO_QUIET = -30.0
BED_TOO_LOUD = -6.0      # ambience, background, music under the voices
SCENE_DIFFERENCE = 3.0   # voices in one scene compared with the whole film
SILENCE_LEVEL = -65.0    # dB below full scale, in the finished film
SILENCE_SECONDS = 1.5


def _block_levels(clip):
    """dB of each 50 ms block, using the louder of the two ears."""
    if len(clip) < BLOCK:
        clip = np.pad(clip, ((0, BLOCK - len(clip)), (0, 0)))
    n = len(clip) // BLOCK
    blocks = clip[: n * BLOCK].reshape(n, BLOCK, 2)
    rms = np.sqrt(np.mean(blocks.astype(np.float64) ** 2, axis=1)).max(axis=1)
    return 20 * np.log10(np.maximum(rms, 1e-9))


def level(clip):
    """How loud a clip sounds while it is sounding: near the top of its block levels."""
    levels = _block_levels(clip)
    return float(np.percentile(levels, 95)) if len(levels) else -180.0


def _fmt_time(seconds):
    minutes, secs = divmod(max(0.0, seconds), 60)
    return f"{int(minutes)}:{secs:04.1f}"


def _db(value):
    return f"{abs(value):.0f} dB"


def report(speech, sounds, beds, mix_before, scale, film_end, ending, notes=()):
    """speech and sounds: lists of (start, clip, label, scene). beds: (start, clip, label, kind, ducked).
    mix_before is the mix before it was turned to full volume; scale is how much it was changed.
    notes are other things noticed while laying out the film, as (time, words).
    Returns the report lines."""
    out = ["", "Mix check"]
    if not speech:
        return out + ["There are no spoken lines to compare with."]
    speech_levels = [(level(c), start, label, scene) for start, c, label, scene in speech]
    voice = float(np.median([s[0] for s in speech_levels]))
    worries = 0

    # Voices, scene by scene.
    by_scene = {}
    for lv, _, _, scene in speech_levels:
        by_scene.setdefault(scene, []).append(lv)
    for scene, levels in by_scene.items():
        diff = float(np.median(levels)) - voice
        if abs(diff) >= SCENE_DIFFERENCE and len(levels) >= 2:
            worries += 1
            way = "louder" if diff > 0 else "quieter"
            out.append(f"The voices in the scene {scene or 'at the start'} are about {_db(diff)} {way} "
                       f"than in the rest of the film.")
    quiet_lines = [(lv - voice, start, label) for lv, start, label, _ in speech_levels if lv - voice <= -12]
    for diff, start, label in quiet_lines:
        worries += 1
        out.append(f"{_fmt_time(start)}  {label} is {_db(diff)} quieter than the other lines. "
                   f"Check it can still be heard.")

    # One-off sounds.
    for start, clip, label, _ in sounds:
        diff = level(clip) - voice
        if diff >= SOUND_TOO_LOUD:
            worries += 1
            out.append(f"{_fmt_time(start)}  [sound: {label}] is {_db(diff)} louder than the voices.")
        elif diff <= SOUND_TOO_QUIET:
            worries += 1
            out.append(f"{_fmt_time(start)}  [sound: {label}] is {_db(diff)} quieter than the voices, "
                       f"and may be too quiet to hear.")

    # Ambience, background and music, before they dip under speech.
    for start, clip, label, kind, ducked in beds:
        diff = level(clip) - voice
        if ducked:
            diff -= 9  # it dips about 9 dB while anyone speaks
        if diff >= BED_TOO_LOUD:
            worries += 1
            if diff < 0:
                how = f"only {_db(diff)} below the voices" + (" even after dipping" if ducked else "")
            else:
                how = "as loud as the voices or louder"
            out.append(f"{_fmt_time(start)}  The {kind} {label} is {how}, so it may cover them.")

    for at, words in sorted(notes):
        worries += 1
        out.append(f"{_fmt_time(at)}  {words}")

    # What set the final volume.
    peak_at = int(np.abs(mix_before).max(axis=1).argmax()) if len(mix_before) else 0
    loudest = None
    for start, clip, label, _ in speech + sounds:
        i = peak_at - int(round(max(start, 0) * SAMPLE_RATE))
        if 0 <= i < len(clip):
            value = float(np.abs(clip[i]).max())
            if loudest is None or value > loudest[0]:
                loudest = (value, label, any(label == s[2] for s in speech))
    if loudest and not loudest[2]:
        voice_peak = max(float(np.abs(c).max()) for _, c, _, _ in speech)
        held_back = 20 * np.log10(max(float(np.abs(mix_before).max()), 1e-9) / max(voice_peak, 1e-9))
        if held_back >= 3:
            worries += 1
            out.append(f"{_fmt_time(peak_at / SAMPLE_RATE)}  The loudest moment is {loudest[1]}. "
                       f"It is {_db(held_back)} louder than the loudest voice, so the whole film "
                       f"is quieter than it could be.")

    # Dead silence in the finished film, leaving out the very start and the ending.
    levels = _block_levels(mix_before * scale)
    silent = levels < SILENCE_LEVEL
    first, last = int(0.5 * 20), int(max(0.0, film_end - ending) * 20)
    run_start = None
    for i in range(first, min(last, len(silent)) + 1):
        quiet = i < len(silent) and i < last and silent[i]
        if quiet and run_start is None:
            run_start = i
        elif not quiet and run_start is not None:
            if (i - run_start) / 20 >= SILENCE_SECONDS:
                worries += 1
                out.append(f"{_fmt_time(run_start / 20)}  {(i - run_start) / 20:.1f} seconds of complete silence.")
            run_start = None

    out.insert(2, f"Compared with the voices. {'Nothing to worry about.' if not worries else ''}".strip())
    return out
