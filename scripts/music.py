"""Original background music, composed in code for each video.

A gentle, nostalgic piano-and-pad piece: key, mode, tempo, chord progression and melody
pattern are chosen from a seed (the story), so every raw Short gets its own tune. It is made
here from sine waves, so it is 100% original: no licences, no Content ID claims.
"""
from __future__ import annotations

import random
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts.utils import get_logger, run_ffmpeg  # noqa: E402

log = get_logger("music")
SR = 48000

# Progressions as scale degrees (0-based) of a 7-note scale.
PROGRESSIONS = [
    [0, 5, 3, 4], [0, 4, 5, 3], [5, 3, 0, 4], [0, 3, 5, 4], [0, 5, 1, 4], [3, 0, 4, 5],
]
MAJOR = [0, 2, 4, 5, 7, 9, 11]
MINOR = [0, 2, 3, 5, 7, 8, 10]
PATTERNS = [  # arpeggio: chord-tone index per eighth note (None = rest)
    [0, 1, 2, 1, 3, 1, 2, 1], [0, 2, 1, 2, 3, 2, 1, None], [0, None, 2, 1, 3, None, 2, 1],
    [2, 1, 0, 1, 2, 3, 2, None],
]


def _hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def _piano(f: float, dur: float, vel: float) -> np.ndarray:
    t = np.arange(int(dur * SR)) / SR
    tone = (np.sin(2 * np.pi * f * t) + 0.45 * np.sin(2 * np.pi * 2 * f * t + 0.3)
            + 0.18 * np.sin(2 * np.pi * 3 * f * t + 0.7) + 0.07 * np.sin(2 * np.pi * 4.01 * f * t))
    env = np.exp(-t * (2.2 + f / 900)) * np.minimum(1, t / 0.006)
    return vel * tone * env


def _pad(freqs: list[float], dur: float) -> np.ndarray:
    t = np.arange(int(dur * SR)) / SR
    out = np.zeros_like(t)
    for f in freqs:
        for det in (-0.12, 0.12):  # gentle chorus
            out += np.sin(2 * np.pi * (f + det) * t) + 0.25 * np.sin(2 * np.pi * 2 * (f + det) * t)
    att = min(1.2, dur / 3)
    env = np.minimum(1, t / att) * np.minimum(1, (dur - t) / att)
    return out * env / (len(freqs) * 2)


def compose(seconds: float, seed: str, out: Path, mood: str = "warm") -> Path:
    """Write an original music bed of `seconds` length to `out` (.m4a/.wav)."""
    rng = random.Random(seed)
    minor = mood == "wistful" or rng.random() < 0.4
    scale = MINOR if minor else MAJOR
    root = rng.choice([55, 57, 58, 60, 62, 63])        # G3..Eb4
    bpm = rng.uniform(62, 78)
    beat = 60 / bpm
    prog = rng.choice(PROGRESSIONS)
    pattern = rng.choice(PATTERNS)
    bar = 4 * beat
    n_bars = int(seconds / bar) + 2
    total = np.zeros(int((n_bars * bar + 3) * SR))

    def put(sig: np.ndarray, at: float) -> None:
        i = int(at * SR)
        j = min(len(total), i + len(sig))
        total[i:j] += sig[: j - i]

    for b in range(n_bars):
        deg = prog[b % len(prog)]
        chord = [root + scale[(deg + k) % 7] + 12 * ((deg + k) // 7) for k in (0, 2, 4, 7)]
        t0 = b * bar
        put(0.22 * _pad([_hz(m - 12) for m in chord[:3]], bar + 0.6), t0)          # pad
        put(0.30 * _piano(_hz(chord[0] - 24), bar, 1.0), t0)                       # bass
        if b == 0:
            continue                                                               # soft intro bar
        for k, idx in enumerate(pattern):                                          # arpeggio
            if idx is None:
                continue
            m = chord[idx] + 12
            swing = rng.uniform(-0.012, 0.012)
            put(0.16 * _piano(_hz(m), beat * 2.5, rng.uniform(0.75, 1.0)), t0 + k * beat / 2 + swing)
        if b % 2 == 1 and rng.random() < 0.7:                                      # sparse melody
            m = chord[rng.choice([1, 2, 3])] + 24
            put(0.13 * _piano(_hz(m), beat * 3, 0.9), t0 + rng.choice([0, 1, 2]) * beat)

    total = total[: int((seconds + 0.5) * SR)]
    total /= max(1e-6, np.abs(total).max()) / 0.8
    raw = out.with_suffix(".raw.wav")
    with wave.open(str(raw), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((total * 32767).astype("<i2").tobytes())
    # room, a touch of old-radio warmth, fades
    run_ffmpeg(["-i", raw, "-af",
                "highpass=f=70,lowpass=f=6500,aecho=0.8:0.6:70|140:0.22|0.12,"
                f"afade=t=in:d=1.5,afade=t=out:st={max(0, seconds - 2.5):.2f}:d=2.5",
                "-ar", str(SR), "-ac", "1", out])
    raw.unlink(missing_ok=True)
    log.info("Original music composed: %.0fs, %s %s, %.0f bpm", seconds,
             "minor" if minor else "major", prog, bpm)
    return out


if __name__ == "__main__":
    compose(float(sys.argv[1]) if len(sys.argv) > 1 else 30, sys.argv[2] if len(sys.argv) > 2 else "demo",
            config.TEMP_DIR / "music_demo.wav")
