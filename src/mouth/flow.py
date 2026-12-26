"""flow - a line spoken on the beat of the music its device plays.

When a song plays on a line's device (a bed: :mod:`mouth.bed`) and the song has a beat
map (:mod:`mouth.beats`), a line with no timing of its own is spoken in FLOW: its
stressed syllable lands on the next downbeat it can make. Nobody says when: the player
decides, at the moment the line's turn comes.

**The decision** (:func:`slot`). The whole render first, because the moment that goes on
the beat comes from the audio: Kokoro's stamps for the line (:mod:`mouth.kokoro_stamps`,
a helper process) and the onset picker (:func:`mouth.stress.pick`) give the stressed
vowel's offset in the render, ``onset``. The first downbeat ``T`` with
``frame(T) - onset >= earliest`` is the slot, where ``earliest`` is the mixer's first
open frame (:meth:`mouth.output.Mixer.head`) plus :data:`MARGIN_S`, room to queue the
line's first blocks before the music reaches its frame. The line is held for
``frame(T) - onset`` (:meth:`mouth.output.Mixer.speech_lane`'s ``start_frame``), so its
stressed vowel is on ``T`` to the sample.

**Bed frame to song time.** A bed's frame ``f`` is song time ``start + f / rate``, with
``start`` the bed's ``--start`` as ffmpeg is given it (to the millisecond) and ``rate``
the mouth's (24 kHz). Measured on an mp3 and a FLAC, seeked to five starts: the seeked
decode is the whole decode's samples from ``round(start * rate)`` on, 0 samples off
(an mp3's first 25 ms after a seek differ in level, not in place). A split's stems, and
so the beat map fitted from its drums, share the mp3's time base: 0 samples off. A bed
playing a stem or the instrumental names the song in ``source_file``; its map is the
song's.

**Never late on the beat.** A frame the mixer has passed is refused
(:class:`mouth.output.LateStart`), and the line takes the next downbeat; the record
says so (``moved``). After :data:`TRIES` refusals, or when the music ends under a held
line, it is spoken at once and the record says why.

**A clone voice** has no stamps (:func:`locate`, ``backend="clone"``). The stamps
helper renders the line in three Kokoro voices and lines each up with the clone's
render, by two unlike warps (:mod:`mouth.align`); the moment their stamps name is carried
across. While it does, the speech-to-text engine the ears use (:func:`heard`: Parakeet
on the speech server, unless ears.json names another) transcribes the clone's render.
The line flows only when the warps agree (:func:`mouth.align.gate`) AND the words heard
are the line's (:func:`words_match` at least :data:`WORDS_MIN`): the warps follow the
rhythm, not the sounds, so a garbled or wrong render can pass them. Then the onset
picker finds the vowel in the clone's own audio, as for a Kokoro line. Measured on 140
real clone renders (four voices, 35 lines): 115 flow, and for 109 of them the line-up
lands within 50 ms of a forced aligner's answer (114 within 80). The words check passes
139 renders' own words and none of 140 paired with another line's.

**When a line is spoken at once, as today**, with a ``flow`` record saying why: it asks
``--hold none`` or ``--now``; the song has no beat map; the device is a call; the voice
is neither Kokoro's nor a clone; flow's parts are not installed, or the stamps helper is
still loading (it is started when a song with a map begins, so the first line rarely
waits on it); the stamps do not fit the render; or, for a clone, the line-ups fail the
gate or the words heard are not the line's (the record's ``clone`` says what was
measured). What is known before the render (:func:`can_flow`: flow's parts and the
helper) is asked there, so such a line streams as it always did; only a line that can
flow waits for its whole render. A line to a device with no music carries no ``flow``
record at all.
"""

from __future__ import annotations

import difflib
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from . import align as _align
from . import beats as _beats
from . import kokoro_stamps as _stamps
from . import output as _output
from . import stress as _stress

