"""align - where a moment of one render falls in another render of the same words.

A clone voice has no stamps: nothing says where its stressed vowel is. A Kokoro voice
does. So the same line is rendered in Kokoro, the two renders are lined up, and the
moment the stamps name in the Kokoro render is carried over to the clone's
(:func:`carry`). :mod:`mouth.stress` then finds the onset in the clone's own audio, as
it does for a Kokoro line.

**Lining two renders up** (:class:`Fit`). Both become frames of cepstra (13 mel
cepstra and their slopes, every 10 ms, normalised over the render, so the two voices'
timbres mostly drop out), and a dynamic time warp pairs the frames. Two warps are run,
because each fails where the other holds:

- ``limited``: pauses are taken out of both renders first, and every step moves through
  BOTH (speech may stretch 2x locally, no more), so the path cannot stall in a run of
  like-sounding frames and slip a syllable. It fails when the two voices pace a phrase
  more than 2x apart.
- ``free``: the plain warp, any stretch, pauses left in. It follows any pacing, and
  can stall.

**Silence** is judged against the render's own floor (:func:`floor`): a clone carries
its sample's room tone (measured: 0.2 to 0.6 s of it at about -38 dB before the first
word), and a fixed -40 dB floor kept that as speech and pinned the first word to it.

**Several references, and the gate** (:func:`carry`, :func:`gate`). One reference voice
can be wrong by a syllable, so several are carried, each by both warps. But Kokoro's
voices share one timing model and can all be wrong together with no spread (measured: a
302 ms miss, 0 ms spread). What shows such a miss is the second, unlike method: the two
warps disagreeing. So a line flows only when the two warps land within
:data:`AGREE_S` of each other and the references within :data:`SPREAD_S`; a line only
one warp could line up does not flow.

**What it does not check: the words.** A warp follows the rhythm of loud and quiet, not
which sounds they are: lined up against the references of a DIFFERENT line, 46 of 140
clone renders passed the gate. Whether the clone said the line is the caller's check
(:mod:`mouth.flow` asks the speech-to-text engine).

numpy only.
"""

from __future__ import annotations

from typing import Optional, Sequence

import numpy as np

HOP_S, WIN_S = 0.010, 0.025
NMEL, NCEP, NFFT = 40, 13, 1024
SIL_DB = -40.0        # a frame this far under the render's loud frames is silence
NOISY_DB = -25.0
PAUSE_FRAMES = 12     # a silent run this long is a pause; shorter is a stop's closure
EDGE_FRAMES = 3       # of a pause, this much stays at each side
MIN_FRAMES = 8        # a render shorter than this cannot be lined up
LIMITED, FREE = "limited", "free"
AGREE_S = 0.040       # the gate: the two warps' answers at most this far apart
SPREAD_S = 0.030      # and the references at most this far from their median

_BANK: dict = {}


class Unfit(ValueError):
    """The renders cannot be lined up; the message says why."""


