"""Make the clipboard cues: src/mouth/sounds/clip-write.wav and clip-read.wav.

One sine bloop with a soft second ping. Write (pbcopy) glides DOWN,
1040 to 520 Hz; read (pbpaste) glides UP, 520 to 1040 (the user: "When you copy
to the clipboard, that would be a down, and when you suck from the
clipboard it would be an up"). A short
room, a fade, and RMS -26 dBFS: a little under a Kokoro line.

    uv run --no-project --with numpy python3 scripts/clip-sounds.py [OUTDIR]

The same seed makes the same bytes; the WAVs ship, this makes them again.
"""
import sys
import wave
from pathlib import Path

import numpy as np

SR = 48000
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "src/mouth/sounds"
rng = np.random.default_rng(7)


def t(dur):
    return np.arange(int(dur * SR)) / SR


def env(n, attack, decay):
    x = np.arange(n) / SR
    return np.clip(x / attack, 0, 1) * np.exp(-x / decay)


def place(buf, sig, at):
    """Add SIG at AT seconds; it ends on a 15 ms cosine fade, so no click."""
    sig = sig.copy()
    n = min(len(sig), int(0.015 * SR))
    sig[-n:] *= 0.5 * (1 + np.cos(np.linspace(0, np.pi, n)))
    i = int(at * SR)
    buf[i:i + len(sig)] += sig[: len(buf) - i]


def drop(f0, f1):
    buf = np.zeros(int(0.28 * SR))
    tt = t(0.16)
    glide = np.minimum(tt / 0.05, 1)
    f = f0 * (f1 / f0) ** glide
    place(buf, np.sin(2 * np.cumsum(np.pi * f / SR)) * env(len(tt), 0.002, 0.06), 0.0)
    place(buf, 0.3 * np.sin(2 * np.pi * f1 * t(0.1)) * env(int(0.1 * SR), 0.002, 0.04), 0.09)
    return buf


def finish(x, rms_db=-26.0):
    n = int(0.18 * SR)
    ir = rng.standard_normal(n) * np.exp(-np.arange(n) / SR / 0.045)
    ir /= np.sqrt((ir ** 2).sum())
    wet = np.fft.irfft(np.fft.rfft(x, len(x) + n) * np.fft.rfft(ir, len(x) + n))
    y = np.zeros(len(x) + n)
    y[: len(x)] += x
    y += 0.12 * wet
    fade = int(0.02 * SR)
    y[-fade:] *= np.linspace(1, 0, fade)
    loud = y[np.abs(y) > 0.05 * np.abs(y).max()]
    y *= 10 ** (rms_db / 20) / np.sqrt((loud ** 2).mean())
    y *= min(1.0, 0.5 / np.abs(y).max())           # never over -6 dBFS
    return y[: np.nonzero(np.abs(y) > 1e-4)[0][-1] + 1]


OUT.mkdir(parents=True, exist_ok=True)
for name, (f0, f1) in (("clip-write", (1040, 520)), ("clip-read", (520, 1040))):
    y = finish(drop(f0, f1))
    with wave.open(str(OUT / f"{name}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    print(f"{name}.wav  {len(y) / SR * 1000:.0f} ms")
