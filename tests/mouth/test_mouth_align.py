"""align: a moment of one render carried into another render of the same words.

The renders here are synthetic speech, made below: vowels (a harmonic complex shaped by
two formants), hisses (band-passed noise) and pauses, in one order. A reference speaks
the line at one pitch and pace; the target at another pitch, each unit stretched by its
own factor, so where every unit starts in the target is known. The moment carried is a
unit's start. No model, no files.
"""

from __future__ import annotations

import numpy as np
import pytest

from mouth import align

SR = 24000
VOWELS = [(700, 1200), (300, 2300), (500, 900), (400, 2000), (600, 1700), (350, 800), (650, 2600)]
LINE = [("v", 0, .14), ("f", None, .07), ("v", 1, .18), ("p", None, .05), ("v", 2, .12),
        ("v", 3, .2), ("p", None, .25), ("f", None, .09), ("v", 4, .16), ("v", 5, .14),
        ("p", None, .06), ("v", 6, .22), ("v", 0, .15)]


def _vowel(f1, f2, dur, f0, rng):
    t = np.arange(int(dur * SR)) / SR
    y = np.zeros_like(t)
    for h in range(1, int(4000 / f0)):
        f = h * f0
        a = np.exp(-((f - f1) / 160) ** 2) + 0.7 * np.exp(-((f - f2) / 220) ** 2) + 0.03
        y += a * np.sin(2 * np.pi * f * t + rng.uniform(0, 6.3))
    return y


def _hiss(dur, rng):
    n = int(dur * SR)
    s = np.fft.rfft(rng.normal(size=n))
    f = np.fft.rfftfreq(n, 1 / SR)
    s[(f < 3000) | (f > 6000)] = 0
    return np.fft.irfft(s, n)


def _ramp(y):
    n, e = len(y), np.ones(len(y))
    a, r = min(n // 2, int(0.012 * SR)), min(n // 2, int(0.025 * SR))
    e[:a], e[n - r:] = np.linspace(0, 1, a), np.linspace(1, 0, r)
    return y * e


def render(f0, scale, rng, lead=0.0, tone_db=None):
    """``(samples, where each unit starts, s)``: LINE at pitch ``f0``, unit ``i`` lasting
    ``scale[i]`` times its length, after ``lead`` s; with room tone ``tone_db`` under the
    speech's level throughout, if given."""
    parts, starts, t = [np.zeros(int(lead * SR))], [], lead
    for (kind, i, d), s in zip(LINE, scale):
        d *= s
        starts.append(t)
        if kind == "p":
            y = np.zeros(int(d * SR))
        else:
            y = _ramp(_vowel(*VOWELS[i], d, f0, rng) if kind == "v" else _hiss(d, rng))
            y = y / np.abs(y).max() * 0.5
        parts.append(y)
        t += len(y) / SR
    y = np.concatenate(parts + [np.zeros(int(0.1 * SR))])
    if tone_db is not None:
        y = y + rng.normal(size=len(y)) * np.sqrt(np.mean(y[y != 0] ** 2)) * 10 ** (tone_db / 20)
    return y.astype(np.float32), starts


@pytest.fixture
def refs():
    """Three references: one pace, three pitches (as Kokoro's voices share one timing)."""
    rng = np.random.default_rng(3)
    return [render(f0, [1.0] * len(LINE), rng) for f0 in (210, 180, 150)]


def carried(refs, tgt, k):
    return align.carry([(y, SR, st[k]) for y, st in refs], tgt, SR)


def test_a_moment_is_carried_into_a_voice_with_its_own_pitch_and_pace(refs):
    rng = np.random.default_rng(5)
    for _ in range(3):
        tgt, at = render(115, rng.uniform(0.75, 1.35, len(LINE)), rng)
        for k in (2, 5, 8, 11):
            c = carried(refs, tgt, k)
            assert abs(c["estimate_s"] - at[k]) < 0.015, (k, c, at[k])
            assert align.gate(c) is None and c["refs"] == 3


def test_room_tone_before_the_first_word_is_silence_not_the_first_word(refs, monkeypatch):
    """A clone opens with its sample's room tone, about -38 dB. Judged against a fixed
    -40 dB floor it is speech, and the first word is pinned to it."""
    rng = np.random.default_rng(3)
    cases = [render(115, rng.uniform(0.75, 1.35, len(LINE)), rng, lead=0.4, tone_db=-38)
             for _ in range(6)]
    db = align.frames(cases[0][0], SR)[1]
    assert align.floor(db) > align.SIL_DB
    assert align.keep(db)[0] * align.HOP_S >= 0.35          # the tone before the word is gone
    errs = [carried(refs, tgt, 2)["estimate_s"] - at[2] for tgt, at in cases]
    assert max(abs(e) for e in errs) < 0.015, errs
    # the planted fault: the fixed floor keeps the tone, and the word moves into it
    monkeypatch.setattr(align, "floor", lambda db: align.SIL_DB)
    errs = [carried(refs, tgt, 2)["estimate_s"] - at[2] for tgt, at in cases]
    assert max(abs(e) for e in errs) > 0.1, errs


def test_a_render_paced_over_2x_slower_falls_to_the_free_warp_and_does_not_flow(refs):
    rng = np.random.default_rng(7)
    tgt, at = render(115, [1.9] * len(LINE), rng)
    c = carried(refs, tgt, 8)
    assert c["limited_s"] is not None and align.gate(c) is None    # 1.9x: both warps hold
    tgt, at = render(115, [2.5] * len(LINE), rng)
    c = carried(refs, tgt, 8)
    assert c["limited_s"] is None and c["how"] == "free" and c["gap_s"] is None
    assert abs(c["estimate_s"] - at[8]) < 0.015
    assert align.gate(c) == "only the free line-up held: no second method to check it"


def test_the_gate_wants_both_warps_close_and_the_references_close():
    ok = {"gap_s": 0.040, "spread_s": 0.030, "how": "limited"}
    assert align.gate(ok) is None
    assert align.gate({**ok, "gap_s": 0.04000000000000001, "spread_s": 0.030000000000000002}) is None
    assert align.gate({**ok, "gap_s": 0.0425}) == "the two line-ups disagree by 42 ms (at most 40)"
    assert align.gate({**ok, "gap_s": 0.3375}) == "the two line-ups disagree by 338 ms (at most 40)"
    assert align.gate({**ok, "spread_s": 0.045}) == "the references disagree by 45 ms (at most 30)"
    assert align.gate({**ok, "gap_s": None, "how": "free"}).startswith("only the free line-up held")


def test_a_render_too_short_or_silent_cannot_be_lined_up(refs):
    with pytest.raises(align.Unfit, match="too short"):
        align.frames(np.zeros(500, dtype=np.float32), SR)
    with pytest.raises(align.Unfit, match="silent"):
        align.frames(np.zeros(SR, dtype=np.float32), SR)
    with pytest.raises(align.Unfit, match="no reference"):
        align.carry([(np.zeros(SR, dtype=np.float32), SR, 0.5)], refs[0][0], SR)
