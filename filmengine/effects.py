"""Audio effects that scripts can ask for by name, such as echo or telephone.

Each effect takes stereo audio and returns stereo audio. Effects with a tail
(echo, reverb) return audio that is longer than what went in.
"""

import numpy as np
from scipy.linalg import solve_toeplitz
from scipy.signal import lfilter
from scipy.signal import butter, fftconvolve, sosfilt

SR = 44100


def _filter(audio, kind, freq, order=4):
    sos = butter(order, freq, btype=kind, fs=SR, output="sos")
    return sosfilt(sos, audio, axis=0).astype(np.float32)


def _pad(audio, seconds):
    return np.concatenate([audio, np.zeros((int(seconds * SR), 2), dtype=np.float32)])


def _peak_match(new, reference):
    """Keep the loudness peak roughly where it was before the effect."""
    ref, out = np.abs(reference).max(), np.abs(new).max()
    if out > 0 and ref > 0:
        new = new * (ref / out)
    return new.astype(np.float32)


def reverb(audio, seconds=1.5, wet=0.35, brightness=5000, seed=7):
    n = int(seconds * SR)
    t = np.arange(n) / SR
    rng = np.random.default_rng(seed)
    impulse = rng.standard_normal((n, 2)).astype(np.float32) * np.exp(-t * 6.9 / seconds)[:, None]
    impulse = _filter(impulse, "lowpass", brightness, order=2)
    impulse /= np.sqrt((impulse ** 2).sum(axis=0, keepdims=True))
    tail = fftconvolve(audio, impulse, axes=0).astype(np.float32)
    dry = _pad(audio, seconds)[: len(tail)]
    return _peak_match((1 - wet) * dry + wet * tail * 3.0, audio)


def echo(audio, delay=0.3, decay=0.45, repeats=4):
    step = int(delay * SR)
    out = _pad(audio, delay * repeats)
    for i in range(1, repeats + 1):
        out[step * i: step * i + len(audio)] += audio * (decay ** i)
    return _peak_match(out, audio)


def drive(audio, amount=3.0):
    """Distortion. Matched by average loudness, since squashing peaks makes it sound louder."""
    out = np.tanh(audio * amount)
    before, after = np.sqrt((audio ** 2).mean()), np.sqrt((out ** 2).mean())
    return (out * (before * 1.2 / after if after > 0 else 1)).astype(np.float32)


def tremolo(audio, rate=5.0, depth=0.3):
    t = np.arange(len(audio)) / SR
    return (audio * (1 - depth + depth * np.sin(2 * np.pi * rate * t))[:, None]).astype(np.float32)


def mono(audio):
    m = audio.mean(axis=1, keepdims=True)
    return np.repeat(m, 2, axis=1)


def telephone(audio):
    out = _filter(_filter(mono(audio), "highpass", 350), "lowpass", 3200)
    return drive(out, 2.0)


def phone_speaker(audio):
    """A voice played out loud from a phone's tiny speaker: thin, no bass, a nasal peak, slightly crunchy."""
    out = _filter(_filter(mono(audio), "highpass", 450), "lowpass", 7500, order=2)
    out = out + 0.5 * _filter(out, "bandpass", [1200, 2800], order=2)
    return _peak_match(drive(out, 1.5), audio)


def laptop_speaker(audio):
    """A voice played from laptop speakers: small and boxy, a little bass. No echo."""
    out = _filter(_filter(mono(audio), "highpass", 250), "lowpass", 9000, order=2)
    out = out + 0.4 * _filter(out, "bandpass", [700, 1800], order=2)
    out = drive(out, 1.3)
    return _peak_match(out, audio)


def radio(audio):
    out = _filter(_filter(mono(audio), "highpass", 500), "lowpass", 4500)
    out = drive(out, 2.5)
    rng = np.random.default_rng(3)
    hiss = _filter(rng.standard_normal(out.shape).astype(np.float32), "highpass", 2000) * 0.01
    return (out + hiss).astype(np.float32)


def megaphone(audio):
    return drive(_filter(_filter(mono(audio), "highpass", 700), "lowpass", 3000), 6.0)


def robot(audio):
    t = np.arange(len(audio)) / SR
    ring = audio * np.sin(2 * np.pi * 55 * t)[:, None]
    mixed = 0.6 * ring + 0.4 * audio
    step = int(0.008 * SR)
    comb = mixed.copy()
    for i in range(1, 6):
        comb[step * i:] += mixed[: len(mixed) - step * i] * (0.5 ** i)
    return _peak_match(comb, audio)


def ghost(audio):
    out = _filter(audio, "highpass", 200)
    out = tremolo(out, 4.0, 0.25)
    out = echo(out, 0.25, 0.4, 3)
    return reverb(out, 3.0, 0.55)