MARGIN_S = 2 * _output.MIX_BLOCK_S   # room to queue a line's first blocks before its frame
TRIES = 4                            # LateStart refusals before a line is spoken at once
HOLD = "bar"                         # the flow record's hold: the next downbeat
WORDS_MIN = 0.6         # a clone's words heard must match the line's this well (difflib's ratio)
WORDS_TIMEOUT_S = 5.0   # the words check's answer, after the line-up has answered
CARRY_TIMEOUT_S = 10.0  # the line-up of a clone's render (three Kokoro renders and six warps)


class Skip(Exception):
    """This line is not spoken in flow; the message says why, for its record, and
    ``rec`` holds what was measured on the way (a clone's line-up and words).
    ``not_ready``: the stamps helper was not running or still loading, so the Skip
    says nothing about the render (the player does not keep it as a render's answer)."""

    def __init__(self, why: str, rec: Optional[dict] = None, not_ready: bool = False) -> None:
        super().__init__(why)
        self.rec = rec or {}
        self.not_ready = not_ready


@dataclass
class Music:
    """The music a line would land in: its device's mixer and bed, and the song's map."""

    mix: "_output.Mixer"
    lane: "_output.MixLane"     # the bed's lane: held frames count its samples
    song: str                   # the song the map belongs to (the file asked for)
    grid: dict                  # :func:`mouth.beats.read`'s record
    t0: float                   # song seconds at bed frame 0
    rate: int

    def frame(self, t: float) -> int:
        """The bed frame song time ``t`` falls on."""
        return int(round((t - self.t0) * self.rate))

    def song_s(self, frame: int) -> float:
        return self.t0 + frame / self.rate

    def bar(self, t: float) -> int:
        """The bar number of the downbeat at song time ``t`` (bar 1 starts at ``bar1_s``):
        on a line map or a beat list alike (:class:`mouth.beats.Grid`)."""
        return _beats.Grid(self.grid).bar_at(t)


def _is_call(device: Optional[str]) -> bool:
    return bool(device) and (device == "call" or str(device).startswith("call:"))


def music_for(item: dict, beds, d: Optional[Path] = None,
              unheld: bool = False) -> Optional[Music]:
    """The music a spoken line would land in, or None when none plays on its device
    (no ``flow`` record then). :class:`Skip` when music plays but the line is spoken at
    once. ``unheld``: its sender asked for no hold (``--hold none``, the box's
    ``_unheld``)."""
    from . import bed as _bed

    if beds is None:
        return None
    bed = beds.on(item)
    if bed is None:
        return None
    mix = _bed.mixer_for(item.get("device"))
    lane = mix.bed if mix is not None else None
    if lane is None:
        return None
    if unheld or str(item.get("priority") or "").lower() == "now":
        raise Skip("asked to speak at once (--hold none or --now)")
    if _is_call(item.get("device")) or _is_call(mix.device):
        raise Skip("a call: a held line is not supported there yet")
    song = bed.item.get("source_file") or bed.item.get("file")
    if not isinstance(song, str) or not song:
        raise Skip("the music names no file")
    grid = _beats.read(song, d)
    if grid is None:
        raise Skip("no beat map for this music (mouth beats FILE)")
    # flow only when it can run: a flow line waits for its whole render, so a line that
    # could never get its stamps would wait for nothing. Without them it streams as today.
    why = can_flow()
    if why is not None:
        raise Skip(why)
    t0 = round(float(bed.item.get("start") or 0.0), 3)   # as FileSound hands it to ffmpeg
    return Music(mix, lane, song, grid, t0, mix.rate)


def can_flow() -> Optional[str]:
    """Why no line can flow now, or None when one can: flow's parts are installed (or a
    helper is named in ``$MOUTH_STAMPS``) and the stamps helper is up and ready. Asked
    before a line waits for its whole render, so a line that cannot flow never waits."""
    if os.environ.get(_stamps.ENV) is None:
        miss = _stamps.missing()
        if miss:
            return f"no stamps: {_stamps.how_to_install(miss)}"
    return stamps().not_ready()


