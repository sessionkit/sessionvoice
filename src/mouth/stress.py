"""stress - where a rendered line's stressed syllable falls, so it can land on a beat.

A line spoken in flow (the mouth speaking on the beat of the music it plays) lines up
one moment of the line with a downbeat: the stressed vowel of the word that carries the
beat. This module finds that moment in a render, in two steps.

**1. The estimate, from the voice's own stamps.** A Kokoro render knows what it said:
its phonemes, with a primary stress mark (``ˈ``) on each content word, and how many
frames it held each phoneme symbol (``pred_dur``: one per symbol, with the start and end
tokens around them; :data:`FRAME_S` each). The word is the one the writer cued, else the
first word with a primary stress. Its mark's symbol starts at the sum of the durations
before it; less :data:`LEAD_S`, the start the render trims, that is the estimate.

**2. The onset, from the audio.** From :data:`BEFORE_S` before the estimate to
:data:`WINDOW_S` after it, the steepest rise of the 300-3000 Hz envelope (where vowels
are loud and nasals and fricatives are not), counted only if it is at least
:data:`FLOOR` of the steepest rise near the window. The window is short before the
estimate because the estimate is the voice's own start of the vowel, good to a frame:
a rise well before it is the syllable before (the "ba" of "banana").
A close vowel sits mostly below 300 Hz, so with no rise there the 80-3000 Hz band is
tried. With no rise at all the estimate stands, and says so.

**The cue.** The writer may mark the word that takes the beat with stars, ``And the
*Love* Boat``. The stars hug the word, as markdown emphasis does: ``2 * 3 * 4``,
``2*3*4``, ``**bold**`` and ``rm *.pyc and *.log`` are no cue and keep their stars.
:func:`parse_cue` strips a cue's stars (every line is rendered without them, music or
none, so a cued line and an uncued one render alike) and names the word by its place
among the line's words.

**Never guessed past a mismatch.** Stamps whose words do not match the line, or whose
durations miss the render's length by more than one frame, are :class:`Mismatch`: the
stamps are not this render's. One frame is let through: the stamps come from the mouth's
own Kokoro and the audio from the speech server, and one duration can round the other way
there (27 Nov, "That's what I'm getting.": 2.000 s against 1.975 s). The estimate is then
up to a frame off, which step 2 finds again in the audio (it looks from :data:`BEFORE_S`
before); ``stamps_off_ms`` says by how much.

numpy only. Where the stamps come from is the caller's: this module reads them.
"""

from __future__ import annotations

import re
from typing import Optional

import numpy as np

from .beats import _band_gain, _low_gain, _peaks, _zero_phase

# a cue hugs its words, as markdown emphasis does: ``*Love*``, never ``2 * 3 * 4``,
# ``2*3*4``, ``**bold**`` or ``rm *.pyc and *.log``
CUE = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![\w*])")
WORD = re.compile(r"[A-Za-z0-9'’]+")
PRIMARY, SECONDARY = "ˈ", "ˌ"

FRAME_S = 0.025          # one Kokoro duration frame
LEAD_S = 0.075           # the render trims 3 frames off the start token's duration
TOTAL_TOL_S = FRAME_S + 0.0005   # the durations must total the render's length to a frame
BEFORE_S = 0.03          # the onset is looked for from this far before the estimate
#                          (keep it above TOTAL_TOL_S: a let-through frame can make the
#                          estimate that late; test_mouth_stress pins the pair)
WINDOW_S = 0.10          # to this far after it
NEAR_S = 0.4             # and judged against the rises this far round the window
FLOOR = 0.15             # a rise counts at this share of the steepest near it
BANDS = (((300.0, 3000.0), "rise 300-3000 Hz"), ((80.0, 3000.0), "rise 80-3000 Hz (fallback)"))
ENV_HZ = 30.0
RISE_REL = 0.02          # the rises considered: at least this share of the file's steepest
RISE_GAP_S = 0.05


class Mismatch(ValueError):
    """The stamps are not this render's: their words or their total length differ."""


def _norm(w: str) -> str:
    return re.sub(r"[^a-z0-9']", "", w.lower().replace("’", "'")).strip("'")


def words(text: str) -> list[str]:
    return [t for t in (_norm(w) for w in WORD.findall(text)) if t]