def monster(audio):
    out = drive(audio, 2.5)
    out = _filter(out, "lowpass", 5000)
    return reverb(out, 0.8, 0.25)


def underwater(audio):
    return tremolo(_filter(audio, "lowpass", 450), 1.5, 0.2)


def muffled(audio):
    return _peak_match(_filter(audio, "lowpass", 900), audio) * 0.7


def through_window(audio):
    return _peak_match(_filter(audio, "lowpass", 1800), audio) * 0.6


def under_blanket(audio):
    return _peak_match(_filter(audio, "lowpass", 1300, order=2), audio) * 0.8


def turned_away(audio):
    """Someone facing the other way: the crisp top of the voice goes, the rest stays."""
    return (0.35 * audio + 0.65 * _filter(audio, "lowpass", 1800, order=2)).astype(np.float32) * 0.85


def television(audio):
    out = _filter(_filter(mono(audio), "highpass", 180, order=2), "lowpass", 7500, order=2)
    return _peak_match(drive(out, 1.5), audio) * 0.8


def car_radio(audio):
    out = _filter(_filter(mono(audio), "highpass", 220, order=2), "lowpass", 5000, order=2)
    out = out + 0.5 * _filter(out, "bandpass", [600, 2000], order=2)
    return _peak_match(drive(out, 1.8), audio) * 0.8


def congested(audio):
    """A blocked nose: duller top, a boxy middle and less chest, like someone with a cold."""
    out = _filter(_filter(audio, "lowpass", 3000, order=2), "highpass", 160, order=2)
    out = out + 0.7 * _filter(out, "bandpass", [450, 1300], order=2)
    return _peak_match(out, audio)


def far(audio):
    out = _filter(_filter(audio, "lowpass", 2500), "highpass", 250)
    return reverb(out, 1.2, 0.5) * 0.5


def dream(audio):
    out = _filter(audio, "lowpass", 4000)
    out = echo(out, 0.35, 0.3, 3)
    return reverb(out, 2.5, 0.45)


def whisper(audio):
    """Close and soft. Only the deepest rumble goes; a higher cut sounds like a small speaker."""
    return _peak_match(_filter(audio, "highpass", 120, order=1), audio)


def near_whisper(audio, breath=0.25):
    """Almost a whisper. In each tiny slice, the buzz of the vocal cords is swapped for
    breath noise shaped the same way as the speech, then some of the real voice is mixed
    back so it still sounds like the same person. Pitch and speed do not change."""
    shape = audio.shape
    voice = audio if audio.ndim == 1 else audio.mean(axis=1)
    voice = voice.astype(np.float64)
    size, hop, order = int(SR * 0.025), int(SR * 0.00625), 50
    window = np.hanning(size)
    noise = np.random.default_rng(1).standard_normal(len(voice) + size)
    padded = np.concatenate([voice, np.zeros(size)])
    airy = np.zeros(len(padded))
    weight = np.zeros(len(padded))
    for start in range(0, len(voice), hop):
        piece = padded[start:start + size] * window
        energy = np.sqrt((piece ** 2).mean())
        weight[start:start + size] += window ** 2
        if energy < 1e-6:
            continue
        full = np.correlate(piece, piece, "full")[size - 1:size + order]
        full[0] *= 1.0001
        coefficients = solve_toeplitz(full[:-1], -full[1:])
        breathy = lfilter([1.0], np.concatenate([[1.0], coefficients]), noise[start:start + size])
        level = np.sqrt((breathy ** 2).mean())
        if level > 0 and np.isfinite(level):
            airy[start:start + size] += breathy * (energy / level) * window
    airy = (airy / np.maximum(weight, 1e-8))[:len(voice)]
    airy = _filter(airy.astype(np.float32), "highpass", 250, order=2)
    soft = _filter(voice.astype(np.float32), "lowpass", 5000, order=2)
    out = breath * airy + (1 - breath) * soft
    before, after = np.sqrt((voice ** 2).mean()), np.sqrt((out ** 2).mean())
    if after > 0:
        out = out * (before / after)
    out = np.clip(out, -0.98, 0.98).astype(np.float32)
    return out if len(shape) == 1 else np.repeat(out[:, None], shape[1], axis=1)


def thought(audio):
    return reverb(_filter(audio, "highpass", 150), 0.5, 0.2)


def voice_chat(audio):
    """Like TeamTalk or Discord: a narrow, squashed, slightly crunchy voice."""
    out = _filter(_filter(mono(audio), "highpass", 250), "lowpass", 6500)
    return drive(out, 1.8)


