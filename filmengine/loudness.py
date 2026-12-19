"""How loud a film is, and the limiter that keeps its loudest moments from distorting.

Loudness is measured as broadcasters do (ITU-R BS.1770, in LUFS), which is close to how loud ears
find it. Films are set by their voices, so every film's voices are equally loud, however loud a door
slam is. The limiter turns the film down smoothly for just the moments that would be too loud.
"""

import numpy as np
from scipy.ndimage import minimum_filter1d, uniform_filter1d
from scipy.signal import resample_poly, sosfilt

SAMPLE_RATE = 44100   # as in audio.py, which can't be loaded where sound_index_worker.py runs
VOICE_LOUDNESS = -18.0     # LUFS, for the voices of every film
CEILING = 10 ** (-1 / 20)  # nothing is louder than this, even between samples
MOST_TURNED_UP = 10 ** (30 / 20)
BLOCK = SAMPLE_RATE // 1000    # the limiter works in steps of 1 ms
AHEAD = 5                      # it sees this many steps ahead, so it is never late
RELEASE = 0.15                 # seconds to let go again


def _k_weighting():
    """The two filters of BS.1770, worked out for our sample rate."""
    def biquad(b, a):
        return [value / a[0] for value in (*b, *a)]

    k = np.tan(np.pi * 1681.974450955533 / SAMPLE_RATE)
    q, high = 0.7071752369554196, 10 ** (3.999843853973347 / 20)
    band = high ** 0.4996667741545416
    shelf = biquad((high + band * k / q + k * k, 2 * (k * k - high), high - band * k / q + k * k),
                   (1 + k / q + k * k, 2 * (k * k - 1), 1 - k / q + k * k))
    k, q = np.tan(np.pi * 38.13547087602444 / SAMPLE_RATE), 0.5003270373238773
    low_cut = biquad((1, -2, 1), (1 + k / q + k * k, 2 * (k * k - 1), 1 - k / q + k * k))
    low_cut[:3] = 1.0, -2.0, 1.0   # the standard leaves this one's level alone
    return np.array([shelf, low_cut])


K_WEIGHTING = _k_weighting()


def loudness(audio):
    """Integrated loudness in LUFS, leaving out silence and moments much quieter than the rest.
    None if there is nothing to measure."""
    size, step = int(0.4 * SAMPLE_RATE), int(0.1 * SAMPLE_RATE)
    if len(audio) < size:
        audio = np.pad(audio, ((0, size - len(audio)), (0, 0)))
    power = np.zeros(len(audio) + 1)
    for ear in (0, 1):
        power[1:] += np.cumsum(sosfilt(K_WEIGHTING, audio[:, ear].astype(np.float64)) ** 2)
    starts = np.arange(0, len(audio) - size + 1, step)
    blocks = (power[starts + size] - power[starts]) / size

    def lufs(value):
        return -0.691 + 10 * np.log10(np.maximum(value, 1e-15))

    blocks = blocks[lufs(blocks) > -70]
    if not len(blocks):
        return None
    return float(lufs(blocks[lufs(blocks) > lufs(blocks.mean()) - 10].mean()))


def film_gain(voices, mix):
    """How much to turn a film up or down, so that its voices are as loud as in every other film."""
    heard = loudness(voices)
    if heard is None:
        peak = float(np.abs(mix).max()) if len(mix) else 0.0
        return CEILING / peak if peak > 0 else 1.0
    return min(10 ** ((VOICE_LOUDNESS - heard) / 20), MOST_TURNED_UP)


def _peaks(audio):
    """The highest point in each step, counting the peaks between samples."""
    count = -(-len(audio) // BLOCK)
    out = np.zeros(count)
    piece, margin = 250, 1    # in steps: done a piece at a time, as most are far too quiet to need a closer look
    for at in range(0, count, piece):
        begin = max(0, at - margin)
        part = audio[begin * BLOCK:(at + piece + margin) * BLOCK]
        part = np.pad(part, ((0, -len(part) % BLOCK), (0, 0)))
        fine = np.abs(part).max(axis=1)
        if fine.max() < CEILING / 2:
            out[at:at + piece] = fine.reshape(-1, BLOCK).max(axis=1)[at - begin:][:min(piece, count - at)]
            continue
        between = np.abs(resample_poly(part, 4, 1, axis=0)).max(axis=1).reshape(-1, 4).max(axis=1)
        steps = np.maximum(fine, between).reshape(-1, BLOCK).max(axis=1)[at - begin:][:piece]
        out[at:at + len(steps)] = steps[:count - at]
    return out


def limit(audio):
    """Turn down whatever would be too loud. Returns (audio, the gain for each ms)."""
    if not len(audio):
        return audio, np.ones(0)
    wanted = np.minimum(1.0, CEILING / np.maximum(_peaks(audio), 1e-9))
    if wanted.min() >= 1:
        return audio, wanted
    # Go down in time for each peak, then let go gradually.
    gain = minimum_filter1d(wanted, 2 * AHEAD + 1)
    keep, held = float(np.exp(-1 / (RELEASE * 1000))), 1.0
    for i in np.arange(int(np.argmax(gain < 1)), len(gain)):
        held = min(gain[i], 1 - (1 - held) * keep)
        gain[i] = held
    gain = uniform_filter1d(gain, 2 * AHEAD - 1, mode="nearest")
    middle = (np.arange(len(gain)) + 0.5) * BLOCK
    out = audio.copy()
    for at in range(0, len(audio), SAMPLE_RATE * 30):
        part = np.arange(at, min(len(audio), at + SAMPLE_RATE * 30))
        out[part] *= np.interp(part, middle, gain).astype(np.float32)[:, None]
    return out, gain