def _letters(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", w.lower())


def align(toks: list[str], ws: list[dict]) -> list[int]:
    """For each of the line's words TOKS (:func:`words`), the index of the stamps' word
    WS it falls in. The two count words differently: Kokoro's G2P keeps "ninety-eight",
    "3.5", "9:30", "AC/DC" and "U.S." whole, where :func:`words` splits them at the
    punctuation. So they are lined up by their letters and digits alone, which must be
    the same: else the stamps are another line's (:class:`Mismatch`)."""
    a = [_letters(t) for t in toks]
    b = [_letters(w["text"]) for w in ws]
    if "".join(a) != "".join(b):
        raise Mismatch(f"the stamps have {len(ws)} words, the line {len(toks)}, and their "
                       "letters differ")
    if not a:
        return []
    ends = np.cumsum([len(x) for x in b])
    starts = np.cumsum([0] + [len(x) for x in a[:-1]])
    return [int(np.searchsorted(ends, s, side="right")) for s in starts]


def parse_cue(text: str) -> tuple[str, Optional[int]]:
    """``'And the *Love* Boat'`` -> ``('And the Love Boat', 2)``: the text the voice is
    given, and the cued word's place among the line's words (None: no cue). Only the
    first cue counts; every cue's stars are stripped, and stars that are no cue stay."""
    m = CUE.search(text)
    if not m:
        return text, None
    return CUE.sub(r"\1", text), len(words(text[:m.start()]))


def estimate(stamps: dict, text: str, cue: Optional[int] = None) -> dict:
    """Step 1: the stressed syllable's time from the stamps alone. ``text`` is the line
    as rendered (no stars)."""
    toks = words(text)
    ws = [t for t in stamps["tokens"] if any(c.isalnum() for c in t["text"])]
    at = align(toks, ws)
    notes = []
    if cue is not None:
        if not 0 <= cue < len(toks):
            raise ValueError(f"the cue names word {cue + 1} of {len(toks)}")
        j = at[cue]
        notes.append("the word was named by the cue")
    else:
        j = next((i for i, w in enumerate(ws) if PRIMARY in w["phonemes"]), 0)
    ph = ws[j]["phonemes"]
    k = ph.find(PRIMARY)
    if k < 0:
        k = ph.find(SECONDARY)
        notes.append("no primary stress in that word: took its secondary" if k >= 0
                     else "no stress mark in that word: took its start")
        k = max(k, 0)
    frame = float(stamps.get("frame_s", FRAME_S))
    starts = np.cumsum(np.asarray(stamps["pred_dur"], dtype=np.float64)) * frame
    est = float(starts[ws[j]["ps_index"] + k]) - LEAD_S
    # the line's index of the word: the first line word in it, so it gives j back as a cue
    # (kokoro_stamps._carry hands it to each reference after the first); None for a word with
    # no letters to line up, which no line word falls in
    line_index = at.index(j) if j in at else None
    return {"word": ws[j]["text"].lower().replace("’", "'"), "word_index": j,
            "line_index": line_index, "phonemes": ph, "estimate_s": round(est, 4),
            "notes": notes}


def rises(y: np.ndarray, sr: int, band: tuple[float, float]) -> tuple[np.ndarray, np.ndarray]:
    """Where the band's envelope rises fastest (s), and each rise's slope (1.0: the
    file's steepest)."""
    y = np.asarray(y, dtype=np.float64)
    env = np.abs(_zero_phase(y, sr, _band_gain(band[0], band[1], 4)))
    env = np.maximum(_zero_phase(env, sr, _low_gain(ENV_HZ, 2)), 0.0)
    hop = max(1, int(round(sr * 0.001)))
    d = np.gradient(env[::hop])
    if not np.any(d > 0):
        return np.zeros(0), np.zeros(0)
    pk = _peaks(d, float(d.max()) * RISE_REL, max(1, int(round(RISE_GAP_S * sr / hop))))
    return pk * hop / sr, d[pk] / d.max()


def refine(y: np.ndarray, sr: int, est: float) -> tuple[Optional[float], Optional[str]]:
    """Step 2: the steepest qualifying rise from :data:`BEFORE_S` before ``est`` to
    :data:`WINDOW_S` after it."""
    lo, hi = est - BEFORE_S, est + WINDOW_S
    for band, name in BANDS:
        t = _pick_rise(*rises(y, sr, band), lo, hi)
        if t is not None:
            return t, name
    return None, None


def _pick_rise(t: np.ndarray, s: np.ndarray, lo: float, hi: float) -> Optional[float]:
    """refine's rule: the steepest rise from ``lo`` to ``hi`` that is at least
    :data:`FLOOR` of the steepest within :data:`NEAR_S` round that window, or None."""
    near = s[(t >= lo - NEAR_S) & (t <= hi + NEAR_S)]
    if not len(near):
        return None
    ok = (t >= lo) & (t <= hi) & (s >= FLOOR * near.max())
    if not ok.any():
        return None
    return float(t[np.nonzero(ok)[0][np.argmax(s[ok])]])


def refine_between(y: np.ndarray, sr: int, lo: float, hi: float) -> tuple[Optional[float], Optional[str]]:
    """refine's selection rule between ``lo`` and ``hi`` (s), in the 300-3000 Hz band only:
    ``(onset, onset_from)``, or ``(None, None)``."""
    band, name = BANDS[0]
    t = _pick_rise(*rises(y, sr, band), lo, hi)
    return (t, name) if t is not None else (None, None)


def stress_first(word: str) -> bool:
    """Is ``word`` in misaki's lexicons with no vowel before its stress (the primary mark,
    else the secondary, else the word's start)? Then its stressed vowel is its first."""
    ph = _phonemes(word)
    if not ph:
        return False
    k = ph.find(PRIMARY)
    if k < 0:
        k = ph.find(SECONDARY)
    k = max(k, 0)
    return not any(c in _VOWELS for c in ph[:k])


# -- a clone line's stress guessed from its words and its first sound --------------------

#: The render's first sound: frames of FIRST_WIN_S (Hann) every FIRST_HOP_S, energy in
#: 300-3000 Hz, and the first frame within FIRST_DB of the line's 95th-percentile frame.
FIRST_WIN_S, FIRST_HOP_S, FIRST_DB = 0.02, 0.005, 30.0
#: The vowel symbols of misaki's US phonemes (its diphthongs are single letters: A I O W Y).
_VOWELS = frozenset("AIOWYaeiouæɑɒɔəɛɜɪʊʌᵊᵻɐ")
_LEXICON: Optional[list] = None


def first_sound(y: np.ndarray, sr: int) -> Optional[float]:
    """When the render first makes a sound worth the name, in seconds, or None (too short,
    or silent): the first frame whose 300-3000 Hz energy is within :data:`FIRST_DB` of
    the line's 95th-percentile frame."""
    x = np.asarray(y, dtype=np.float64).reshape(-1)
    hop, win = int(sr * FIRST_HOP_S), int(sr * FIRST_WIN_S)
    if win < 2 or len(x) < win * 2:
        return None
    frames = np.lib.stride_tricks.sliding_window_view(x, win)[::hop] * np.hanning(win)
    spec = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    f = np.fft.rfftfreq(win, 1 / sr)
    band = spec[:, (f >= 300) & (f <= 3000)].sum(1)
    if not np.any(band > 0):
        return None
    db = 10 * np.log10(band + 1e-12)
    idx = np.nonzero(db > np.percentile(db, 95) - FIRST_DB)[0]
    return None if len(idx) == 0 else float(idx[0] * hop / sr)


def _lexicons() -> list:
    """misaki's US lexicons, gold then silver, read as data: misaki itself is never imported
    here (its English module brings in spaCy). [] when misaki is not installed."""
    global _LEXICON
    if _LEXICON is None:
        import importlib.util
        import json
        import os
        out = []
        try:
            spec = importlib.util.find_spec("misaki")   # finds it; runs none of it
            base = os.path.join(list(spec.submodule_search_locations)[0], "data") if spec else None
            for name in ("us_gold.json", "us_silver.json"):
                if base and os.path.exists(os.path.join(base, name)):
                    with open(os.path.join(base, name), encoding="utf-8") as fh:
                        out.append(json.load(fh))
        except Exception:  # noqa: BLE001 - no lexicon: every word falls back to vowel groups
            out = []
        _LEXICON = out
    return _LEXICON


def _vowel_groups(w: str) -> int:
    w = w.lower()
    n = len(re.findall(r"[aeiouy]+", w))
    if w.endswith("e") and n > 1 and not w.endswith(("le", "ee", "ye")):
        n -= 1
    return max(n, 1)


def _phonemes(word: str) -> Optional[str]:
    """The word's phonemes from misaki's lexicons (gold, then silver), or None."""
    w = _letters(word) if word else ""
    if not w:
        return None
    for lex in _lexicons():
        for key in (word, w, w.lower(), w.capitalize()):
            ph = lex.get(key)
            if isinstance(ph, dict):   # by part of speech: any reading
                ph = next((v for v in ph.values() if isinstance(v, str) and v), None)
            if isinstance(ph, str) and ph:
                return ph
    return None


def syllables(word: str) -> int:
    """Syllables in one word: the vowel symbols of its phonemes in misaki's lexicons (gold,
    then silver; the word as written, then lower case, then capitalised), else its vowel
    letter groups. Measured: with lexicon counts the words guess put 51% inside 30 ms
    before refine, with vowel groups alone 38%."""
    w = _letters(word) if word else ""
    if not w:
        return 0
    ph = _phonemes(word)
    n = sum(1 for c in ph if c in _VOWELS) if ph else 0
    if n:
        return n
    return sum(_vowel_groups(x) for x in re.split(r"['’]", w) if x) or 1


def pick(stamps: dict, text: str, y: np.ndarray, sr: int, cue: Optional[int] = None) -> dict:
    """Both steps, for a render ``y`` at ``sr`` of ``text`` (no stars) with its stamps.
    Adds ``onset_s`` (the moment to put on the beat), ``onset_from``, ``refined`` and
    ``stamps_off_ms``: the stamps' total less the render's length, in ms and signed (+ when
    the stamps run longer). It can be anything within :data:`TOTAL_TOL_S` either way, not
    just 0 or a frame: a render need not be a whole number of frames long."""
    total = float(np.sum(stamps["pred_dur"])) * float(stamps.get("frame_s", FRAME_S))
    off = total - len(y) / sr
    if abs(off) > TOTAL_TOL_S:
        raise Mismatch(f"the stamps' durations total {total:.4f} s, the render is "
                       f"{len(y) / sr:.4f} s")
    r = estimate(stamps, text, cue)
    onset, how = refine(y, sr, r["estimate_s"])
    if onset is None:
        r["notes"].append("no energy rise near the estimate: kept the estimate")
        onset, how = r["estimate_s"], "estimate"
    return {**r, "onset_s": round(onset, 3), "onset_from": how, "refined": how != "estimate",
            "stamps_off_ms": round(off * 1000)}
