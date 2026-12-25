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
# Whether words can be made out, much as the Speech Intelligibility Index works it out: how far the voice stands above
# everything else in each band, weighted by how much that band matters for understanding words.
BANDS = ((180, 355, 0.06), (355, 710, 0.17), (710, 1400, 0.24), (1400, 2800, 0.26), (2800, 5600, 0.21), (5600, 11000, 0.06))
CLEAR_ENOUGH = 0.4       # 1 is perfectly clear, and 0 can't be made out at all
COVERED_SECONDS = 0.35   # about one word
HELD_DOWN = 6.0           # dB the limiter may take off before the report mentions it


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


def _held_moments(gain):
    """(time, dB) for each moment the limiter had to work hard, as one moment if they are close together."""
    hard = np.nonzero(gain < 10 ** (-HELD_DOWN / 20))[0]
    if not len(hard):
        return []
    groups = np.split(hard, np.nonzero(np.diff(hard) > 1000)[0] + 1)
    return [(group[gain[group].argmin()] / 1000, -20 * np.log10(gain[group].min())) for group in groups]


def _band_powers(clip):
    """Power in each of BANDS, for 100 ms windows every 50 ms: (windows, bands, ears)."""
    size = 2 * BLOCK
    if len(clip) < size:
        clip = np.pad(clip, ((0, size - len(clip)), (0, 0)))
    starts = np.arange(0, len(clip) - size + 1, BLOCK)
    windows = clip[starts[:, None] + np.arange(size)] * np.hanning(size)[None, :, None]
    power = np.abs(np.fft.rfft(windows, axis=1)) ** 2
    pitch = np.fft.rfftfreq(size, 1 / SAMPLE_RATE)
    return np.stack([power[:, (pitch >= low) & (pitch < high)].sum(axis=1) for low, high, _ in BANDS], axis=1)


def clearness(voice, others):
    """(how clear the voice is, whether it is speaking) for every 50 ms. Both clips are the same length."""
    def smooth(power):   # over about a syllable
        return np.apply_along_axis(lambda x: np.convolve(np.pad(x, 2, mode="edge"), np.ones(5) / 5, mode="valid"), 0, power)

    spoken, noise = _band_powers(voice), _band_powers(others)
    loud = spoken.sum(axis=(1, 2))
    speaking = loud > np.percentile(loud, 95) / 100   # within 20 dB of its loudest
    above = 10 * np.log10((smooth(spoken) + 1e-9) / (smooth(noise) + 1e-9)).max(axis=2)   # the better ear
    share = np.clip((above + 15) / 30, 0, 1)
    weights = np.array([weight for _, _, weight in BANDS])
    return share @ (weights / weights.sum()), speaking


def _slice(clip, start, begin, n):
    """n samples of a clip that starts at start, from the time begin on, with silence where it isn't playing."""
    out = np.zeros((n, 2), dtype=np.float32)
    offset = int(round((begin - start) * SAMPLE_RATE))
    piece = clip[max(0, offset):max(0, offset + n)]
    at = max(0, -offset)
    out[at:at + len(piece)] = piece[:max(0, n - at)]
    return out


def covered_notes(speech, others, mix, voices, own_rooms):
    """Lines with words that something else covers, as (time, words). speech: (start, clip, label, text). others:
    (start, clip, label) of everything that may cover them, as heard. mix and voices are the film before it is turned up, with
    and without the rest. own_rooms: (start, clip) of the reverb of the voices, which covers nothing."""
    notes = []
    for start, clip, label, text in speech:
        i, n = int(round(start * SAMPLE_RATE)), len(clip)
        if n < 2 * BLOCK:
            continue
        rest = _slice(mix, 0.0, i / SAMPLE_RATE, n) - _slice(voices, 0.0, i / SAMPLE_RATE, n)
        for room_start, room in own_rooms:
            if room_start < start + n / SAMPLE_RATE and room_start + len(room) / SAMPLE_RATE > start:
                rest -= _slice(room, room_start, i / SAMPLE_RATE, n)
        clear, speaking = clearness(clip, rest)
        at = np.nonzero(speaking & (clear < CLEAR_ENOUGH))[0]
        if not len(at):
            continue
        groups = [g for g in np.split(at, np.nonzero(np.diff(at) > 4)[0] + 1) if len(g) * 0.05 >= COVERED_SECONDS]
        if not groups:
            continue
        first, seconds = start + groups[0][0] * 0.05, sum(len(g) for g in groups) * 0.05
        power = {}
        for group in groups:
            begin, length = start + group[0] * 0.05, (group[-1] - group[0] + 2) * BLOCK
            for other_start, other, name in others:
                if other_start < begin + length / SAMPLE_RATE and other_start + len(other) / SAMPLE_RATE > begin:
                    piece = _band_powers(_slice(other, other_start, begin, length)).max(axis=2).sum(axis=0)
                    power[name] = power.get(name, 0.0) + float(piece @ [weight for _, _, weight in BANDS])
        loudest = sorted(power, key=power.get, reverse=True)
        cause = " and ".join(name for name in loudest[:2] if power[name] > power[loudest[0]] / 4) or "something else"
        notes.append((first, f"{label} is hard to make out for {seconds:.1f} seconds, under {cause}."
                      + (f' The line is "{text}"' if text else "")))
    return notes


def loudness_notes(speech, sounds, voice):
    """Lines and one-off sounds that are too loud or too quiet beside the voices, as (time, words).
    speech and sounds: lists of (start, level in dB, label)."""
    notes = [(start, f"{label} is {_db(lv - voice)} quieter than the other lines. Check it can still be heard.")
             for start, lv, label in speech if lv - voice <= -12]
    for start, lv, label in sounds:
        diff = lv - voice
        if diff >= SOUND_TOO_LOUD:
            notes.append((start, f"[sound: {label}] is {_db(diff)} louder than the voices."))
        elif diff <= SOUND_TOO_QUIET:
            notes.append((start, f"[sound: {label}] is {_db(diff)} quieter than the voices, and may be too quiet to hear."))
    return notes


def report(speech, sounds, beds, mix, held_down, film_end, ending, notes=()):
    """speech and sounds: lists of (start, clip, label, scene). beds: (start, clip, label, kind, ducked).
    mix is the finished film; held_down is the limiter's gain for each ms.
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
    # Single lines, then one-off sounds.
    for start, words in loudness_notes([(start, lv, label) for lv, start, label, _ in speech_levels],
                                       [(start, level(clip), label) for start, clip, label, _ in sounds], voice):
        worries += 1
        out.append(f"{_fmt_time(start)}  {words}")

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

    # What the limiter had to turn down.
    for at, depth in _held_moments(held_down):
        worries += 1
        near = [(level(clip), label) for start, clip, label, _ in sounds + speech
                if start <= at <= start + len(clip) / SAMPLE_RATE]
        cause = f", probably {max(near)[1]}," if near else ""
        out.append(f"{_fmt_time(at)}  Something very loud{cause} was turned down by {_db(depth)} so it wouldn't distort.")

    # Dead silence in the finished film, leaving out the very start and the ending.
    levels = _block_levels(mix)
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