def would_flow(item: dict, beds, d: Optional[Path] = None, unheld: bool = False) -> bool:
    """Would a line spoken now land in mapped music: :func:`music_for`'s checks (a bed
    on its device, not asked to speak at once, not a call, a beat map for the song),
    but not its mixer, which takes no second line while one is on it, nor :func:`can_flow`
    (the helper's state: the locate thread asks ``Stamps.ready`` itself). The player asks
    it to find a render's stress ahead, while the line before still plays (its locate
    takes no music); at the turn :func:`music_for` still decides. It never looks at a
    mixer (``bed.mixer_for`` refuses while a line is on one, and waits seconds on one
    that is closing), so a call is judged by the line's own device. A wrong yes costs
    one locate whose answer is never used; it never places a line."""
    if beds is None:
        return False
    bed = beds.on(item)
    if bed is None:
        return False
    if unheld or str(item.get("priority") or "").lower() == "now":
        return False
    if _is_call(item.get("device")):
        return False
    song = bed.item.get("source_file") or bed.item.get("file")
    return isinstance(song, str) and bool(song) and _beats.read(song, d) is not None


def slot(music: Music, earliest: int, onset: int) -> tuple[int, int, float]:
    """The first downbeat whose stress a line can make: ``(start_frame, bar, downbeat_s)``,
    with ``start_frame = frame(downbeat) - onset >= earliest``."""
    g = _beats.Grid(music.grid)       # a line, or a song's own beats when its tempo moves
    k = g.first_at(music.song_s(earliest + onset))
    while True:
        t = g.downbeat(k)
        f = music.frame(t) - onset
        if f >= earliest:
            return f, k + 1, t
        k += 1


class Missed(Exception):
    """A line asked for a spot (``mouth say --at``) whose frame has passed: it is not
    spoken, and its said row says ``missed_at``."""


def parse_at(at) -> Optional[tuple[int, int]]:
    """A line's ``at`` (``"BAR"`` or ``"BAR.BEAT"``, as :func:`mouth.songmap.resolve_spot`
    stores it) as ``(bar, beat)``, or None when it has none or it is not one."""
    if at is None or at == "":
        return None
    try:
        bar, _, beat = str(at).partition(".")
        b, n = int(bar), int(beat or 1)
    except ValueError:
        return None
    return (b, n) if b >= 1 and n >= 1 else None


def spot_s(grid: dict, bar: int, beat: int = 1) -> float:
    """Song seconds of beat ``beat`` of bar ``bar`` (bar 1 starts at ``bar1_s``): the
    bar's downbeat plus ``beat - 1`` of its beats (a beat list: its bar's length over the
    beats in a bar)."""
    g = _beats.Grid(grid)
    t = g.downbeat(bar - 1)
    if beat <= 1:
        return t
    step = g.beat_s if g.kind != "beats" else (g.downbeat(bar) - t) / g.per
    return t + (beat - 1) * step


def slot_at(music: Music, earliest: int, onset: int, bar: int,
            beat: int = 1) -> tuple[int, int, float]:
    """The slot a line asked for (``mouth say --at BAR.BEAT``): ``(start_frame, bar,
    beat_s)`` as :func:`slot` returns, its stress on beat ``beat`` of bar ``bar``.
    :class:`Missed` when ``start_frame`` would be before ``earliest``: never a later bar."""
    t = spot_s(music.grid, bar, beat)
    f = music.frame(t) - onset
    if f < earliest:
        raise Missed(f"bar {bar}.{beat} has passed (its frame {f}, the first open {earliest})")
    return f, bar, t


# -- the stamps: one helper per player, warmed when a mapped song starts -------------------

