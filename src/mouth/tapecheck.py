"""mouth.tapecheck: the two-note slate, made in code, and the judge of a tape of it.

mouth record, design mouth-record v2, start step 6. The slate
is made in memory (no committed WAV), and a tape is read in Python, never
with ffmpeg: `read_tail` takes the last seconds of a WAV, PCM or float.

A tape that ran at the wrong speed shows the wrong pitch and the wrong
length; a tape with holes shows dropouts. `judge` returns (code, lines):
0 PASS, 1 FAIL, 2 nothing on the tape.
"""
from __future__ import annotations

import struct
import wave
from pathlib import Path

import numpy as np

SR = 48000
NOTES = [(660.0, 2.0), (880.0, 2.0)]
TOTAL = sum(d for _, d in NOTES)


def slate_samples(sr: int = SR) -> np.ndarray:
    """The slate, mono float: 0.25 s quiet, 660 Hz 2 s, 880 Hz 2 s, 0.25 s quiet."""
    parts, phase = [], 0.0
    for f, d in NOTES:
        t = np.arange(int(sr * d)) / sr
        parts.append(np.sin(phase + 2 * np.pi * f * t))
        phase += 2 * np.pi * f * d
    x = 0.25 * np.concatenate(parts)
    fade = int(sr * 0.02)
    x[:fade] *= np.linspace(0, 1, fade)
    x[-fade:] *= np.linspace(1, 0, fade)
    pad = np.zeros(int(sr * 0.25))
    return np.concatenate([pad, x, pad])


def write_slate(path: str | Path, sr: int = SR) -> Path:
    """The slate as a 16-bit stereo WAV at PATH, for the player to play."""
    x = slate_samples(sr)
    pcm = (np.stack([x, x], axis=1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    return Path(path)


def read_tail(path: str | Path, seconds: float) -> tuple[np.ndarray, int]:
    """The last SECONDS of the WAV at PATH as float frames (n, channels), and its rate.
    Reads PCM 16/24/32 and IEEE float 32 (format 3, or extensible), walking the chunks."""
    data = Path(path).read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError(f"{path}: not a WAV")
    pos, fmt, body = 12, None, None
    while pos + 8 <= len(data):
        cid, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        start = pos + 8
        if cid == b"fmt ":
            fmt = struct.unpack("<HHIIHH", data[start:start + 16])
            if fmt[0] == 0xFFFE and size >= 26:  # extensible: the sub-format's first two bytes
                fmt = (struct.unpack("<H", data[start + 24:start + 26])[0], *fmt[1:])
        elif cid == b"data":
            end = len(data) if size in (0, 0xFFFFFFFF) or start + size > len(data) else start + size
            body = data[start:end]
            break
        pos = start + size + (size & 1)
    if fmt is None or body is None:
        raise ValueError(f"{path}: no fmt or data chunk")
    code, ch, rate, _, align, bits = fmt
    n = len(body) // align
    want = min(n, int(seconds * rate))
    raw = body[(n - want) * align:n * align]
    if code == 3 and bits == 32:
        x = np.frombuffer(raw, dtype="<f4").astype(np.float64)
    elif code == 1 and bits == 16:
        x = np.frombuffer(raw, dtype="<i2") / 32768.0
    elif code == 1 and bits == 32:
        x = np.frombuffer(raw, dtype="<i4") / 2147483648.0
    elif code == 1 and bits == 24:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
        x = np.where(v >= 1 << 23, v - (1 << 24), v) / 8388608.0
    else:
        raise ValueError(f"{path}: WAV format {code} at {bits} bits is not read here")
    return x.reshape(-1, ch), rate


def _peak_hz(seg: np.ndarray, sr: int) -> float:
    n = len(seg)
    spec = np.abs(np.fft.rfft(seg * np.hanning(n)))
    k = int(np.argmax(spec[1:-1])) + 1
    a, b, c = spec[k - 1], spec[k], spec[k + 1]
    off = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
    return (k + off) * sr / n


def judge(x: np.ndarray, sr: int) -> tuple[int, list[str]]:
    """Judge frames X (n, channels) at SR as a tape of the slate."""
    mono = x.mean(axis=1) if x.ndim == 2 else x
    win = int(sr * 0.01)
    n = len(mono) // win
    if n < 10:
        return 2, [f"NOTHING ON THE TAPE: {len(mono) / sr:.1f} s"]
    env = np.sqrt((mono[:n * win].reshape(n, win) ** 2).mean(axis=1))
    top = float(np.percentile(env, 95))
    if top < 1e-4:
        return 2, [f"NOTHING ON THE TAPE: {len(mono) / sr:.1f} s, peak {np.abs(mono).max():.5f}"]
    active = env > 0.2 * top
    idx = np.where(active)[0]
    first, last = int(idx[0]), int(idx[-1])
    dur = (last - first + 1) * 0.01
    holes = int((~active[first:last + 1]).sum())
    seg = mono[first * win:(last + 1) * win]
    half, guard = len(seg) // 2, int(sr * 0.15)
    if half - 2 * guard < 64:
        return 1, [f"FAIL: only {dur:.2f} s sounding (want {TOTAL:.2f})"]
    f1 = _peak_hz(seg[guard:half - guard], sr)
    f2 = _peak_hz(seg[half + guard:len(seg) - guard], sr)
    # tiny holes: runs of 5 or more exact zeros inside the notes (a 0.3 ms gap is a click
    # the 10 ms envelope cannot see; measured on a BlackHole-clocked route)
    z = np.concatenate(([0], (seg == 0.0).astype(np.int8), [0]))
    d = np.diff(z)
    runs = np.where(d == -1)[0] - np.where(d == 1)[0]
    tiny = int((runs >= 5).sum())
    ok = (abs(f1 / NOTES[0][0] - 1) < 0.005 and abs(f2 / NOTES[1][0] - 1) < 0.005
          and abs(dur / TOTAL - 1) < 0.03 and holes == 0 and tiny == 0)
    return (0 if ok else 1), [
        "PASS" if ok else "FAIL",
        f"  tape rate {sr} Hz · notes {f1:.1f} Hz and {f2:.1f} Hz (want 660.0 and 880.0)"
        f" · sounding {dur:.2f} s (want {TOTAL:.2f}) · holes {holes} x 10 ms · tiny holes {tiny}"]


def judge_file(path: str | Path, seconds: float = 10.0) -> tuple[int, list[str]]:
    """Judge the last SECONDS of the tape at PATH."""
    try:
        x, sr = read_tail(path, seconds)
    except (OSError, ValueError) as e:
        return 1, [f"FAIL: the tape could not be read: {e}"]
    return judge(x, sr)
