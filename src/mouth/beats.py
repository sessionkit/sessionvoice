"""beats - a song's beat map, made once and kept in its sidecar.

``mouth beats FILE`` finds the song's beats and downbeats with **Beat This!** (CPJKU,
ISMIR 2024), run on the song itself, the whole mix, in the separator's venv
(:func:`beat_this`: ``beats_run.py``, the checkpoint :data:`mouth.separator.BEAT_MODEL`).
No split is needed. From what it finds (:func:`fit_beats`):

- **a line** when one holds (:func:`beat_line`): a least-squares line through the beats,
  numbered by their intervals so a missed beat is not a break, dropping any more than
  :data:`LINE_OFF_S` off it, held to the kick fit's limits below. The one is the beat
  most downbeats fall on. The map is then the one today's readers know.
- else **the beat list** (:func:`beat_list`), for a song whose tempo drifts or changes:
  every beat as found, and a bar on each downbeat. It holds when the beats come regularly
  and most bars are one length.
- else it is refused, with both reasons. The kicks are not asked: where the two have
  disagreed, it was the kicks that were wrong.

Both kinds are read through one :class:`Grid` (flow's slot, the ticks, the check). Every
beat and downbeat Beat This! found is kept in the map. Such a map is current while the
song file is. When Beat This! cannot run (not installed, an install from before it, or it
fails) the map is fitted from the drum stem, as below, and its ``method`` says why;
``--kicks`` asks for that.

**From the drum stem** (:func:`make_kicks`). It reads the drum stem ``mouth split`` made
(:mod:`mouth.split`), finds the kicks and the snares, and fits ONE straight line: beat
``k`` falls at ``c + k * beat_s``. It writes the map beside the stems as ``beats.json``
and prints it. A split makes the map too, once its outputs are in place. The tempo must
be steady; the kicks need not be on every beat, or mostly on the beat at all.

**The kicks.** The mouth's ffmpeg decodes the stem to mono at :data:`RATE` (files
only). The 40-180 Hz band's envelope is taken with zero-phase filters, and a kick is a
peak of the envelope's rise on a 1 ms grid: at least :data:`PEAK_REL` of the tallest
rise, and at least :data:`PEAK_GAP_S` from a taller one. numpy only: the band filter is a
Butterworth's response applied twice in the frequency domain, as a forward-backward
filter applies it.

**The tempo** (:func:`tempo`). No kick is numbered to find it: numbering by the median
interval rounds a kick half a beat off the wrong way as often as not, and a syncopated
song's line then comes out a few thousandths wrong and never recovers. Each tempo within
:data:`TEMPO_SPAN` of the median interval is tried instead: the kick times are folded at
its beat, and the tempo they pile up at most sharply (over :data:`HARMONICS` of the beat,
so a kick on an eighth, a sixteenth or a triplet counts) is the tempo.

**The line.** The place in the beat with the most kicks starts it; a least-squares line
is fitted through the kicks within :data:`OUTLIER_S` of it and refitted, four times. A
line through hundreds of kicks pins the tempo far tighter than any one interval does.

**The beat, from the snare** (:func:`witness`). The most crowded kick is not always the
beat: in a boom bap pattern it is the "and". The snare is on 2 and 4, so the rises of
the stem's :data:`SNARE_HZ` band, folded at two beats, say which: when their most crowded
place is half a beat off the line, the beat is half a beat off the line too. The snare
is believed only when it vouches for the line: its place holds :data:`SNARE_SHARE` of its
onsets, holds more than the same fold at three beats does (a tempo three halves of the
song's passes every other check), sits within :data:`SNARE_OFF_S` of the line's eighths,
and stays there in each quarter of the song. The record's ``beat`` says who named the
beat (``by``: ``snare`` or ``kicks``) and carries the snare's numbers.

**Refused, never stored wrong.** A fit with fewer than :data:`MIN_KICKS` kicks on the
line, or whose kicks scatter more than :data:`MAX_SCATTER_MS` about it (their standard
deviation), or whose line is more than :data:`MAX_DRIFT_MS` off the kicks in any window
of :data:`DRIFT_BEATS` beats, is refused: the song has no steady beat the mouth can hold
to, or the kicks were not found. With no snare to vouch for it, the line must also keep
:data:`MIN_KEPT` of the kicks it found: a syncopated song with no snare is refused, and
so is a full mix whose bass is off the beat. Nothing is stored for a refused fit: the
line on stdout and stderr carries its numbers.

**Which beat is the one.** A guess: the first kick on a beat is a bar's first beat (a
song's beat often enters on the one). When the snare names the beats it falls on, a kick
on one of those is passed over: the one is not a snare beat. ``--one SECONDS`` names a
moment on a bar's first beat instead; it is snapped to the nearest beat of the fit, and
kept as ``named``. Bar 1 is the first bar that starts at or after 0 s.

**The check, for an ear.** ``--check OUT.wav`` renders a stretch of the song itself
(``--at``, default the first kept kick; ``--for``, default :data:`CHECK_S` s) with a tick
on each downbeat, to a WAV. Nothing plays. ``mouth play FILE --ticks`` hears the map live
(:class:`Ticks`, laid over the bed by :mod:`mouth.bed`): every beat, the bar's one higher.

**Current.** The map is current while the split's outputs are (:func:`mouth.split.current`)
and the drum stem's size and mtime are the ones it was fitted from. A new split makes the
stem new, so the map, and a ``named`` one with it, must be made again.

**Exit codes**: 0 made or current, 1 failed (ffmpeg could not read the song or the stem),
2 refused (no way to make a map, or the fit is refused).
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Optional

import numpy as np

from . import sidecar

#: The map's file, in the canonical sidecar folder beside ``split.json``.
BEATS = "beats.json"
BEATS_VERSION = 1

RATE = 4000             # the analysis rate: the kick band ends at 180 Hz
BAND_HZ = (40.0, 180.0)
BAND_ORDER = 4          # each edge; doubled by the forward-backward application
ENV_HZ = 40.0           # the envelope's smoothing
ENV_ORDER = 2
HOP_S = 0.001           # the rise is read on a 1 ms grid
PEAK_REL = 0.25         # a kick's rise: at least this share of the tallest
PEAK_GAP_S = 0.2        # and this far from a taller one
BEAT_RANGE_S = (0.3, 1.0)   # 60-200 BPM: the intervals the first period is taken from
FIRST_RUN_S = 60.0      # the first numbering: kicks within this of the first one
OUTLIER_S = 0.06        # a kick this far off the line is left out of the refit
BEATS_PER_BAR = 4

TEMPO_SPAN = 0.08       # the tempo is looked for this far either side of the median interval
HARMONICS = (1, 2, 3, 4, 6, 8)  # of the beat: eighths, triplets and sixteenths pile up too
CROWD_S = 0.015         # onsets this near a place in the beat are at that place

SNARE_RATE = 8000       # the snare band ends at 3.5 kHz
SNARE_HZ = (1500.0, 3500.0)
SNARE_SHARE = 0.4       # of the snare-band onsets, in their most crowded place in two beats
SNARE_OFF_S = 0.03      # that place: this near the line's eighths, in every quarter of the song
SNARE_QUARTER = 8       # a quarter with fewer onsets than this is not asked
SNARE_BOTH = 0.75       # the other beat holds this much of the place's count: a snare on every
                        # beat, which cannot say which beats are 2 and 4

MAX_SCATTER_MS = 15.0   # steady drum stems fit at 1-13 ms; hand-played ones at 18-29
DRIFT_BEATS = 16        # the line's offset from the kicks is read in windows this long
DRIFT_MIN = 4           # with at least this many kicks on the line
MAX_DRIFT_MS = 15.0     # steady drum stems hold within 10 ms; hand-played ones wander 20-56
MIN_KEPT = 0.8          # with no snare to vouch for the line: it keeps this much of the kicks
MIN_KICKS = 16

CHECK_S = 16.0
CHECK_RATE = 44100
TICK_HZ, TICK_S, TICK_AMP = 1500.0, 0.03, 0.5
ONE_HZ = 2500.0         # the bar's one ticks higher (the one is easy to find so)
TICKS = ("beats", "ones")   # mouth play --ticks: every beat, the one higher; --ticks-ones: the ones

EXIT_OK, EXIT_FAILED, EXIT_REFUSED = 0, 1, 2


class Refused(Exception):
    """No map can be made or kept: no way to make one, or the fit is refused."""


class Failed(Exception):
    """The song or the stem could not be read, Beat This! could not run, or the map could
    not be written."""


# ---- the kicks ------------------------------------------------------------------------------

def decode(path: Path, rate: int = RATE, start_s: float = 0.0,
           seconds: Optional[float] = None, channels: int = 1) -> np.ndarray:
    """ffmpeg, files only, to float32 at RATE. Shape (n,) mono, (n, channels) otherwise."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
           "-protocol_whitelist", "file"]
    if start_s:
        cmd += ["-ss", f"{start_s:.3f}"]
    cmd += ["-i", str(path), "-vn"]
    if seconds is not None:
        cmd += ["-t", f"{seconds:.3f}"]
    cmd += ["-f", "f32le", "-ar", str(rate), "-ac", str(channels), "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, check=False, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failed(f"ffmpeg could not run: {e}") from e
    if p.returncode != 0:
        raise Failed(f"ffmpeg could not read {path}: "
                     f"{p.stderr.decode(errors='replace').strip()[:300]}")
    x = np.frombuffer(p.stdout, dtype=np.float32)
    return x if channels == 1 else x.reshape(-1, channels)


def _zero_phase(y: np.ndarray, rate: int, gain) -> np.ndarray:
    """``y`` through a real, zero-phase response ``gain(f)``, in the frequency domain
    (padded, so nothing wraps round)."""
    n = 1 << int(np.ceil(np.log2(len(y) + rate)))
    f = np.fft.rfftfreq(n, 1.0 / rate)
    return np.fft.irfft(np.fft.rfft(y, n) * gain(f), n)[:len(y)]


def _band_gain(lo: float, hi: float, order: int):
    """A Butterworth band-pass's power response, ``|H|^2``: the magnitude a
    forward-backward filter applies."""
    w0, bw = np.sqrt(lo * hi), hi - lo

    def g(f):
        f = np.maximum(f, 1e-9)
        return 1.0 / (1.0 + ((f * f - w0 * w0) / (f * bw)) ** (2 * order))
    return g


def _low_gain(fc: float, order: int):
    return lambda f: 1.0 / (1.0 + (f / fc) ** (2 * order))


def _peaks(d: np.ndarray, height: float, distance: int) -> np.ndarray:
    """Local maxima of ``d`` at least ``height``; the tallest is kept first, and any
    lower one within ``distance`` samples of a kept one is dropped."""
    i = np.nonzero((d[1:-1] > d[:-2]) & (d[1:-1] >= d[2:]) & (d[1:-1] >= height))[0] + 1
    free = np.ones(len(d), dtype=bool)
    kept = []
    for p in i[np.argsort(-d[i], kind="stable")]:
        if free[p]:
            kept.append(p)
            free[max(0, p - distance + 1):p + distance] = False
    return np.sort(np.array(kept, dtype=np.int64))


def _rises(y: np.ndarray, rate: int, band: tuple) -> np.ndarray:
    """The onsets in ``band`` of a mono signal, in seconds from its start: the peaks of
    the rise of the band's envelope."""
    y = np.asarray(y, dtype=np.float64)
    if len(y) < rate:
        return np.zeros(0)
    env = np.abs(_zero_phase(y, rate, _band_gain(*band, BAND_ORDER)))
    env = np.maximum(_zero_phase(env, rate, _low_gain(ENV_HZ, ENV_ORDER)), 0.0)
    hop = max(1, int(round(rate * HOP_S)))
    d = np.gradient(env[::hop])
    if not np.any(d > 0):
        return np.zeros(0)
    pk = _peaks(d, float(d.max()) * PEAK_REL, int(round(PEAK_GAP_S / HOP_S)))
    return pk * hop / rate


def kick_times(y: np.ndarray, rate: int = RATE) -> np.ndarray:
    """The kicks in a mono signal, in seconds from its start."""
    return _rises(y, rate, BAND_HZ)


def snare_times(y: np.ndarray, rate: int = SNARE_RATE) -> np.ndarray:
    """The snare-band onsets in a mono signal at :data:`SNARE_RATE`, in seconds from its
    start. A clap, a rim shot and a kick's click are in the band too."""
    return _rises(y, rate, SNARE_HZ)


# ---- the fit --------------------------------------------------------------------------------

def _pile(t: np.ndarray, bpm: np.ndarray) -> np.ndarray:
    """How sharply the times ``t`` pile up when folded at each tempo's beat: the mean, over
    :data:`HARMONICS` of the beat, of the squared length of the times' mean phasor. 1 is
    every time at one place in the beat; scattered times score near 0."""
    out = np.empty(len(bpm))
    for i in range(0, len(bpm), 256):                # in rows: the whole table is too big
        z = np.exp(2j * np.pi * (bpm[i:i + 256, None] / 60.0) * t[None, :])
        out[i:i + 256] = sum(np.abs((z ** h).mean(axis=1)) ** 2 for h in HARMONICS) / len(HARMONICS)
    return out


def tempo(t: np.ndarray, hint_s: float) -> float:
    """The beat, in seconds, the kicks ``t`` pile up at most sharply, within
    :data:`TEMPO_SPAN` of ``hint_s``. The step follows the song's length: a longer song
    tells two close tempos apart, and has a narrower peak to miss."""
    hint = 60.0 / hint_s
    step = 0.9 / max(float(t[-1] - t[0]), 1.0)       # BPM; a quarter of the top harmonic's peak
    coarse = np.arange(hint * (1 - TEMPO_SPAN), hint * (1 + TEMPO_SPAN), step)
    best = coarse[int(_pile(t, coarse).argmax())]
    fine = np.linspace(best - step, best + step, 41)
    return 60.0 / float(fine[int(_pile(t, fine).argmax())])


def _crowd(x: np.ndarray, period: float, tol: float = CROWD_S) -> tuple[float, float]:
    """The most crowded place of the times ``x`` folded at ``period``: the place (the
    median of the times in the fullest window ``2 * tol`` wide) and the share of ``x``
    within ``tol`` of it."""
    ph = np.sort(np.asarray(x, dtype=np.float64) % period)
    ext = np.concatenate([ph, ph + period])
    n = np.searchsorted(ext, ph + 2 * tol, side="right") - np.arange(len(ph))
    i = int(n.argmax())
    place = float(np.median(ext[i:i + n[i]])) % period
    d = np.abs(ph - place)
    return place, float(np.mean(np.minimum(d, period - d) <= tol))


def _line(t: np.ndarray, T: float, c: float) -> tuple[float, float]:
    """The least-squares line through the kicks within :data:`OUTLIER_S` of the grid
    ``c + n * T``, refitted four times."""
    for _ in range(4):
        n = np.round((t - c) / T)
        keep = np.abs(t - (c + n * T)) < OUTLIER_S
        if keep.sum() < 2 or len(np.unique(n[keep])) < 2:
            break
        T, c = np.polyfit(n[keep], t[keep], 1)
    return float(T), float(c)


def witness(s: Optional[np.ndarray], T: float, c: float) -> dict:
    """What the snare-band onsets ``s`` say of the line ``c + n * T``. ``ok``: they vouch
    for it, and then ``shift`` (``half`` or ``none``) is where the beat is against the
    line and ``parity`` which of its beats the snare falls on (0 or 1 of every two, None
    when it falls on both). Not ``ok``: ``why``."""
    if s is None:
        return {"ok": False, "why": "no snare band was read"}
    s = np.sort(np.asarray(s, dtype=np.float64))
    out: dict = {"ok": False, "onsets": int(len(s))}
    if len(s) < MIN_KICKS:
        return {**out, "why": f"{len(s)} snare-band onsets; it takes {MIN_KICKS}"}
    place, share = _crowd(s - c, 2 * T)
    share3 = _crowd(s - c, 3 * T)[1]
    off = (place + T / 4) % (T / 2) - T / 4          # against the line's eighths
    half = abs((place + T / 2) % T - T / 2) > T / 4  # nearer the half beat than the beat
    moves = 0.0
    for part in np.array_split(s, 4):
        if len(part) >= SNARE_QUARTER:
            q = _crowd(part - c, 2 * T)[0]
            moves = max(moves, abs((q - place + T) % (2 * T) - T))
    out.update(share=round(share, 3), share_3=round(share3, 3), off_ms=round(off * 1000, 1),
               moves_ms=round(moves * 1000, 1), shift="half" if half else "none")
    why = []
    if share < SNARE_SHARE:
        why.append(f"its fullest place in two beats holds {share:.0%} of {len(s)} onsets "
                   f"(under {SNARE_SHARE:.0%})")
    if share3 >= share:
        why.append("it comes every three beats of this tempo, not every two")
    if abs(off) > SNARE_OFF_S:
        why.append(f"it sits {abs(off) * 1000:.0f} ms off the line's eighths "
                   f"(over {SNARE_OFF_S * 1000:g})")
    if moves > SNARE_OFF_S:
        why.append(f"its place moves {moves * 1000:.0f} ms between quarters of the song "
                   f"(over {SNARE_OFF_S * 1000:g})")
    if why:
        return {**out, "why": "; ".join(why)}
    # which beats it falls on: both, when the other beat is nearly as full
    cb = c + (T / 2 if half else 0.0)
    k = np.round((s - cb) / T)
    on = np.abs(s - (cb + k * T)) <= SNARE_OFF_S
    its = int(round((place + c - cb) / T)) % 2
    mine, other = int(np.sum(on & (k % 2 == its))), int(np.sum(on & (k % 2 != its)))
    return {**out, "ok": True, "parity": None if other >= SNARE_BOTH * mine else its}


def fit(t: np.ndarray, snares: Optional[np.ndarray] = None,
        beats_per_bar: int = BEATS_PER_BAR) -> dict:
    """The line through the kicks ``t`` (seconds): ``beat_s``, ``c`` (beat 0's time), the
    fit's numbers and ``beat`` (who named the beat, and the first kick that can be a
    one). ``snares``: the snare-band onsets, when there are any to ask. Raises
    :class:`Refused` with the numbers in its message."""
    t = np.asarray(t, dtype=np.float64)
    if len(t) < MIN_KICKS:
        raise Refused(f"{len(t)} kicks found; a fit needs {MIN_KICKS}")
    iv = np.diff(t)
    iv = iv[(iv > BEAT_RANGE_S[0]) & (iv < BEAT_RANGE_S[1])]
    if len(iv) < MIN_KICKS:
        raise Refused(f"only {len(iv)} kick intervals between {BEAT_RANGE_S[0]} and "
                      f"{BEAT_RANGE_S[1]} s: no steady beat")
    T = tempo(t, float(np.median(iv)))
    T, c = _line(t, T, _crowd(t, T)[0])
    n = np.round((t - c) / T)
    res = t - (c + n * T)
    keep = np.abs(res) < OUTLIER_S
    used = int(keep.sum())
    drift = 0.0                                      # the line against the kicks, window by window
    if used:
        for a in np.arange(n[keep].min(), n[keep].max() + 1, DRIFT_BEATS):
            w = keep & (n >= a) & (n < a + DRIFT_BEATS)
            if w.sum() >= DRIFT_MIN:
                drift = max(drift, abs(float(np.median(res[w]))))
    wit = witness(snares, T, c)
    cb = c + (T / 2 if wit["ok"] and wit["shift"] == "half" else 0.0)
    kb = np.round((t - cb) / T)
    can = np.abs(t - (cb + kb * T)) < (SNARE_OFF_S if wit["ok"] else OUTLIER_S)
    if wit["ok"] and wit["parity"] is not None:
        can &= (kb % 2 != wit["parity"])             # the one is not a beat the snare is on
    out = {
        "beat_s": round(float(T), 6), "bpm": round(60.0 / float(T), 4), "c": float(cb),
        "beats_per_bar": beats_per_bar,
        "fit": {"kicks_found": int(len(t)), "kicks_used": used,
                "span_s": ([round(float(t[keep][0]), 3), round(float(t[keep][-1]), 3)]
                           if used else None),
                "scatter_ms": round(float(res[keep].std() * 1000), 2) if used else None,
                "max_ms": round(float(np.abs(res[keep]).max() * 1000), 2) if used else None,
                "drift_ms": round(drift * 1000, 2)},
        "beat": {"by": "snare" if wit["ok"] else "kicks",
                 "first_s": round(float(t[can][0]), 3) if can.any() else None,
                 "snare": {k: v for k, v in wit.items() if k != "ok"}},
    }
    why = []
    if used < MIN_KICKS:
        why.append(f"{used} kicks on the line; a fit needs {MIN_KICKS}")
    if not wit["ok"] and used < MIN_KEPT * len(t):
        why.append(f"the line keeps {used} of {len(t)} kicks (under {MIN_KEPT:.0%}), and no "
                   f"snare vouches for it: {wit['why']}")
    if used and out["fit"]["scatter_ms"] > MAX_SCATTER_MS:
        why.append(f"the kicks scatter {out['fit']['scatter_ms']} ms about the line "
                   f"(over {MAX_SCATTER_MS:g})")
    if out["fit"]["drift_ms"] > MAX_DRIFT_MS:
        why.append(f"the line is {out['fit']['drift_ms']} ms off the kicks in one stretch of "
                   f"{DRIFT_BEATS} beats (over {MAX_DRIFT_MS:g})")
    if why:
        raise Refused("no steady beat to hold to: " + "; ".join(why) +
                      f" ({out['bpm']} BPM as fitted)")
    return out


def place_one(m: dict, one_s: Optional[float] = None) -> dict:
    """Name the one: the beat nearest ``one_s`` (``named``), else the fit's ``beat.first_s``:
    the first kick that can be a one (``guess``), or on a Beat This! line the first beat
    the downbeats' vote put on one (``beat_this``); else the first kick it kept. Adds
    ``one`` (``t``, ``bar``, ``by``) and ``bar1_s``."""
    T, c, bpb = m["beat_s"], m["c"], m["beats_per_bar"]
    beat = m.get("beat") or {}
    by = ("named" if one_s is not None else
          "beat_this" if beat.get("by") == "beat_this" and beat.get("one") != "guess"
          else "guess")
    first = beat.get("first_s")
    at = float(one_s if one_s is not None else
               first if first is not None else m["fit"]["span_s"][0])
    k = round((at - c) / T)                         # the beat index of the one
    t_one = c + k * T
    bar_s = bpb * T
    back = int(np.floor(t_one / bar_s + 1e-9))      # whole bars between 0 s and the one
    bar1 = t_one - back * bar_s
    m = dict(m)
    m["bar_s"] = round(bar_s, 6)
    m["bar1_s"] = round(bar1, 4)
    m["one"] = {"t": round(t_one, 4), "bar": back + 1, "by": by,
                **({"named_s": float(one_s)} if one_s is not None else {})}
    return m


def downbeats(m: dict, t0: float, t1: float) -> np.ndarray:
    """The map's downbeats in ``[t0, t1)``, seconds."""
    return Grid(m).downbeats(t0, t1)


# ---- Beat This! -------------------------------------------------------------------------------

BT_RATE = 22050             # what the runner reads: mono float at the rate the model hears
BT_THREADS = 4
BT_TIMEOUT_S = 300.0
MIN_BEATS = 16
LINE_OFF_S = 0.04           # a beat this far off the line is left out of the refit
STRAY = 0.3                 # an interval this far off a whole number of beats: a stray beat
LIST_WINDOW = 4             # a beat interval is judged against the median of this many each side
LIST_TOL = 0.12             # and is regular within this share of it
LIST_REGULAR = 0.95         # a beat list holds when this share of its intervals is regular
LIST_BARS = 0.75            # and this share of its bars are the most common length
MIN_BARS = 4
SNAP_S = 0.07               # a downbeat this near a beat is on that beat
ONE_VOTES = 0.6             # a line holds only when this share of its downbeats agree on the one
MIN_VOTES = 5               # with fewer downbeats than this on it, the one is a guess
GRIDS = ("line", "beats")


def beat_this_argv(bm: dict) -> list[str]:
    """The runner's command line: the separator venv's python, ``beats_run.py``, the
    checkpoint and its pin (``bm``: :func:`mouth.separator.beat_model`)."""
    from . import separator
    try:
        runner = separator.separator_file("beats_run.py")
    except separator.NoSeparatorFile as e:
        raise Failed(str(e)) from e
    return [bm["python"], str(runner), "--model", bm["path"], "--sha256", bm["sha256"],
            "--threads", str(BT_THREADS)]


def _lower() -> None:
    """In the child, before exec: run below the audio threads, as a split does (and, as
    a split does, at its parent's priority where a sandbox refuses the call)."""
    from . import split as _split
    _split._lower()


def beat_this(path: Path, bm: dict, timeout: float = BT_TIMEOUT_S) -> dict:
    """Beat This!'s beats and downbeats for the song at PATH, from the whole mix: the
    runner's JSON line (``beat_times``, ``downbeat_times``, ``versions``, ``run_s``).
    :class:`Failed` when ffmpeg or the runner cannot run, or it reports no success."""
    argv = beat_this_argv(bm)
    pcm = decode(path, BT_RATE).tobytes()
    try:
        p = subprocess.run(argv, input=pcm, capture_output=True, timeout=timeout,
                           env={**os.environ, "HF_HUB_OFFLINE": "1"}, preexec_fn=_lower)
    except subprocess.TimeoutExpired as e:
        raise Failed(f"Beat This! ran past {timeout:.0f} s and was stopped") from e
    except OSError as e:
        raise Failed(f"cannot run Beat This! ({argv[0]}): {e}") from e
    line = None
    for raw in reversed(p.stdout.decode(errors="replace").strip().splitlines()):
        try:
            line = json.loads(raw)
            break
        except ValueError:
            continue
    if p.returncode != 0 or not isinstance(line, dict) or not line.get("ok"):
        detail = (line or {}).get("detail") if isinstance(line, dict) else None
        tail = p.stderr.decode(errors="replace").strip().splitlines()[-1:] or [""]
        raise Failed(f"Beat This! failed: {detail or tail[0][:200] or f'exit {p.returncode}'}")
    return line


def _number(b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Beat numbers from the intervals, at the median one: two beats' gap is a beat the
    model missed; an interval more than :data:`STRAY` off a whole number of beats drops
    its later beat. Returns (numbers, the indices of the beats kept)."""
    T0 = float(np.median(np.diff(b)))
    n, keep = [0], [0]
    for i in range(1, len(b)):
        r = (b[i] - b[keep[-1]]) / T0
        k = int(round(r))
        if k < 1 or abs(r - k) > STRAY:
            continue
        n.append(n[-1] + k)
        keep.append(i)
    return np.asarray(n), np.asarray(keep)


def _votes(t: np.ndarray, n: np.ndarray, ok: np.ndarray, dn: np.ndarray, per: int) -> np.ndarray:
    """How many downbeats fall on each beat number mod PER, among the beats OK."""
    votes = np.zeros(per, dtype=int)
    for x in dn:
        j = int(np.argmin(np.abs(t - x)))
        if abs(t[j] - x) <= SNAP_S and ok[j]:
            votes[n[j] % per] += 1
    return votes


def beat_line(b: np.ndarray, dn: np.ndarray, beats_per_bar: int = BEATS_PER_BAR) -> tuple[dict, list]:
    """One line through Beat This!'s beats: the map today's readers know. A least-squares
    line through the numbered beats, dropping any more than :data:`LINE_OFF_S` off it and
    refitting until none drop. The one: the beat number (mod the bar) most downbeats fall
    on, a majority vote, so a stray downbeat cannot move it. Returns the map's fields and
    why it does not hold (empty when it does): the kick fit's gates, on beats."""
    n, ki = _number(b)
    t = b[ki]
    keep = np.ones(len(t), bool)
    for _ in range(20):
        T, c = np.polyfit(n[keep], t[keep], 1)
        res = t - (c + n * T)
        new = np.abs(res) <= LINE_OFF_S
        if (new == keep).all() or new.sum() < 2:
            break
        keep = new
    used = int(keep.sum())
    drift = 0.0
    for a in range(int(n[keep].min()), int(n[keep].max()) + 1, DRIFT_BEATS):
        w = keep & (n >= a) & (n < a + DRIFT_BEATS)
        if w.sum() >= DRIFT_MIN:
            drift = max(drift, abs(float(np.median(res[w]))))
    votes = _votes(t, n, keep, dn, beats_per_bar)
    voted = int(votes.sum()) >= MIN_VOTES
    share = float(votes.max() / votes.sum()) if votes.sum() else 0.0
    phase = int(votes.argmax()) if voted else 0
    on = keep & (n % beats_per_bar == phase)
    out = {
        "grid": "line", "beat_s": round(float(T), 6), "bpm": round(60.0 / float(T), 4),
        "c": float(c), "beats_per_bar": beats_per_bar,
        "fit": {"by": "beat_this", "beats_found": int(len(b)), "beats_used": used,
                "downbeats": int(len(dn)),
                "span_s": [round(float(t[keep][0]), 3), round(float(t[keep][-1]), 3)],
                "scatter_ms": round(float(res[keep].std() * 1000), 2),
                "max_ms": round(float(np.abs(res[keep]).max() * 1000), 2),
                "drift_ms": round(drift * 1000, 2),
                "one_votes": round(share, 3), "one_voters": int(votes.sum())},
        "beat": {"by": "beat_this", "one": "votes" if voted else "guess",
                 "first_s": round(float(t[on][0]), 3) if on.any() else None},
    }
    why = []
    if voted and share < ONE_VOTES:
        why.append(f"its downbeats do not agree on a one in {beats_per_bar}: {share:.0%} on "
                   f"the likeliest (under {ONE_VOTES:.0%})")
    if used < MIN_BEATS:
        why.append(f"{used} beats on the line; a line needs {MIN_BEATS}")
    if used < MIN_KEPT * len(b):
        why.append(f"the line keeps {used} of {len(b)} beats (under {MIN_KEPT:.0%})")
    if out["fit"]["scatter_ms"] > MAX_SCATTER_MS:
        why.append(f"the beats scatter {out['fit']['scatter_ms']} ms about it "
                   f"(over {MAX_SCATTER_MS:g})")
    if out["fit"]["drift_ms"] > MAX_DRIFT_MS:
        why.append(f"it is {out['fit']['drift_ms']} ms off the beats in one stretch of "
                   f"{DRIFT_BEATS} (over {MAX_DRIFT_MS:g})")
    return out, why


def beat_list(b: np.ndarray, dn: np.ndarray) -> tuple[dict, list]:
    """Beat This!'s beats themselves, for a song whose tempo drifts or changes: every beat
    as found, and a bar on each downbeat (snapped to its beat, within :data:`SNAP_S`).
    It holds when the beats come regularly (:data:`LIST_REGULAR` of the intervals within
    :data:`LIST_TOL` of their neighbours' median) and the bars agree on a length
    (:data:`LIST_BARS` of them the most common one). Returns the fields and why not."""
    iv = np.diff(b)
    loc = np.array([np.median(iv[max(0, i - LIST_WINDOW):i + LIST_WINDOW + 1])
                    for i in range(len(iv))])
    regular = float(np.mean(np.abs(iv / loc - 1) <= LIST_TOL))
    idx = sorted({int(np.argmin(np.abs(b - x))) for x in dn
                  if float(np.min(np.abs(b - x))) <= SNAP_S})
    bars = np.diff(idx)
    if len(bars):
        lens, counts = np.unique(bars, return_counts=True)
        per, share = int(lens[counts.argmax()]), float(counts.max() / counts.sum())
    else:
        per, share = BEATS_PER_BAR, 0.0
    local = 60.0 / loc
    out = {
        "grid": "beats", "beat_s": round(float(np.median(iv)), 6),
        "bpm": round(60.0 / float(np.median(iv)), 4), "beats_per_bar": per,
        "bar_times": [round(float(b[i]), 3) for i in idx],
        "fit": {"by": "beat_this", "beats_found": int(len(b)), "downbeats": int(len(dn)),
                "span_s": [round(float(b[0]), 3), round(float(b[-1]), 3)],
                "regular": round(regular, 3), "bars": int(len(bars)),
                "bars_at_length": round(share, 3),
                "bpm_range": [round(float(np.percentile(local, 5)), 1),
                              round(float(np.percentile(local, 95)), 1)]},
        "beat": {"by": "beat_this", "first_s": round(float(b[idx[0]]), 3) if idx else None},
    }
    why = []
    if len(idx) < MIN_BARS + 1:
        why.append(f"{len(idx)} downbeats on beats; a beat list needs {MIN_BARS + 1}")
    if regular < LIST_REGULAR:
        why.append(f"{regular:.0%} of the beats come regularly (under {LIST_REGULAR:.0%})")
    if share < LIST_BARS:
        why.append(f"{share:.0%} of the bars are {per} beats long (under {LIST_BARS:.0%})")
    return out, why


def fit_beats(beats_s, downbeats_s, beats_per_bar: int = BEATS_PER_BAR) -> dict:
    """The map from Beat This!'s beats and downbeats: a line when one holds (a steady
    song, read exactly as a kick map is), else the beat list when it holds (a song whose
    tempo drifts or changes), else :class:`Refused` with both reasons."""
    b = np.sort(np.asarray(beats_s, dtype=np.float64))
    dn = np.sort(np.asarray(downbeats_s, dtype=np.float64))
    if len(b) < MIN_BEATS:
        raise Refused(f"no steady beat to hold to: Beat This! found {len(b)} beats; a map "
                      f"needs {MIN_BEATS}")
    line, why_line = beat_line(b, dn, beats_per_bar)
    if not why_line:
        return line
    lst, why_list = beat_list(b, dn)
    if not why_list:
        lst["fit"]["line"] = "; ".join(why_line)
        return lst
    raise Refused("no steady beat to hold to: as one line, " + "; ".join(why_line) +
                  f" ({line['bpm']} BPM as fitted); as a beat list, " + "; ".join(why_list))


def place_list(m: dict, beats_s, one_s: Optional[float] = None) -> dict:
    """A beat list's one and bar 1: the first downbeat (``beat_this``), or the beat nearest
    ``one_s`` (``named``): every bar then moves by the same number of beats, so that beat
    starts one. Adds ``one``, ``bar1_s`` and ``bar_s`` (the median bar, for show)."""
    m = dict(m)
    b = np.sort(np.asarray(beats_s, dtype=np.float64))
    bt = np.asarray(m["bar_times"], dtype=np.float64)
    idx = np.array([int(np.argmin(np.abs(b - x))) for x in bt])
    one = {"by": "beat_this"}
    if one_s is not None:
        j = int(np.argmin(np.abs(b - one_s)))
        near = int(idx[np.argmin(np.abs(idx - j))])
        per = int(m["beats_per_bar"])
        shift = (j - near) % per
        shift = shift - per if shift > per // 2 else shift
        idx = idx + shift
        idx = idx[(idx >= 0) & (idx < len(b))]
        m["bar_times"] = [round(float(b[i]), 3) for i in idx]
        one = {"by": "named", "named_s": float(one_s), "t": round(float(b[j]), 4)}
    g = Grid(m)
    m["bar_s"] = round(float(np.median(np.diff(m["bar_times"]))), 6)
    m["bar1_s"] = round(g.downbeat(0), 4)
    t_one = one.pop("t", m["bar_times"][0])
    m["one"] = {"t": round(float(t_one), 4), "bar": g.bar_at(t_one), **one}
    return m


class Grid:
    """A map's bars and beats, whichever its kind. ``line`` (a kick map, or a steady
    song's Beat This! map): bar ``k`` starts at ``bar1_s + k * bar_s``. ``beats`` (a song
    whose tempo moves): bar ``k`` starts at its listed time, ``bar_times``; before the
    first and after the last the bars go on at the length of the nearest four. Either way
    bar ``k`` is bar number ``k + 1``, and bar 1 is the first that starts at or after 0 s."""

    def __init__(self, m: dict) -> None:
        self.kind = m.get("grid") or "line"
        self.per = int(m.get("beats_per_bar") or BEATS_PER_BAR)
        if self.kind == "beats":
            d = np.asarray(m["bar_times"], dtype=np.float64)
            self.d = d
            self.head = float(np.median(np.diff(d[:5])))
            self.tail = float(np.median(np.diff(d[-5:])))
            self.k0 = int(np.floor(d[0] / self.head + 1e-9))    # bars before the first, from 0 s
            b = np.asarray(m.get("beat_times") or [], dtype=np.float64)
            self.b = b if len(b) else d
            self.bhead = float(np.median(np.diff(self.b[:9]))) if len(self.b) > 1 else self.head / self.per
            self.btail = float(np.median(np.diff(self.b[-9:]))) if len(self.b) > 1 else self.tail / self.per
        else:
            self.bar_s, self.b1 = float(m["bar_s"]), float(m["bar1_s"])
            self.beat_s = float(m.get("beat_s") or self.bar_s / self.per)

    def downbeat(self, k: int) -> float:
        """Bar ``k``'s first beat, seconds."""
        if self.kind != "beats":
            return self.b1 + k * self.bar_s
        j = k - self.k0
        if j < 0:
            return float(self.d[0] + j * self.head)
        if j >= len(self.d):
            return float(self.d[-1] + (j - len(self.d) + 1) * self.tail)
        return float(self.d[j])

    def first_at(self, t: float) -> int:
        """The first bar that starts at or after ``t``."""
        if self.kind != "beats":
            return math.ceil((t - self.b1) / self.bar_s - 1e-9)
        d = self.d
        if t <= d[0]:
            j = math.ceil((t - d[0]) / self.head - 1e-9)
        elif t > d[-1]:
            j = len(d) - 1 + math.ceil((t - d[-1]) / self.tail - 1e-9)
        else:
            j = int(np.searchsorted(d, t - 1e-9, side="left"))
        return j + self.k0

    def bar_at(self, t: float) -> int:
        """The bar number of the downbeat nearest ``t``."""
        if self.kind != "beats":
            return int(round((t - self.b1) / self.bar_s)) + 1
        k = self.first_at(t)
        if abs(self.downbeat(k - 1) - t) < abs(self.downbeat(k) - t):
            k -= 1
        return k + 1

    def downbeats(self, t0: float, t1: float) -> np.ndarray:
        """The downbeats in ``[t0, t1)``."""
        k0, k1 = self.first_at(t0), self.first_at(t1)
        return np.array([self.downbeat(k) for k in range(k0, k1)], dtype=np.float64)

    def beats(self, t0: float, t1: float) -> list:
        """``(t, one)`` for each beat in ``[t0, t1)``: ``one`` when it starts a bar."""
        if self.kind != "beats":
            out = []
            for k in range(math.ceil((t0 - self.b1) / self.beat_s - 1e-9),
                           math.ceil((t1 - self.b1) / self.beat_s - 1e-9)):
                out.append((self.b1 + k * self.beat_s, k % self.per == 0))
            return out
        b = self.b
        ts = list(b[(b >= t0) & (b < t1)])
        if t0 < b[0]:                                   # before the first listed beat
            i = math.ceil((t0 - b[0]) / self.bhead - 1e-9)
            ts = [b[0] + j * self.bhead for j in range(i, 0) if t0 <= b[0] + j * self.bhead < t1] + ts
        if t1 > b[-1]:                                  # after the last
            j = 1
            while b[-1] + j * self.btail < t1:
                if b[-1] + j * self.btail >= t0:
                    ts.append(b[-1] + j * self.btail)
                j += 1
        out = []
        for t in ts:
            k = self.first_at(t - SNAP_S / 2)
            out.append((float(t), abs(self.downbeat(k) - t) <= SNAP_S / 2))
        return out


# ---- the sidecar ----------------------------------------------------------------------------

def _stem(path: Path, d: Optional[Path] = None) -> tuple[Path, dict]:
    """The current split's drum stem and its manifest, or :class:`Refused`."""
    from . import split as _split

    m = _split.current(path, d)
    if m is None:
        raise Refused(f"no current split of {path}: run `mouth split {path}` first")
    folder = sidecar.canonical_dir(path, d)
    stem = folder / m["outputs"]["drums"]
    return stem, m


def _stat(p: Path) -> dict:
    st = p.stat()
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns}


def read(path, d: Optional[Path] = None) -> Optional[dict]:
    """The stored map when it is current, else None. A map from the song itself (Beat
    This!, ``source_stat``) is current while the song file's size and mtime are the ones it
    was made from; a map from the drum stem (``stem_stat``) while the split is current and
    its drum stem is the one it was fitted from."""
    path = Path(os.path.expanduser(str(path))).resolve()
    f = sidecar.canonical_dir(path, d) / BEATS
    try:
        rec = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or rec.get("version") != BEATS_VERSION:
        return None
    if rec.get("grid", "line") not in GRIDS:
        return None
    if "source_stat" in rec:
        try:
            return rec if rec["source_stat"] == _stat(path) else None
        except OSError:
            return None
    try:
        stem, _m = _stem(path, d)
        cur = _stat(stem)
    except (Refused, OSError):
        return None
    if rec.get("stem_stat") != cur:
        return None
    return rec


def _write(folder: Path, rec: dict) -> None:
    tmp = folder / f".{BEATS}.{os.getpid()}"
    tmp.write_text(json.dumps(rec, indent=1) + "\n")
    os.replace(tmp, folder / BEATS)


#: How a map is made: by Beat This! on the song, or by the kicks of its drum stem.
BYS = ("beat_this", "kicks")
KICKS_WHY = "kept to the drum stem (--kicks, or --one on a map from it)"


def made_by(rec: dict) -> str:
    """Which of :data:`BYS` made the stored map ``rec``: a map from the song is Beat
    This!'s, a map from the drum stem the kicks' (a hand map from Beat This!'s beats with a
    ``stem_stat`` counts as the stem's: it is kept and made as one)."""
    return "beat_this" if "source_stat" in rec else "kicks"


def make(path, one_s: Optional[float] = None, d: Optional[Path] = None,
         by: Optional[str] = None) -> dict:
    """Make the map and store it. ``by`` None: from Beat This! on the song itself when it
    is installed (:func:`make_beat_this`), else from the current split's drum stem
    (:func:`make_kicks`), saying why. ``by`` ``kicks``: the drum stem only. ``by``
    ``beat_this``: Beat This! only; refused or failed when it cannot run, nothing touched.
    Returns the stored record; raises :class:`Refused` (nothing is stored: no way to make
    one, or the fit refused) or :class:`Failed`. A song Beat This! refuses is refused: the
    kicks are not asked instead."""
    from . import separator
    if by is not None and by not in BYS:
        raise ValueError(f"beats: by {by!r} is not one of {', '.join(BYS)}")
    path = Path(os.path.expanduser(str(path))).resolve()
    why = KICKS_WHY if by == "kicks" else None
    if by != "kicks":
        bm = separator.beat_model()
        if bm is None:
            why = f"Beat This! is not installed (`{separator.INSTALL}`)"
        elif not path.is_file():
            why = "Beat This! reads local files only"
        else:
            try:
                return make_beat_this(path, bm, one_s, d)
            except Failed as e:
                if by == "beat_this":
                    raise
                why = str(e)
        if by == "beat_this":
            raise Refused(f"asked for Beat This! (--beat-this): {why}")
    return make_kicks(path, one_s, d, why)


def make_beat_this(path: Path, bm: dict, one_s: Optional[float] = None,
                   d: Optional[Path] = None) -> dict:
    """The map from Beat This! on the song file PATH (the whole mix: no split needed),
    stored in its sidecar: a line, or a beat list (:func:`fit_beats`). Keeps every beat and
    downbeat the model found. :class:`Refused` or :class:`Failed`; nothing stored then."""
    before = _stat(path)
    got = beat_this(path, bm)
    bt, dn = got.get("beat_times") or [], got.get("downbeat_times") or []
    g = fit_beats(bt, dn)
    g = place_one(g, one_s) if g["grid"] == "line" else place_list(g, bt, one_s)
    ver = got.get("versions") or {}
    rec = {"version": BEATS_VERSION, "made_t": round(time.time(), 3), "source_stat": before,
           "method": (f"Beat This! {ver.get('beat_this', '?')} (CPJKU, checkpoint "
                      f"{Path(bm['path']).name}) on the whole song: "
                      + ("a least-squares line through its beats, the one where most of its "
                         "downbeats fall" if g["grid"] == "line" else
                         "its own beats and downbeats, the tempo drifting or changing")),
           **{k: v for k, v in g.items() if k != "c"},
           "beat_times": [round(float(x), 3) for x in bt],
           "downbeat_times": [round(float(x), 3) for x in dn],
           "beat_this": {"run_s": got.get("run_s"), "versions": ver}}
    folder = sidecar.canonical_dir(path, d)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _write(folder, rec)
    except OSError as e:
        raise Failed(f"cannot write the map into {folder}: {e}") from e
    return rec


def make_kicks(path: Path, one_s: Optional[float] = None, d: Optional[Path] = None,
               why: Optional[str] = None) -> dict:
    """The map from the current split's drum stem (the kicks and the snares), stored.
    WHY: why Beat This! did not make it; said in the method, and in a refusal."""
    try:
        stem, m = _stem(path, d)
    except Refused as e:
        raise Refused(f"{e}; {why}" if why else str(e)) from e
    folder = sidecar.canonical_dir(path, d)
    before = _stat(stem)
    t = kick_times(decode(stem), RATE)
    sn = snare_times(decode(stem, SNARE_RATE), SNARE_RATE)
    base = {"version": BEATS_VERSION, "made_t": round(time.time(), 3),
            "stem": m["outputs"]["drums"], "stem_stat": before,
            "method": "tempo the kick rises pile up at (40-180 Hz envelope, 1 ms grid), a "
                      "least-squares line through the kicks on it, the beat from the "
                      "1.5-3.5 kHz rises when they vouch for the line"
                      + (f" (not Beat This!: {why})" if why else "")}
    try:
        g = place_one(fit(t, sn), one_s)
    except Refused as e:
        raise Refused(f"{e} (not Beat This!: {why})" if why else str(e)) from e
    rec = {**base, **{k: v for k, v in g.items() if k != "c"}}
    _write(folder, rec)
    return rec


def check(path, out: Path, at_s: Optional[float] = None, seconds: float = CHECK_S,
          d: Optional[Path] = None) -> dict:
    """Render ``seconds`` of the song from ``at_s`` with a tick on each downbeat, to the
    WAV ``out``. Nothing plays."""
    path = Path(os.path.expanduser(str(path))).resolve()
    rec = read(path, d)
    if rec is None:
        raise Refused(f"no beat map for {path}: run `mouth beats {path}` first")
    at = float(rec["fit"]["span_s"][0] if at_s is None else at_s)
    x = decode(path, CHECK_RATE, start_s=at, seconds=seconds, channels=2).copy()
    n = int(TICK_S * CHECK_RATE)
    k = np.arange(n) / CHECK_RATE
    tick = (TICK_AMP * np.sin(2 * np.pi * TICK_HZ * k) * np.hanning(n)).astype(np.float32)
    marks = Grid(rec).downbeats(at, at + len(x) / CHECK_RATE)
    for t in marks:
        i = int(round((t - at) * CHECK_RATE))
        j = min(len(x), i + n)
        if 0 <= i < len(x):
            x[i:j] += tick[:j - i, None]
    peak = float(np.abs(x).max()) if len(x) else 0.0
    if peak > 1.0:
        x /= peak
    out = Path(out)
    try:
        with wave.open(str(out), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(CHECK_RATE)
            w.writeframes((x * 32767).astype("<i2").tobytes())
    except OSError as e:
        raise Failed(f"cannot write the check to {out}: {e}") from e
    return {"check": str(out), "at_s": round(at, 3), "seconds": round(len(x) / CHECK_RATE, 3),
            "ticks": len(marks), "first_tick_s": round(float(marks[0]), 4) if len(marks) else None}


def tick_wave(hz: float, rate: int) -> np.ndarray:
    """One tick: :data:`TICK_S` of a ``hz`` sine under a Hann window, at :data:`TICK_AMP`."""
    n = int(TICK_S * rate)
    k = np.arange(n) / rate
    return (TICK_AMP * np.sin(2 * np.pi * hz * k) * np.hanning(n)).astype(np.float32)


class Ticks:
    """A tick on each beat of map ``m``, laid over a bed's frames as they play
    (``mouth play --ticks``), so a listener checks the map by ear against the song.

    Frame ``f`` of the bed is song time ``t0 + f / rate``, ``t0`` its ``--start`` to the
    millisecond, exactly as flow reads a bed (:meth:`mouth.flow.Music.frame`): a tick
    begins on the frame where flow would put a stress. ``beats``: every beat, the bar's
    one at :data:`ONE_HZ` and the rest at :data:`TICK_HZ`; ``ones``: the ones only. The
    grid runs back before ``bar1_s`` to the song's start, and never before it."""

    def __init__(self, m: dict, t0: float, rate: int, mode: str = "beats") -> None:
        if mode not in TICKS:
            raise ValueError(f"ticks: {mode!r} is not one of {', '.join(TICKS)}")
        self.grid = Grid(m)
        self.t0, self.rate, self.mode = float(t0), int(rate), mode
        self.beat, self.one = tick_wave(TICK_HZ, self.rate), tick_wave(ONE_HZ, self.rate)
        self.n = len(self.beat)
        self.count, self.first_s = 0, None

    def over(self, x: np.ndarray, f0: int) -> np.ndarray:
        """``x``, the bed's mono frames from frame ``f0``, with every tick that sounds in
        them added (a new array, clipped to [-1, 1]); ``x`` itself when none does. A tick
        that crosses the end of ``x`` goes on in the next call's frames."""
        if not len(x):
            return x
        lo = self.t0 + (f0 - self.n) / self.rate
        hi = self.t0 + (f0 + len(x)) / self.rate
        y = None
        for t, one in self.grid.beats(lo, hi):
            if self.mode == "ones" and not one:
                continue
            if t < 0:
                continue
            s = int(round((t - self.t0) * self.rate)) - f0   # its first frame, in x
            a, b = max(0, s), min(len(x), s + self.n)
            if a >= b:
                continue
            if y is None:
                y = np.array(x, dtype=np.float32, copy=True)
            y[a:b] += (self.one if one else self.beat)[a - s:b - s]
            if s >= 0:   # counted once: in the call its first frame falls in
                self.count += 1
                if self.first_s is None:
                    self.first_s = round(t, 4)
        if y is None:
            return x
        np.clip(y, -1.0, 1.0, out=y)
        return y

    def record(self) -> dict:
        """What the said row says of them."""
        return {"mode": self.mode, "count": self.count, "first_s": self.first_s}


def after_split(path, d: Optional[Path] = None) -> dict:
    """What a finished split adds to its JSON line: the map's summary, or why there is
    none. Never raises: a split never fails for its beat map."""
    try:
        rec = read(path, d)
        if rec is not None and "source_stat" in rec:
            return {"beats": "current", "bpm": rec["bpm"], "grid": rec.get("grid", "line")}
        rec = make(path, d=d)
    except Refused as e:
        return {"beats": "refused", "beats_detail": str(e)}
    except Exception as e:  # noqa: BLE001 - the split is done; the map is extra
        return {"beats": "failed", "beats_detail": f"{type(e).__name__}: {e}"[:300]}
    return {"beats": "made", "bpm": rec["bpm"], "grid": rec.get("grid", "line")}


# ---- mouth beats FILE -------------------------------------------------------------------------

def main(file: str, one_s: Optional[float] = None, check_out: Optional[str] = None,
         at_s: Optional[float] = None, seconds: float = CHECK_S, out=None, err=None,
         by: Optional[str] = None) -> int:
    """``mouth beats FILE [--one S] [--kicks | --beat-this] [--check OUT.wav [--at S]
    [--for S]]``: one JSON line on OUT; a refusal or failure one line on ERR as well.

    A plain call READS: a current map, whatever made it, is printed as it is, and a map
    is made only when there is none. ``by`` (``--kicks``, ``--beat-this``) makes it again
    by that method unless the current map is already its. ``--one`` makes it again by the
    method that made the current map, unless ``by`` names another."""
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    path = Path(os.path.expanduser(file)).resolve()
    line: dict = {"file": str(path)}
    code = EXIT_OK
    try:
        rec = read(path)
        method = by or (made_by(rec) if rec is not None and one_s is not None else None)
        if rec is not None and (one_s is not None or (by is not None and made_by(rec) != by)):
            rec = None                          # made again: a new one, or another method
        state = "current"
        if rec is None:
            rec, state = make(path, one_s=one_s, by=method), "made"
        line.update({"state": state, "grid": rec.get("grid", "line"), **{k: rec[k] for k in
                     ("bpm", "beat_s", "bar_s", "bar1_s", "beats_per_bar", "one", "fit",
                      "beat") if k in rec}})    # a map made before the snare was read: no beat
        if check_out:
            line.update(check(path, Path(check_out), at_s, seconds))
    except Refused as e:
        code, line = EXIT_REFUSED, {**line, "state": "refused", "detail": str(e)}
    except Failed as e:
        code, line = EXIT_FAILED, {**line, "state": "failed", "detail": str(e)}
    print(json.dumps(line, ensure_ascii=False), file=out, flush=True)
    if code != EXIT_OK:
        word = "REFUSED" if code == EXIT_REFUSED else "FAILED"
        print(f"mouth beats: {word}: {path}: {line['detail']}", file=err, flush=True)
    return code