def announcer(audio):
    """A public address speaker in a big space, like a stadium or station."""
    out = drive(_filter(_filter(mono(audio), "highpass", 400), "lowpass", 5000), 2.0)
    return reverb(echo(out, 0.12, 0.25, 2), 2.5, 0.4)


def _pan_gains(angle):
    """Constant-power left/right gains for an angle (degrees, 0 ahead, 90 right)."""
    side = np.sin(np.radians(angle))
    theta = (side + 1.0) * np.pi / 4.0
    return np.cos(theta) * np.sqrt(2), np.sin(theta) * np.sqrt(2)


SWEEPS = {"left to right": (-80, 80), "right to left": (80, -80),
          "from left": (-80, 0), "from right": (80, 0)}  # "from" ones stop in the middle


def approach(audio, movement):
    """Grow louder or quieter, for a sound that comes closer or goes away."""
    if movement not in ("closer", "away"):
        return audio.astype(np.float32)
    ends = (0.25, 1.0) if movement == "closer" else (1.0, 0.25)
    return (audio * np.linspace(*ends, len(audio))[:, None]).astype(np.float32)


def position(audio, angle=None, distance=None, movement=None):
    """Place a sound around the listener.

    angle: 0 ahead, 90 right, -90 left, 180 behind. Sounds behind are a little
    duller, as they are to real ears. distance: 1 is normal, 2 twice as far.
    movement: "left to right", "right to left", "closer" or "away".
    """
    if angle is None and distance is None and movement is None:
        return audio
    m = audio.mean(axis=1)
    n = len(m)
    if movement in SWEEPS:
        left, right = _pan_gains(np.linspace(*SWEEPS[movement], n))
    else:
        left, right = _pan_gains(angle or 0.0)
    out = np.stack([m * left, m * right], axis=1).astype(np.float32)

    behind = max(0.0, -np.cos(np.radians(angle))) if angle is not None else 0.0
    if behind > 0:
        out = (1 - 0.7 * behind) * out + 0.7 * behind * _filter(out, "lowpass", 2200, order=2)
        out *= 1 - 0.2 * behind

    if distance is not None:
        out *= min(1.6, 1.0 / max(distance, 0.3))
        if distance > 1.5:  # far sounds lose a little top end; never echo (the user dislikes it)
            out = _filter(out, "lowpass", max(1200, 8000 / distance), order=2)

    return approach(out, movement)


FAR_LEVELS = [1.3, 1.5, 1.9, 2.4, 3.0, 3.8, 5.0, 8000 / 1200]  # distances, matching the dulling in position()


def from_afar(audio, angle, distance, behind=0.7):
    """A sound in mono, as loud and as dull as its distance makes it, before it is given a side.
    behind is how much duller it is at the back."""
    n = len(audio)
    at = np.linspace(0, n, len(angle))
    samples = np.arange(n)

    def each(values):
        return np.interp(samples, at, values).astype(np.float32)

    m = audio.mean(axis=1)
    level = np.interp(distance, FAR_LEVELS, range(len(FAR_LEVELS)))
    if level.max() > 0:  # blend between copies that are duller and duller
        blend = np.zeros(n, dtype=np.float32)
        for i, far_away in enumerate(FAR_LEVELS):
            share = np.clip(1 - np.abs(level - i), 0, 1)
            if share.any():
                copy = m if i == 0 else _filter(m, "lowpass", max(1200, 8000 / far_away), order=2)
                blend += each(share) * copy
        m = blend
    back = np.clip(-np.cos(np.radians(angle)), 0, None)
    if back.any():
        b = each(back)
        m = ((1 - behind * b) * m + behind * b * _filter(m, "lowpass", 2200, order=2)) * (1 - 0.2 * b)
    return (m * each(np.minimum(1.6, 1.0 / np.maximum(distance, 0.3)))).astype(np.float32)


def _moving(audio, angle, distance):
    """position() for a sound whose angle and distance change. One value every 10 ms."""
    m = from_afar(audio, angle, distance)
    return m[:, None] * np.concatenate([envelope(gains, len(m)) for gains in _pan_gains(angle)], axis=1)


def steady(values):
    return float(np.ptp(values)) < 1e-3


def place_sound(audio, angle, distance, wall, level=None, placed=None):
    """Put a sound on the stage. angle, distance, wall and level are arrays, one value every
    10 ms. wall is how much of the sound comes through a closed door, from 0 to 1."""
    def flat(clip):
        if steady(angle) and steady(distance):
            return position(clip, float(angle[0]), float(distance[0]))
        return _moving(clip, angle, distance)

    out = mix_wall(audio, wall, placed or flat)
    if level is not None and not (steady(level) and level[0] == 1):
        out = out * envelope(level, len(out))
    return out.astype(np.float32)