class Stamps:
    """The one :class:`mouth.kokoro_stamps.Helper`, started on a thread of its own so no
    line waits on the model's first load: until it is ready a line is spoken at once."""

    def __init__(self) -> None:
        self.helper = _stamps.Helper()
        self._lock = threading.Lock()
        self._warming: Optional[threading.Thread] = None
        self.error: Optional[str] = None

    def _warm(self) -> None:
        try:
            self.helper.start()
            self.error = None
        except Exception as e:  # noqa: BLE001 - said on the next line's record
            self.error = f"{type(e).__name__}: {e}"[:300]

    def warm(self) -> None:
        """Start the helper in the background, unless it is running or starting."""
        with self._lock:
            if self._warming is not None and self._warming.is_alive():
                return
            if self.helper.running:
                return
            self._warming = threading.Thread(target=self._warm, daemon=True, name="stamps-warm")
            self._warming.start()

    def ready(self) -> bool:
        """The helper is running and not still loading: an ask now gets an answer.
        Asking it starts nothing (the player's locate thread asks it before a locate,
        and leaves the warming to the song's start and the turn)."""
        return self.helper.running and not (self._warming is not None and self._warming.is_alive())

    def not_ready(self) -> Optional[str]:
        """Why a line cannot have stamps now, or None when it can. A helper that is not
        up is started in the background: no line waits for it."""
        if not self.helper.running:
            err = self.error
            self.warm()
            return f"no stamps: {err}" if err else "the stamps helper is still loading"
        if self._warming is not None and self._warming.is_alive():
            return "the stamps helper is still loading"
        return None

    def ask(self, text: str, voice: str, speed: Optional[float]) -> dict:
        why = self.not_ready()
        if why is not None:
            raise Skip(why, not_ready=True)
        try:
            return self.helper.ask(text, voice, float(speed or 1.0))
        except (_stamps.Unavailable, _stamps.Failed) as e:
            raise Skip(f"no stamps: {e}") from None

    def carry(self, text: str, y: np.ndarray, sr: int, speed: Optional[float],
              cue: Optional[int]) -> dict:
        """A clone's render lined up against the Kokoro references (:meth:`Helper.carry`)."""
        if not self.helper.running:
            err = self.error
            self.warm()
            raise Skip(f"no stamps: {err}" if err else "the stamps helper is still loading",
                       not_ready=True)
        if self._warming is not None and self._warming.is_alive():
            raise Skip("the stamps helper is still loading", not_ready=True)
        try:
            return self.helper.carry(text, y, sr, float(speed or 1.0), cue,
                                     timeout=CARRY_TIMEOUT_S)
        except (_stamps.Unavailable, _stamps.Failed) as e:
            raise Skip(f"no line-up: {e}") from None


_STAMPS: Optional[Stamps] = None
_STAMPS_LOCK = threading.Lock()


def stamps() -> Stamps:
    """The player's one :class:`Stamps` (a bed's thread and a line's may both ask first)."""
    global _STAMPS
    with _STAMPS_LOCK:
        if _STAMPS is None:
            _STAMPS = Stamps()
        return _STAMPS


def warm_for(bed_item: dict, d: Optional[Path] = None) -> None:
    """A bed began: when its song has a beat map and flow is installed, start the
    stamps helper now, so the first line over it can flow."""
    song = bed_item.get("source_file") or bed_item.get("file")
    if not isinstance(song, str) or _beats.read(song, d) is None:
        return
    if _stamps.missing() and os.environ.get(_stamps.ENV) is None:
        return
    stamps().warm()


def locate(y: np.ndarray, sr: int, text: str, voice: str, speed: Optional[float],
           backend: str = "kokoro") -> dict:
    """Where the render ``y`` of ``text`` puts its stress: :func:`mouth.stress.pick`'s
    record (``onset_s``, ``word``, ...), and for a clone (``backend="clone"``) its
    ``clone`` record. :class:`Skip` when it cannot be found."""
    clean, cue = _stress.parse_cue(text)
    if backend == "clone":
        return _clone_locate(y, sr, clean, cue, speed)
    st = stamps().ask(clean, voice, speed)
    try:
        return _stress.pick(st, clean, y, sr, cue)
    except (_stress.Mismatch, ValueError) as e:
        raise Skip(f"the stamps do not fit the render: {e}") from None