def _bank(sr: int) -> tuple[np.ndarray, np.ndarray]:
    if sr not in _BANK:
        hz = np.linspace(0, sr / 2, NFFT // 2 + 1)
        top = min(7600.0, sr / 2)
        mel = lambda f: 2595 * np.log10(1 + f / 700)   # noqa: E731
        edges = 700 * (10 ** (np.linspace(mel(60.0), mel(top), NMEL + 2) / 2595) - 1)
        fb = np.zeros((NMEL, len(hz)))
        for m in range(NMEL):
            lo, c, hi = edges[m:m + 3]
            fb[m] = np.clip(np.minimum((hz - lo) / (c - lo), (hi - hz) / (hi - c)), 0, None)
        k = np.arange(NMEL)
        dct = np.cos(np.pi * (k[None, :] + 0.5) * np.arange(1, NCEP)[:, None] / NMEL)
        _BANK[sr] = (fb, dct * np.sqrt(2.0 / NMEL))
    return _BANK[sr]


def frames(y: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray, float, float]:
    """``(cepstra [n, NCEP - 1], level dB [n], hop s, window s)`` of a render: frame
    ``i`` is centred on ``i * hop + window / 2``. The level is against the render's
    loud frames (its 95th percentile)."""
    y = np.asarray(y, dtype=np.float64).reshape(-1)
    hop, win = max(1, int(sr * HOP_S)), max(2, int(sr * WIN_S))
    if len(y) < win + hop * (MIN_FRAMES - 1):
        raise Unfit(f"a render of {len(y) / sr:.3f} s is too short to line up")
    n = 1 + (len(y) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    rms = np.sqrt(np.mean(y[idx] ** 2, axis=1) + 1e-12)
    loud = float(np.percentile(rms, 95))
    if loud < 1e-5:
        raise Unfit("a render is silent")
    db = 20 * np.log10(rms / loud)
    pre = np.append(y[0], y[1:] - 0.97 * y[:-1])
    fb, dct = _bank(sr)
    spec = np.abs(np.fft.rfft(pre[idx] * np.hanning(win), NFFT)) ** 2
    return np.log(spec @ fb.T + 1e-8) @ dct.T, db, hop / sr, win / sr


def floor(db):
    """The level under which a frame is silence: SIL_DB for a clean render; for one with
    room tone (a clone carries its sample's), 10 dB over the tone, at most NOISY_DB."""
    return max(SIL_DB, min(float(np.percentile(db, 10)) + 10.0, NOISY_DB))


def keep(db: np.ndarray) -> np.ndarray:
    """The frames that stay when pauses are taken out: all but the inside of each silent
    run of :data:`PAUSE_FRAMES` or more, and but the silence before the first sound and
    after the last."""
    sil = db < floor(db)
    n = len(db)
    out = np.ones(n, dtype=bool)
    i = 0
    while i < n:
        if not sil[i]:
            i += 1
            continue
        j = i
        while j < n and sil[j]:
            j += 1
        lead, trail = i == 0, j == n
        if (j - i) >= PAUSE_FRAMES or lead or trail:
            a = i if lead else i + EDGE_FRAMES
            b = j if trail else j - EDGE_FRAMES
            if b > a:
                out[a:b] = False
        i = j
    return np.nonzero(out)[0]


def _feats(c: np.ndarray) -> np.ndarray:
    c = (c - c.mean(0)) / (c.std(0) + 1e-8)
    return np.hstack([c, np.gradient(c, axis=0)])


def _cost(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    d = (a * a).sum(1)[:, None] + (b * b).sum(1)[None, :] - 2 * a @ b.T
    return np.sqrt(np.maximum(d, 0.0))


def _limited(c: np.ndarray) -> tuple[Optional[np.ndarray], float]:
    """Every step moves through both renders: (1,1), (1,2) or (2,1) frames. One numpy
    call a row. ``(None, inf)`` when no such path joins the two ends."""
    n, m = c.shape
    d = np.full((n, m), np.inf)
    s = np.zeros((n, m), dtype=np.int8)
    d[0, 0] = 2 * c[0, 0]
    for i in range(1, n):
        ci = c[i]
        st = np.full((3, m), np.inf)
        st[0, 1:] = d[i - 1, :-1] + 2 * ci[1:]
        if m > 2:
            st[1, 2:] = d[i - 1, :-2] + 2 * ci[1:-1] + ci[2:]
        if i >= 2:
            st[2, 1:] = d[i - 2, :-1] + 2 * c[i - 1, 1:] + ci[1:]
        s[i] = st.argmin(0)
        d[i] = st.min(0)
    if not np.isfinite(d[n - 1, m - 1]):
        return None, float("inf")
    i, j, path = n - 1, m - 1, []
    while i > 0 or j > 0:
        path.append((i, j))
        k = s[i, j]
        if k == 0:
            i, j = i - 1, j - 1
        elif k == 1:
            path.append((i, j - 1))
            i, j = i - 1, j - 2
        else:
            path.append((i - 1, j))
            i, j = i - 2, j - 1
    path.append((0, 0))
    return np.array(path[::-1]), float(d[n - 1, m - 1] / (n + m))


def _free(c: np.ndarray) -> tuple[np.ndarray, float]:
    """The plain warp: a step is one frame of either render, or of both. Swept by
    anti-diagonals, one numpy call each."""
    n, m = c.shape
    d = np.full((n + 1, m + 1), np.inf)
    d[0, 0] = 0.0
    for k in range(2, n + m + 1):
        i = np.arange(max(1, k - m), min(n, k - 1) + 1)
        j = k - i
        d[i, j] = c[i - 1, j - 1] + np.minimum(np.minimum(d[i - 1, j - 1], d[i - 1, j]), d[i, j - 1])
    i, j, path = n, m, []
    while i > 0 and j > 0:
        path.append((i - 1, j - 1))
        k = int(np.argmin((d[i - 1, j - 1], d[i - 1, j], d[i, j - 1])))
        if k == 0:
            i, j = i - 1, j - 1
        elif k == 1:
            i -= 1
        else:
            j -= 1
    return np.array(path[::-1]), float(d[n, m] / (n + m))


class Fit:
    """A reference render lined up with a target render, by one warp (``how``)."""

    def __init__(self, ref: tuple, tgt: tuple, how: str = LIMITED) -> None:
        """``ref`` and ``tgt`` are :func:`frames` results."""
        cr, dr, self.hop_r, self.win_r = ref
        ct, dt, self.hop_t, self.win_t = tgt
        if how == LIMITED:
            self.kr, self.kt = keep(dr), keep(dt)
        else:
            self.kr, self.kt = np.arange(len(dr)), np.arange(len(dt))
        if min(len(self.kr), len(self.kt)) < MIN_FRAMES:
            raise Unfit("a render has too little sound to line up")
        c = _cost(_feats(cr[self.kr]), _feats(ct[self.kt]))
        path, cost = _limited(c) if how == LIMITED else _free(c)
        if path is None:
            raise Unfit("the two renders pace the line more than 2x apart")
        self.how, self.cost = how, cost
        n = len(self.kr)
        tj, cnt = np.zeros(n), np.zeros(n)
        np.add.at(tj, path[:, 0], path[:, 1])
        np.add.at(cnt, path[:, 0], 1)
        self.tj = tj / np.maximum(cnt, 1)

    def at(self, t_ref: float) -> float:
        """The target's time (s) for the reference's time ``t_ref``."""
        f = (t_ref - self.win_r / 2) / self.hop_r
        g = np.interp(f, self.kr, np.arange(len(self.kr)))
        h = np.interp(g, np.arange(len(self.tj)), self.tj)
        return float(np.interp(h, np.arange(len(self.kt)), self.kt) * self.hop_t + self.win_t / 2)


def carry(refs: Sequence[tuple], tgt: np.ndarray, tgt_sr: int) -> dict:
    """Carry a moment from each reference render into ``tgt``, by both warps.

    ``refs``: ``(render, sample rate, the moment in it, s)`` each. Returns

    - ``estimate_s``: where the moment falls in ``tgt``: the median over the references,
      by the warp that lined up more of them, and of two that lined up as many, the one
      whose references agree best (``how``);
    - ``spread_s``: those references' median distance from it;
    - ``gap_s``: how far apart the two warps' medians are, or None when only one warp
      lined anything up. The references share one voice model and can all be wrong
      together, with no spread; the two warps disagreeing is what shows it;
    - ``refs``: how many references that warp lined up; ``limited_s`` and ``free_s``:
      each warp's median (None for a warp that lined none up);
    - ``cost``: the free warp's mean frame distance, the median over the references
      (None if it lined none up): how unlike the renders are once lined up. Renders of
      different words score high.

    :func:`gate` says whether it is good enough to put on a beat. :class:`Unfit` when
    ``tgt``, or every reference, cannot be lined up."""
    ft = frames(tgt, tgt_sr)
    got: dict = {LIMITED: [], FREE: []}
    cost: dict = {LIMITED: [], FREE: []}
    for y, sr, t in refs:
        try:
            fr = frames(y, sr)
        except Unfit:
            continue
        for how in (LIMITED, FREE):
            try:
                fit = Fit(fr, ft, how)
                got[how].append(fit.at(float(t)))
                cost[how].append(fit.cost)
            except Unfit:
                pass
    med: dict = {}
    best = None
    for how in (LIMITED, FREE):
        v = np.array(got[how], dtype=np.float64)
        if not len(v):
            med[how] = None
            continue
        m = float(np.median(v))
        med[how] = m
        spread = float(np.median(np.abs(v - m)))
        if best is None or (len(v), -spread) > (best["refs"], -best["spread_s"]):
            best = {"estimate_s": m, "spread_s": spread, "how": how, "refs": int(len(v))}
    if best is None:
        raise Unfit("no reference could be lined up with the render")
    both = med[LIMITED] is not None and med[FREE] is not None
    return {**best, "gap_s": abs(med[LIMITED] - med[FREE]) if both else None,
            "limited_s": med[LIMITED], "free_s": med[FREE],
            "cost": float(np.median(cost[FREE])) if cost[FREE] else None}


def gate(c: dict, agree_s: float = AGREE_S, spread_s: float = SPREAD_S) -> Optional[str]:
    """Why a :func:`carry` result may not go on a beat, or None when it may: the two
    warps must both line the render up and land within ``agree_s`` of each other, and
    the references within ``spread_s`` of their median. A limit is met to the
    microsecond (the medians are sums of 10 ms frames: 40 ms comes out as 0.04000000000000001)."""
    if c.get("gap_s") is None:
        held = c.get("how") or "one"
        return f"only the {held} line-up held: no second method to check it"
    if c["gap_s"] > agree_s + 1e-6:
        return (f"the two line-ups disagree by {c['gap_s'] * 1000:.0f} ms "
                f"(at most {agree_s * 1000:.0f})")
    if c["spread_s"] > spread_s + 1e-6:
        return (f"the references disagree by {c['spread_s'] * 1000:.0f} ms "
                f"(at most {spread_s * 1000:.0f})")
    return None