def envelope(values, n):
    """Stretch one value every 10 ms into one for every sample, ready to multiply stereo audio."""
    return np.interp(np.arange(n), np.linspace(0, n, len(values)), values).astype(np.float32)[:, None]


def mix_wall(audio, wall, placed):
    if not np.any(wall):
        return placed(audio)
    behind = placed(muffled(audio))
    if np.all(wall == 1):
        return behind
    w = envelope(wall, len(audio))
    return placed(audio) * (1 - w) + behind * w


JOURNEYS = ("past left to right", "past right to left", "past front to back", "past back to front",
            "circling", "rising", "sinking")
USUAL_MPH, USUAL_CIRCLE, USUAL_PASS = 35, 6.0, 3.0


def journey(opts, samples):
    """Where a travelling sound is, every 10 ms: (angle, distance, up, speed away from the
    listener in metres a second). One unit of distance counts as a metre."""
    count = max(2, samples // (SR // 100) + 1)
    t = np.arange(count) / 100
    angle, up = opts.angle or 0.0, opts.up or 0.0
    if opts.movement.startswith("past"):
        closest = opts.distance if opts.distance is not None else USUAL_PASS
        along = (opts.mph or USUAL_MPH) * 0.447 * (t - t[-1] / 2)
        if opts.movement in ("past right to left", "past front to back"):
            along = -along
        height = closest * np.sin(np.radians(up)) * np.ones(count)
        aside = closest * np.cos(np.radians(up)) * np.ones(count)
        if "left" in opts.movement:
            x, y = along, aside * (-1 if abs(angle) > 90 else 1)
        else:
            x, y = aside * (-1 if angle < 0 else 1), along
        distance = np.sqrt(x ** 2 + y ** 2 + height ** 2)
        return (np.degrees(np.arctan2(x, y)), distance, np.degrees(np.arcsin(height / distance)),
                np.gradient(distance, t))
    distance = np.full(count, float(opts.distance if opts.distance is not None else 1.0))
    angles, ups = np.full(count, float(angle)), np.full(count, float(up))
    if opts.movement == "circling":
        angles = angle + 360 * t / (opts.every or USUAL_CIRCLE)
    else:
        ups = np.linspace(-40, 80, count) if opts.movement == "rising" else np.linspace(80, -40, count)
    return angles, distance, ups, np.zeros(count)


class OldPlacer:
    """DEPRECATED: the old left and right panning. Films use openal3d.Placer, which has the same
    methods. This one is only here for a computer where OpenAL fails, and render.py gives a warning
    when that happens. Don't use it for anything new. It ignores height (up), size, heads and reverb."""

    def wear(self, head):
        pass

    def together(self, jobs):
        return [job(self) for job in jobs]

    def room(self, mono, angle, up, room):
        return None

    def position(self, audio, angle=None, distance=None, movement=None, up=None):
        return position(audio, angle, distance, movement)

    def place(self, audio, angle, distance, wall, level=None, up=None, size=None):
        return place_sound(audio, angle, distance, wall, level)

    def put(self, audio, opts):
        """Place a sound that says for itself where it is, or which way it travels."""
        if opts.movement in JOURNEYS:
            angle, distance, _, _ = journey(opts, len(audio))
            return _moving(audio, angle, distance)
        return position(audio, opts.angle, opts.distance, opts.movement)


EFFECTS = {
    "through window": through_window,
    "under blanket": under_blanket,
    "turned away": turned_away,
    "television": television,
    "car radio": car_radio,
    "voice chat": voice_chat,
    "teamtalk": voice_chat,
    "announcer": announcer,
    "dry": lambda a: a,
    "echo": echo,
    "big echo": lambda a: echo(a, 0.5, 0.55, 6),
    "reverb": reverb,
    "room": lambda a: reverb(a, 0.6, 0.25),
    "hall": lambda a: reverb(a, 2.2, 0.4),
    "church": lambda a: reverb(a, 4.0, 0.5, 4000),
    "cave": lambda a: reverb(echo(a, 0.22, 0.3, 3), 3.0, 0.45),
    "telephone": telephone,
    "radio": radio,
    "phone speaker": phone_speaker,
    "laptop speaker": laptop_speaker,
    "megaphone": megaphone,
    "robot": robot,
    "ghost": ghost,
    "monster": monster,
    "underwater": underwater,
    "muffled": muffled,
    "congested": congested,
    "far": far,
    "dream": dream,
    "whisper": whisper,
    "near whisper": near_whisper,
    "thought": thought,
    "drive": drive,
    "distorted": lambda a: drive(a, 8.0),
    "wobble": lambda a: tremolo(a, 6.0, 0.5),
}


def apply(audio, names):
    for name in names:
        audio = EFFECTS[name](audio)
    return audio.astype(np.float32)