# -- a clone's line: lined up against Kokoro, and its words heard --------------------------

def words_match(said: str, heard_text: str) -> float:
    """How well the words heard match the words said, 0 to 1: difflib's ratio over the
    two word lists (case and punctuation ignored), so one word missed or misheard in a
    line of five still scores 0.8."""
    a, b = _stress.words(said), _stress.words(heard_text)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(a=a, b=b, autojunk=False).ratio()


def _stt_engine() -> tuple[str, str]:
    """(url, model) of the ears' engine for a final text: ``$EARS_LISTEN_STT_URL`` and
    ``_MODEL``, else ears.json's ``final``, else Parakeet on the speech server. Read
    once a line, as the ears read it."""
    from ears import envnames
    from ears.listen import stt as _stt

    conf = _stt.conf_stt()
    url = envnames.get("EARS_LISTEN_STT_URL") or conf.get("url") or _stt.FALLBACK_URL
    model = _stt.model_for(url, envnames.get("EARS_LISTEN_STT_MODEL") or conf.get("model"))
    return str(url), str(model)


def _to_16k(y: np.ndarray, sr: int) -> np.ndarray:
    """``y`` at 16 kHz, int16, as the ears' engines take it (FFT resampling: a line is
    seconds long)."""
    from ears.listen.sources import SAMPLE_RATE

    x = np.asarray(y, dtype=np.float64).reshape(-1)
    if sr != SAMPLE_RATE and len(x):
        n = max(1, int(round(len(x) * SAMPLE_RATE / sr)))
        spec = np.fft.rfft(x)
        out = np.zeros(n // 2 + 1, dtype=complex)
        k = min(len(out), len(spec))
        out[:k] = spec[:k]
        x = np.fft.irfft(out, n) * (n / len(x))
    return np.clip(np.round(x * 32767), -32768, 32767).astype(np.int16)


def heard(y: np.ndarray, sr: int) -> str:
    """What the ears' speech-to-text engine hears in the render ``y``
    (:class:`ears.listen.stt.WhisperSTT` at :func:`_stt_engine`). Raises on any failure."""
    from ears.listen.stt import WhisperSTT

    url, model = _stt_engine()
    stt = WhisperSTT(url, model=model, timeout=WORDS_TIMEOUT_S, connect_retries=0)
    try:
        return stt.transcribe(_to_16k(y, sr))
    finally:
        stt.close()


def _heard_later(y: np.ndarray, sr: int) -> tuple[threading.Thread, dict]:
    """Start :func:`heard` on a thread of its own; its answer lands in the dict."""
    box: dict = {}

    def run() -> None:
        t0 = time.monotonic()
        try:
            box["text"] = heard(y, sr)
        except Exception as e:  # noqa: BLE001 - said on the line's record
            box["error"] = f"{type(e).__name__}: {e}"[:200]
        box["s"] = round(time.monotonic() - t0, 3)

    th = threading.Thread(target=run, daemon=True, name="flow-heard")
    th.start()
    return th, box


#: A clone line cued on its first word, whose stressed vowel is that word's first, skips the
#: line-up: its onset is the steepest 300-3000 Hz rise from FRONT_BEFORE_S before the
#: render's first sound to FRONT_AFTER_S after it (:func:`_front_locate`). Replayed with no
#: model on every logged flow line (140): af_sky 46 eligible, 42 taken, 42 inside 30 ms;
#: other Kokoro voices 4, 3, 3; clones 3, 3, 3; none wrong. At +0.12 s a clone line was
#: missed (its vowel came 124 ms in); at +0.20 s one Kokoro line snapped wrong.
FRONT_BEFORE_S = 0.01
FRONT_AFTER_S = 0.16


def _front_locate(y: np.ndarray, sr: int, clean: str, cue: int) -> Optional[dict]:
    """A clone line's stress when its cue is its first word and that word's stressed vowel
    is its first: the steepest rise just after the render's first sound. None (no first
    sound, no rise there, another word, a word the lexicons lack or stressed later), and
    the line-up runs as before."""
    spans = list(_stress.WORD.finditer(clean))
    if cue != 0 or not spans or not _stress.stress_first(spans[0].group(0)):
        return None
    first = _stress.first_sound(y, sr)
    if first is None:
        return None
    lo, hi = first - FRONT_BEFORE_S, first + FRONT_AFTER_S
    onset, how = _stress.refine_between(y, sr, lo, hi)
    if onset is None:
        return None
    return {"word": spans[0].group(0), "onset_s": round(onset, 3), "onset_from": how,
            "clone": {"how": "front", "first_sound_s": round(first, 3),
                      "window_s": [round(lo, 3), round(hi, 3)]}}


def _clone_locate(y: np.ndarray, sr: int, clean: str, cue: Optional[int],
                  speed: Optional[float]) -> dict:
    """:func:`locate` for a clone. Cued on its first word, stressed on that word's first
    vowel: the rise just after the render's first sound (:func:`_front_locate`), with no
    line-up and no words check. Otherwise, or when that finds nothing: the words heard
    while the line-up runs, then the gate, the words check and the onset picker."""
    if cue is not None:
        got = _front_locate(y, sr, clean, cue)
        if got is not None:
            return got
    th, box = _heard_later(y, sr)
    c = stamps().carry(clean, y, sr, speed, cue)
    th.join(WORDS_TIMEOUT_S)
    ms = lambda v: None if v is None else round(float(v) * 1000, 1)   # noqa: E731
    rec = {"estimate_s": round(float(c["estimate_s"]), 3), "how": c.get("how"),
           "refs": c.get("refs"), "spread_ms": ms(c.get("spread_s")), "gap_ms": ms(c.get("gap_s")),
           "refs_s": c.get("refs_s"), "warps_s": c.get("warps_s"), "words_s": box.get("s")}
    out = {"word": c.get("word"), "clone": rec}
    why = _align.gate(c)
    if "text" in box:
        rec["heard"] = box["text"][:200]
        rec["words"] = round(words_match(clean, box["text"]), 3)
    if why is not None:
        raise Skip(f"the clone's line-up failed the gate: {why}", out)
    if "error" in box:
        raise Skip(f"the words check could not run: {box['error']}", out)
    if "text" not in box:
        raise Skip(f"the words check gave no answer in {WORDS_TIMEOUT_S:g} s", out)
    if rec["words"] < WORDS_MIN:
        raise Skip(f"the words heard are not the line's: they match {rec['words']:.2f} "
                   f"(at least {WORDS_MIN})", out)
    onset, how = _stress.refine(y, sr, float(c["estimate_s"]))
    notes = list(c.get("notes") or [])
    if onset is None:
        notes.append("no energy rise near the estimate: kept the estimate")
        onset, how = float(c["estimate_s"]), "estimate"
    return {**out, "word_index": c.get("word_index"), "phonemes": c.get("phonemes"),
            "estimate_s": rec["estimate_s"], "notes": notes, "onset_s": round(onset, 3),
            "onset_from": how, "refined": how != "estimate"}


def voice_text(text: str) -> str:
    """The text every line is rendered from: the writer's cue stars stripped
    (``*Love*`` -> ``Love``), music or none, so a cued line and an uncued one render alike
    and a writer need not know whether a song is playing (the user: "the music stops, so no
    asterisks, please"). Stars that hug no word stay."""
    return _stress.parse_cue(text)[0]
