"""The player: one resident process, one utterance at a time, in playlist order.

``say`` drops a mail into the queue maildir's ``new/`` (box.py) and makes
sure a player is running (the ``player.lock`` flock is held by whoever
plays); it never waits for the audio. Mail to mouth@<host> lands in the same
``new/``. The player takes the first line in play order (priority, then
arrival) to ``cur/``, synthesises, flags it when done (S spoken, T not, P
passed), and writes to the heard log:

- ``saying`` at the FIRST audio frame handed to the device:
  ``utt text voice backend device requested_ts gen_s``
- ``said`` when playback ends:
  ``utt played_s dur_s cut cut_at_s text_played_est underrun_s underruns
  device_gaps device_gap_s device_gap_max_s reason`` (``underrun_s``: silence
  the device got mid-line because synthesis fell behind real time; the
  callback ran on time and found the queue empty. ``device_gap*``: silence the
  DEVICE inserted because the mouth's callback ran late, the host starved,
  measured from the device clock. ``device_gaps`` counts episodes, late
  ~50 ms samples in a row merged into one, ``device_gap_s`` totals their lost
  time and ``device_gap_max_s`` is the longest episode: ~50 ms resolution,
  not the longest single silence. On ``null`` and ``call:`` all three are 0,
  meaning "no device callback", and the row's ``device`` tells which. Played
  rows always carry them; a line that never played has none), where reason
  is ``done``, ``stop``, ``barge-in``, ``device-absent`` (not there at the
  start), ``open-failed`` (there, but it refused to open: ``detail`` says why),
  ``device-lost`` (stopped taking audio mid-play) or ``error``.

``text_played_est`` is an ESTIMATE: the text cut at the played fraction of
the audio, back to a word boundary, until the backends give word timings.
``dur_s`` is absent when a cut came before synthesis finished.

A stop is a file, ``stop``: ``{"t": epoch, "reason": ..., "flush": bool}``.
It cuts every utterance requested at or before ``t`` (the one playing within
50 ms, and, with flush, the queued ones: each gets a ``said`` with
``played_s`` 0 and no ``saying``, so every requested utterance is accounted
for). A stop never touches an utterance requested after it.
"""

from __future__ import annotations

import fcntl
import functools
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from ears import envnames, heard

from . import audio as _audio
from . import backends as _backends
from . import bed as _bed
from . import flow as _flow
from . import flowswitch as _flowswitch
from . import box as _box
from . import maillog
from . import output as _output
from . import hold as _hold
from . import instrumental as _instrumental
from . import splitwait as _splitwait
from . import stems as _stems
from . import onset as _onset
from . import level as _level
from . import mpv as _mpv
from . import voices as _voices
from .paths import mouth_dir


_SYNTH_KEYS = ("text", "voice", "speed", "backend", "file", "start", "end")

#: The player renders queued lines ahead while the audio already rendered ahead is
#: under this many seconds: a flush throws it all away (one line ahead always renders).
AHEAD_S = 10.0


def _same_render(synth: "Synth", item: dict) -> bool:
    """Is ``synth`` the render of ``item`` as it stands now: its utt, and every
    ``_SYNTH_KEYS`` field (an amend changes them)?"""
    return synth.utt == item.get("utt") and all(synth.item.get(k) == item.get(k) for k in _SYNTH_KEYS)


def _ahead_s(synth: "Synth") -> float:
    """Seconds of audio a render ahead holds: its frames once finished, else the
    estimate ``play_one`` makes for a line (15 characters a second)."""
    if synth.finished:
        return synth.frames / synth.sample_rate
    return len(synth.item.get("text") or "") / 15.0 / (synth.item.get("speed") or 1.0)


_duck: dict = {"prev": None, "ctl": None, "holders": [], "skipped": False}
_duck_lock = threading.RLock()   # a bed's first frame and a line's can race for the one DJ


def _dj_gate(item: Optional[dict], d: Path) -> tuple:
    """``duckswitch.decide`` for the DJ: ``(dip?, by)``. A gate that cannot answer
    leaves today's DJ dip in charge (a file's own stamp, else on), never a lost line."""
    from . import duckswitch

    try:
        return duckswitch.decide(item, d, device=(item or {}).get("device"))
    except Exception:  # noqa: BLE001 - a duck that cannot decide never stops a line
        return (_bed.ducks(item), _bed._from(item)) if item is not None else (True, "builtin")


def _dj_skipped(item: Optional[dict], why: str, by: str) -> None:
    """The DJ's ``event: duck-skipped`` row: ``lane: dj``,
    beside the bed's rows and through the same ``heard.event``. Never raises."""
    if item is None:
        return
    try:
        rec = heard.event("duck-skipped", utt=item.get("utt"), device=item.get("device"),
                          source="mouth", directory=_log_dir(item), session=item.get("session"),
                          agent=item.get("agent"), lane="dj", why=why, by=by)
    except (OSError, ValueError):
        return
    maillog.entry(item, "duck-skipped", rec)


def _duck_on(item: Optional[dict] = None, d: Optional[Path] = None, *,
             line: Optional[dict] = None) -> None:
    """Lower the DJ's music while the mouth speaks ($MOUTH_DUCK, a volume 0-100).

    mpv stays its own stream: no mixing, just its volume, through its IPC
    socket (mpv.py). Once per run of lines; _duck_off restores it when the queue
    is empty, so stacked lines don't pump the music between them.

    The gate first: ``item`` is a played
    file's own item, so its ``--duck``/``--no-duck`` beats a ``mouth duck``
    override; None is a spoken line (``line``, named on the row), which the
    override and the host's ``music_duck`` answer. Gate no: the DJ is not
    lowered, and ONE ``duck-skipped`` row (``lane: dj``, ``why`` play or say,
    ``by``) is written per run, latched by ``skipped`` (cleared by _duck_off,
    and by a dip, so it never blocks one).

    Who wins the one DJ volume (a test pins it): its HOLDERS. Every caller whose
    gate said yes while the DJ was down holds it (the one that lowered it, and
    any that joined after; lines hold it as one, None). A no lifts a lowered DJ
    only if no holder would dip it now. So a ``--duck`` file keeps the DJ down
    under ``mouth duck off`` while lines play over it, whether it lowered the
    DJ or joined a dip lines made; a DJ that lines lowered comes up at the next
    line once the override says off; and a ``--no-duck`` file never raises a DJ
    that lines lowered. Where the DJ stays down for a holder, the no writes no
    row: nothing was skipped. Holders last the run, as the dip does.
    """
    level = envnames.get("MOUTH_DUCK")
    if not level:
        return
    d = Path(d) if d is not None else mouth_dir()
    on, by = _dj_gate(item, d)
    why = "say" if item is None else "play"
    with _duck_lock:
        if not on:
            if _duck["prev"] is not None:
                if any(_dj_gate(h, d)[0] for h in _duck["holders"]):
                    return                     # a holder still dips it: down it stays
                _duck_off()                    # the override reached it: up, a skipped dip
            elif _duck["skipped"] or not _dj_would_dip(int(level)):
                return
            if not _duck["skipped"]:
                _duck["skipped"] = True
                _dj_skipped(item if item is not None else line, why, by)
            return
        _duck["skipped"] = False
        if _duck["prev"] is not None:
            if not any(h is item for h in _duck["holders"]):
                _duck["holders"].append(item)  # it joins the dip: a --duck file holds it too
            return
        try:
            ctl = _mpv.Mpv()
            prev = ctl.volume()
            if prev is not None and prev > int(level):
                ctl.volume(int(level))
                _duck.update(prev=prev, ctl=ctl, holders=[item])
        except Exception:  # noqa: BLE001 - no DJ, no ducking; never a reason not to speak
            pass


def _dj_would_dip(level: int) -> bool:
    """Whether a dip the gate stopped was a real one: a DJ is playing above
    ``level`` (no DJ, nothing skipped; no row)."""
    try:
        prev = _mpv.Mpv().volume()
        return prev is not None and prev > level
    except Exception:  # noqa: BLE001 - no DJ: nothing to skip
        return False


def _duck_off() -> None:
    with _duck_lock:
        _duck["skipped"] = False
        if _duck["prev"] is None:
            return
        try:
            _duck["ctl"].volume(_duck["prev"])
        except Exception:  # noqa: BLE001
            pass
        finally:
            _duck.update(prev=None, ctl=None, holders=[])


class _Cut(Exception):
    pass


def _abort(out) -> None:
    """Abort without trusting the device: a dead one may hang abort() too."""
    import threading

    if out is None:   # a flow line cut before its lane opened
        return
    t = threading.Thread(target=out.abort, daemon=True)
    t.start()
    t.join(1.0)


def _read_stop(d: Path) -> Optional[dict]:
    try:
        return json.loads((d / "stop").read_text())
    except (FileNotFoundError, ValueError):
        return None


def _log_dir(item: dict) -> Optional[Path]:
    return Path(item["log_dir"]) if item.get("log_dir") else None


def _common(item: dict) -> dict:
    return {"utt": item["utt"], "voice": item.get("voice"), "backend": item.get("backend"),
            "backend_asked": item.get("backend_asked"), "pan": item.get("pan"),
            # the rung that chose the device (mouth.resolve_device): flag, mail, call,
            # env, settings or default; the device itself is the caller's
            "device_from": item.get("device_from"),
            "session": item.get("session"), "agent": item.get("agent"),
            "requested_ts": item.get("requested_ts"), "directory": _log_dir(item),
            "file": item.get("file"), "start": item.get("start"), "end": item.get("end"),
            # a played file's instrumental: file is what played, source_file the
            # file asked for (None, dropped, when it played as it is), and the
            # layer that turned the setting on or off (instrumental.swap)
            "source_file": item.get("source_file"), "instrumental_from": item.get("instrumental_from"),
            # mouth play --stem: the stem names asked for; file is the first one (stems.resolve)
            "stem": item.get("stem"),
            # a play that waited for its file's split: what the split came to, and why
            # it plays as it is when it does (splitwait.settle); None is dropped
            "split": item.get("split"),
            "mail_id": item.get("mail_id"), "hold": item.get("hold"),
            # room: held by the room default (hold.ROOM_HOLD), not by its sender
            "hold_from": item.get("hold_from"),
            "interest": item.get("interest"), "resume_of": item.get("resume_of"),
            # a say-again replay names the line it replays, so the keeper
            # follows it back to the original; its text is the original's own
            "again_of": item.get("again_of"),
            "barge_refused": item.get("barge_refused"),
            "expires_t": item.get("expires_t"),
            # the level it played at; the player fills it at take
            "volume": item.get("volume"), "volume_from": item.get("volume_from"),
            # the line's thread on its saying/said, so a past line says which
            # turn it answered and which call it is in; None is dropped
            "in_reply_to": item.get("in_reply_to"), "call_id": item.get("call_id"),
            # the host's own line (mouth say --alert), which no seat said: a reader of
            # the heard log can tell it from a seat's line. Every other line's rows
            # carry no such key (None is dropped)
            "alert": True if item.get("alert") is True else None}


def _gain(item: dict) -> Optional[float]:
    """The line's volume as a linear gain (``volume / 100``), or
    None at 100 (or no level), where nothing is multiplied: today's samples,
    byte for byte. A bad level plays at 100 rather than not at all."""
    v = _voices._pct(item.get("volume"))
    return None if v is None or v == 100 else v / 100.0


def text_at(text: str, fraction: float) -> str:
    """The text cut at ``fraction`` of its length, back to a word boundary."""
    if fraction >= 1.0:
        return text
    if fraction <= 0.0:
        return ""
    cut = int(len(text) * fraction)
    head = text[:cut]
    if cut < len(text) and not text[cut].isspace() and " " in head:
        head = head[: head.rfind(" ")]
    return head.rstrip()


def _said(item: dict, **fields) -> dict:
    if fields.get("cut") and fields.get("reason") == "barge-in" and "underruns" in fields:
        # the user's words cut a PLAYING line (play_one writes underruns, said_unplayed never
        # does): decide the replay NOW, so its notice says what the player will do
        fields.update(_plan(item, fields))
    replayed = item.get("resume_of") and not fields.get("cut") and fields.get("reason") == "done"
    from . import notice

    # a notice's send is queued, never waited for: the row says `pending <addr>`, and
    # the send starts once the row is written, so its `event: notice` row follows it
    with notice.held():
        if item.get("again_of"):
            # a say-again replay: ONE note on every said row,
            # played, cut or dropped, in place of the drop notice; it rides, never wakes
            fields["notice"] = notice.again(item, fields)
        elif fields.get("cut") or replayed:  # a drop, or a replay heard in full
            fields["notice"] = notice.dropped(item, fields)
        elif item.get("flow_notice") is True:
            # played in full, and its caller turned the flow notice on: how it flowed
            fields["notice"] = notice.flowed(item, fields)
        rec = heard.said(**fields)
    maillog.entry(item, "said", rec)
    return rec


def _log(rec: dict) -> None:
    """One JSON line on the player's stdout, which is ``player.log``: the
    barge and duck records. Never raises; a record that
    cannot be written is dropped and the line plays on."""
    try:
        print(json.dumps(rec), flush=True)
    except Exception:  # noqa: BLE001 - logging never stops a line
        pass


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds")


class BargeLog:
    """One line's barge decision records: `emit` turns
    a `hold.barge` trace into ``kind: barge`` records on player.log.

    `barge` re-weighs every partial since the line began on every poll, so a
    partial is printed the first time it is weighed and again ONLY when its
    classification changes (a label landing, ``near()`` moving): the
    signature is (skip, speaker, dropped, counted, asks, verdict), never the
    running count. ``ignore`` names the list in force: ``default`` or
    ``setting`` (`hold.barge_ignore_words`)."""

    def __init__(self, utt: Optional[str], ignore: str = "default", log: Optional[Callable] = None) -> None:
        self.utt, self.ignore, self._log = utt, ignore, log
        self._seen: dict = {}

    @staticmethod
    def _key(e: dict):
        seq = e.get("seq")
        return seq if isinstance(seq, int) else (e.get("ts"), e.get("text"))

    @staticmethod
    def _signature(e: dict) -> tuple:
        dropped = e.get("dropped") or {}
        return (e.get("skip"), e.get("speaker"), tuple((k, tuple(v)) for k, v in sorted(dropped.items())),
                tuple(e.get("counted") or ()), tuple(e.get("asks") or ()), e.get("verdict"))

    def emit(self, trace: list) -> list:
        """Print each entry of ``trace`` that is new or changed; return them."""
        out = []
        at = None
        for e in trace:
            key, sig = self._key(e), self._signature(e)
            if self._seen.get(key) == sig:
                continue
            self._seen[key] = sig
            at = at or _iso(time.time())
            rec = {"kind": "barge", "utt": self.utt, **e, "ignore": self.ignore, "at": at}
            (_log if self._log is None else self._log)(rec)
            out.append(rec)
        return out


def _log_duck(item: dict, out, bduck: "_onset.BargeDuck", reason: str) -> None:
    """The line's duck record on player.log: once, at
    its end, done or cut, for a line that had a BargeDuck, a call line too.
    A line with none (a speaker, the null device,
    ``barge_duck_level`` 100) never gets here."""
    _log(bduck.record(utt=item.get("utt"), device=getattr(out, "name", item.get("device")),
                      cut=reason != "done", reason=reason))


def _saying(item: dict, text: str, **fields) -> dict:
    rec = heard.saying(text, **fields)
    maillog.entry(item, "saying", rec)
    return rec


def said_unplayed(item: dict, reason: str, device: Optional[str] = None, detail: Optional[str] = None,
                  cut_named: Optional[dict] = None) -> dict:
    """The said row of a line that never played. ``cut_named``: the `CUT_KEYS`
    fields of the barge-in stop that flushed it (`_stop_cut_fields`), so a
    flushed line names the words that cut it."""
    return _said(item, **_common(item), device=device or item.get("device"), played_s=0.0,
                 cut=True, cut_at_s=0.0, text_played_est="", reason=reason, detail=detail,
                 **(cut_named or {}))


def said_not_opened(item: dict, e: BaseException) -> dict:
    """The said row of a line whose output did not open (``open_output``): ``device-absent``
    only for a :class:`~mouth.canplay.DeviceAbsent` (the device, or PortAudio, is not
    there), else ``open-failed`` with the cause, ``PortAudioError: ... Invalid number of
    channels [-9998]`` say: the device is there and refused."""
    if isinstance(e, _output.DeviceAbsent):
        return said_unplayed(item, "device-absent", detail=str(e)[:300])
    return said_unplayed(item, "open-failed", detail=f"{type(e).__name__}: {e}"[:300])


#: What names a barge-in cut: the words that cut it,
#: how (``words`` or ``stop-ask``), and the N in force with its layer. On the
#: cut line's said row, on the stop record, and from it on every line it flushes.
CUT_KEYS = ("cut_by", "cut_how", "barge_words", "barge_words_from")


def _cut_fields(trace: list, policy: dict) -> dict:
    """The `CUT_KEYS` of the poll that cut a line (``trace``, `hold.cut_words`)
    under its ``policy`` (`hold.barge_policy`); {} when the trace holds no cut.
    ``barge_words`` is None under ``--no-barge`` (a stop ask still cuts), and a
    None is dropped from the row. Never raises."""
    try:
        words, how = _hold.cut_words(trace)
        if how is None:
            return {}
        return {"cut_by": words, "cut_how": how, "barge_words": policy.get("words"),
                "barge_words_from": policy.get("words_from")}
    except Exception:  # noqa: BLE001 - naming the words never changes the cut
        return {}


def _stop_cut_fields(stop: Optional[dict]) -> dict:
    """The `CUT_KEYS` a barge-in stop record carries; {} for any other stop."""
    if not stop or stop.get("reason") != "barge-in":
        return {}
    return {k: stop[k] for k in CUT_KEYS if stop.get(k) is not None}


#: One locate at a time, whoever asks: the prefetch side's locate thread, or a line's turn
#: when nothing was located ahead. The stamps helper is one child process; its own lock
#: (``kokoro_stamps.Helper``) already serialises each ask, and this one holds the whole
#: locate (a clone's words check and the onset picker run outside the helper).
_LOCATE_LOCK = threading.Lock()

#: The longest a line's turn waits for its stress, from when it reaches _flow_place, the
#: lock wait included: past it the line is spoken at once (hold: none). A Kokoro locate
#: takes 0.26 to 0.54 s; one evening's clone locates took 4 to 8 s and failed 12 times in
#: 13, and two turns waited 4.5 s and 3.2 s on one still in flight. 4 s, not 1: the user
#: chose the wait for a clone (a 2.3 s locate landed on its bar), and 4 s still cuts the
#: 5 s whisper timeouts and the 5 to 8 s line-ups that fail. Back to 1 s once a quick
#: guess at a clone's stress lands.
LOCATE_CAP_S = 4.0


class Located:
    """Where a render puts its stress (:mod:`mouth.flow`): ``loc`` (:func:`flow.locate`'s
    record), or ``skip`` (its :class:`flow.Skip`), or ``error`` (any other failure, as its
    record's why), and ``s``, how long it took. ``done`` is set when the answer is in.
    ``ahead``: found by serve's locate thread, not by the line's turn. It belongs to
    the one render it was found in (``Synth.located``, claimed by
    :meth:`Synth.claim_locate`): an amend drops both."""

    def __init__(self, ahead: bool = True) -> None:
        self.ahead = ahead
        self.done = threading.Event()
        self.loc: Optional[dict] = None
        self.skip: Optional[BaseException] = None
        self.error: Optional[str] = None
        self.s: Optional[float] = None
        self.t_lock: Optional[float] = None   # monotonic: when the locate had the lock
        self.abandoned = False                # the turn gave up on it: nobody will use it

    def find(self, synth: "Synth") -> None:
        """Locate ``synth``'s whole render, under :data:`_LOCATE_LOCK`; always sets ``done``."""
        y = (np.concatenate(synth.snapshot()) if synth.frames
             else np.zeros(0, dtype=np.float32))
        self.find_y(y, synth.sample_rate, synth.item["text"], synth.voice,
                    synth.item.get("speed"), synth.backend.name)

    def find_y(self, y, sr: int, text: str, voice: str, speed, backend: str) -> None:
        """:meth:`find`'s body, on a render in hand. An answer the turn has abandoned is
        not worked for: read once the lock is held, it returns at once (one already in
        the helper cannot be recalled). Always sets ``done``."""
        try:
            with _LOCATE_LOCK:
                self.t_lock = t0 = time.monotonic()
                if self.abandoned:
                    return
                try:
                    self.loc = _flow.locate(y, sr, text, voice, speed, backend=backend)
                except _flow.Skip as e:
                    self.skip = e
                except Exception as e:  # noqa: BLE001 - said on the line's record, as at the turn
                    self.error = f"{type(e).__name__}: {e}"[:200]
                self.s = round(time.monotonic() - t0, 3)
        finally:
            self.done.set()


class Synth:
    """Synthesis in its own thread, running ahead of playback into a buffer.

    Playback reads the buffer, so synthesis never waits on the device. When
    one utterance's synthesis finishes, the player starts the NEXT one while
    this one is still playing (stacked lines had 0.3 s of dead
    air between them, the next item's synthesis). One at a time on the TTS
    server, never two at once.
    """

    def __init__(self, item: dict, on_done=None, text: Optional[str] = None) -> None:
        self.item = item
        # what the voice is given: the line without its cue stars (*Love* -> Love), music
        # or none, so a writer never has to know whether a song plays; or the text it is
        # told (Synth.again)
        self.text = _flow.voice_text(item["text"]) if text is None else text
        self.utt = item["utt"]
        if item.get("file"):
            self.backend, self.voice = _backends.FileSound(item["file"], item.get("start"),
                                                           item.get("end")), ""
        else:
            self.backend, self.voice = _backends.resolve(item.get("backend") or "auto",
                                                         item.get("voice") or "af_sky")
        self.sample_rate = self.backend.sample_rate
        self.frames = 0
        self.t0 = time.monotonic()
        self.t_first: Optional[float] = None
        self.done = False
        self.finished = False  # every block synthesised: not cancelled first, no error
        self.error: Optional[BaseException] = None
        self._blocks: list = []
        self._cond = threading.Condition()
        self._cancel = threading.Event()
        self._on_done = on_done
        self.located: Optional[Located] = None   # its stress (claim_locate)
        self._claim = threading.Lock()
        self.unheld = False                       # its line asked for no hold (serve)
        self.no_until = 0.0                       # would_flow said no: not asked again till then
        threading.Thread(target=self._run, daemon=True, name=f"synth-{self.utt}").start()

    def _run(self) -> None:
        gen = None
        try:
            gen = self.backend.stream(self.text, self.voice, self.item.get("speed"))
            for block in gen:
                if self._cancel.is_set():
                    break
                with self._cond:
                    if self.t_first is None:
                        self.t_first = time.monotonic()
                    self._blocks.append(block)
                    self.frames += len(block)
                    self._cond.notify_all()
            else:
                self.finished = True
        except BaseException as e:  # noqa: BLE001 - surfaced to the player through blocks()
            self.error = e
        finally:
            if gen is not None:
                try:
                    gen.close()  # a cancel must not leave the request open
                except Exception:  # noqa: BLE001
                    pass
            with self._cond:
                self.done = True
                self._cond.notify_all()
        if self.finished and self._on_done and not self._cancel.is_set():
            try:
                self._on_done(self)
            except Exception:  # noqa: BLE001
                pass

    def claim_locate(self, ahead: bool) -> tuple[Located, bool]:
        """This render's :class:`Located`, and whether the caller just claimed it (and
        so must find it). Whoever claims first finds the stress, serve's locate thread
        or the line's turn; the other waits on that answer. Never two for one render."""
        with self._claim:
            if self.located is None:
                self.located = Located(ahead=ahead)
                return self.located, True
            return self.located, False

    def unclaim(self, located: Located) -> None:
        """Drop ``located`` if it is still this render's (a not-ready Skip: no answer)."""
        with self._claim:
            if self.located is located:
                self.located = None

    @property
    def gen_s(self) -> Optional[float]:
        return round(self.t_first - self.t0, 3) if self.t_first is not None else None

    def cancel(self) -> None:
        self._cancel.set()

    def again(self, text: str, wait_s: float = 5.0) -> "Synth":
        """This line rendered anew from ``text``. This render is cancelled, and ended
        first (up to ``wait_s``), so the TTS server still has one at a time."""
        self.cancel()
        end = time.monotonic() + wait_s
        while not self.wait_for(sys.maxsize) and time.monotonic() < end:
            pass
        return Synth(self.item, on_done=self._on_done, text=text)

    def wait_for(self, frames: int, tick: float = _backends.BLOCK_S) -> bool:
        """True once ``frames`` of audio are buffered or the synthesis has ended
        (done, cut or failed); else wait up to ``tick`` and say whether it is now."""
        with self._cond:
            if self.frames < frames and not self.done:
                self._cond.wait(tick)
            return self.frames >= frames or self.done

    def snapshot(self) -> list:
        """The blocks synthesised so far (all of them once ``finished``)."""
        with self._cond:
            return list(self._blocks)

    def blocks(self, tick: float = _backends.BLOCK_S):
        """Yield audio blocks as they arrive; ``None`` every ``tick`` while waiting,
        so the player can look for a stop during a slow synthesis."""
        i = 0
        while True:
            with self._cond:
                if i >= len(self._blocks) and not self.done:
                    self._cond.wait(tick)
                if i < len(self._blocks):
                    block = self._blocks[i]
                    i += 1
                elif self.done:
                    if self.error is not None:
                        raise self.error
                    return
                else:
                    block = None
            yield block


def _cut_by_mail(q: "_box.Queue", item: dict, same=None) -> Optional[str]:
    """Why a mail that landed meanwhile cuts this line, if one does: a retract
    naming it (``retracted``), or a ``now`` line queued after it
    (``interrupted``). ``say --now`` and ``mouth retract`` cut at once instead.

    ``same`` narrows the ``now`` look to the lines it accepts: a bed passes
    "lines for my own device", so a ``now`` to another device
    never cuts the music."""
    for e in q.entries():
        if e["_retract"] and e["_sup"] == item.get("mail_id") and e["_allowed"] and e["_sup_trust"]:  # trusted Supersedes
            return "retracted"
    for x in q.lines():
        if x.get("priority") == "now" and x["requested_t"] > item["requested_t"] and x["utt"] != item["utt"] \
                and (same is None or same(x)):
            return "interrupted"
    return None


def _superseded(q: "_box.Queue", item: dict) -> bool:
    """A mail that supersedes this line landed after the player took it:
    ``mouth amend`` of a line taken but not yet heard, or a ``Supersedes:`` mail
    from an allowed sender. A retract is :func:`_cut_by_mail`'s. Only asked
    before the line's first frame: a line already heard is never cut for an
    amend, and its correction plays after it, as news.

    The cut is gated as a queued line's replacement is: the mail's
    ``Supersedes`` must be trusted (``_sup_trust``: a local drop, which is what
    ``mouth amend`` writes, or a v2 signature covering it), or come From the
    line's own sender (:func:`box._same_from`). Anything else may not
    cut another sender's line before its first frame, silently: the line plays,
    and the mail plays after it, as news (it names no queued line). A mail
    refused whole (``_untrusted``: a file outside the sounds dir, a call it may
    not place) cuts nothing either, trusted or not: it never plays in the line's
    place, so the line plays, as a queued line's target is left untouched."""
    mid = item.get("mail_id")
    if not mid:
        return False
    own = {"_from": (item.get("mail_from") or "")[:200]}   # the line's From, as read() keeps it
    return any(e["_sup"] == mid and not e["_retract"] and e["_allowed"]
               # a mail Queue.lines() never plays (refused whole, a notice reply, the user's own
               # turn) never cuts: as for a queued line, its target is untouched
               and not (e.get("_untrusted") or e.get("_notice_reply") or e.get("_heard"))
               and (e["_sup_trust"] or _box._same_from(e, own))   # trusted, or the same sender
               for e in q.entries())


def _mark_heard(d: Path, item: dict, t: float) -> None:
    """``playing.json`` says the line is AUDIBLE from now: ``first_frame_t``, the
    wall time of its first frame. Until then the line is taken but not
    yet heard (synthesis, the lead hold, opening the device), and ``mouth amend``
    may still replace it; once it is set, amend refuses. Never raises: a line
    whose mark cannot be written plays on."""
    p = d / "playing.json"
    try:
        cur = json.loads(p.read_text())
        if not isinstance(cur, dict) or cur.get("utt") != item.get("utt"):
            return
        tmp = d / ".playing.json.part"
        tmp.write_text(json.dumps({**cur, "first_frame_t": t}))
        tmp.rename(p)
    except (OSError, ValueError):
        pass


def _flow_place(item: dict, music: "_flow.Music", y, sr: int, subs: list, voice: str,
                check_stop: Callable[[], None], beds: "Optional[_bed.Beds]",
                backend: str = "kokoro", render: Optional[Synth] = None,
                locate_done: Optional[Callable[[], None]] = None) -> tuple:
    """Hold a whole render for the next downbeat its stress can make (:mod:`mouth.flow`).

    Returns ``(out, flow, pre)``. Placed: ``out`` is the line's lane over the music,
    handed the whole line and sealed (``write_whole``; ``pre`` is every block), begun on
    its frame; ``flow``
    names the bar. Not placed: ``flow`` says why (``hold: none``), ``pre`` is 0 and
    ``out`` is None, or the line's own output when the music ended while it was asked
    for. A stop while the line is held cuts it: ``check_stop`` raises, the lane is
    dropped, and nothing of it is heard.

    ``render``: the Synth of ``y``. Its stress is claimed (:meth:`Synth.claim_locate`):
    found ahead by serve's locate thread, or still being found there, its answer is
    used (waited for, never found twice), and the record says ``located: "ahead"``
    with that search's ``locate_s``. Unclaimed, the turn claims it and has it found on a
    thread of its own. ``locate_wait_s``: the turn waited 0.01 s or more, for an answer
    being found ahead or for the one locate lock behind another line's. The turn waits at
    most :data:`LOCATE_CAP_S` in all: past it the line is spoken at once (``hold: none``,
    "the locate took too long"), and the locate is abandoned (not run, if it has not got
    the lock yet).
    """
    t0 = time.monotonic()

    def waited(t: float) -> dict:
        """``locate_wait_s`` when the turn waited 0.01 s or more for a locate."""
        w = round(t - t0, 3)
        return {"locate_wait_s": w} if w >= 0.01 else {}
    if render is not None:
        located, mine = render.claim_locate(ahead=False)
    else:
        located, mine = Located(ahead=False), True
    if mine:   # nobody found it ahead: the turn has it found, on a thread it can leave
        threading.Thread(target=located.find_y, daemon=True, name="locate-turn",
                         args=(y, sr, item["text"], voice, item.get("speed"), backend)).start()
    # one wait for both, at most LOCATE_CAP_S from here, the lock wait included
    deadline = t0 + LOCATE_CAP_S
    try:
        while not located.done.wait(0.02):   # never a second locate
            check_stop()
            if time.monotonic() >= deadline and not located.done.is_set():
                break
    except BaseException:
        located.abandoned = True   # cut while it waits (a stop, an amend): nobody will use it
        raise
    if not located.done.is_set():
        located.abandoned = True   # nobody will use it: not worked for, if not begun
        if locate_done is not None:
            locate_done()
        ahead = {"located": "ahead"} if located.ahead else {}
        return None, {"hold": "none", "why": f"the locate took too long (over {LOCATE_CAP_S:g} s)",
                      **ahead, "locate_wait_s": round(time.monotonic() - t0, 3)}, 0
    wait = waited(located.t_lock if mine and located.t_lock is not None else time.monotonic())
    if locate_done is not None:
        locate_done()   # the turn has its answer: the locate thread may start the next
    ahead = {"located": "ahead"} if located.ahead else {}
    if located.skip is not None:
        e = located.skip
        took = {"locate_s": located.s} if getattr(e, "rec", None) else {}
        return None, {**getattr(e, "rec", {}), "hold": "none", "why": str(e), **took,
                      **ahead, **wait}, 0
    if located.error is not None or located.loc is None:
        return None, {"hold": "none", "why": located.error or "no stress found", **ahead, **wait}, 0
    loc, took_s = located.loc, located.s
    onset = int(round(float(loc["onset_s"]) * sr))
    rec = {"hold": _flow.HOLD, "word": loc.get("word"), "onset_s": loc["onset_s"],
           "onset_from": loc.get("onset_from"), "locate_s": took_s, **ahead, **wait,
           "song": Path(music.song).name}
    if loc.get("stamps_off_ms"):   # the stamps were a frame off the render: count them
        rec["stamps_off_ms"] = loc["stamps_off_ms"]
    if loc.get("clone") is not None:
        rec["clone"] = loc["clone"]
    meta = {"text": item["text"], "who": item.get("agent")}
    moved: list = []
    at = _flow.parse_at(item.get("at"))   # mouth say --at: its own bar and beat, never later
    for _ in range(_flow.TRIES):
        check_stop()
        earliest = music.mix.head() + int(_flow.MARGIN_S * sr)
        if at is None:
            f, bar, t = _flow.slot(music, earliest, onset)
        else:
            try:
                f, bar, t = _flow.slot_at(music, earliest, onset, *at)
            except _flow.Missed as e:
                return None, {**rec, "hold": "none", "why": str(e), "missed_at": item["at"],
                              "moved": moved or None}, 0
        try:
            out = _output.open_output(item["device"], sr, item.get("pan"), meta=meta,
                                      start_frame=f)
        except _output.LateStart as e:
            moved.append({"from_bar": bar, "why": str(e)[:160]})
            continue
        if not isinstance(out, _output.MixLane):
            # the music ended between the look and the ask: its own output, at once
            return out, {**rec, "hold": "none", "why": "the music ended", "moved": moved or None}, 0
        if out.start_frame != f or out.held_on is not music.lane:   # another song began
            out.abort()
            return None, {**rec, "hold": "none", "why": "the music changed",
                          "moved": moved or None}, 0
        pre = len(subs)
        if beds is not None:
            beds.line_held()   # nothing is being said while it waits: no early duck
        try:
            try:
                out.write_whole(subs)   # the whole line in hand before its frame, and sealed
            except RuntimeError as e:   # its frame came first: as late as a LateStart
                out.abort()
                raise _output.LateStart(str(e), f) from None
            while out.held:
                if music.mix.error is not None or time.monotonic() > out.hold_until:
                    out.late = out.late or "the mixer never reached its frame"
                    break
                check_stop()
                time.sleep(0.005)
            if out.late is not None:
                out._refuse_late()
        except _output.LateStart as e:
            moved.append({"from_bar": bar, "why": str(e)[:160]})
            if music.mix.bed is not music.lane:   # its music is gone: no next downbeat
                return None, {**rec, "hold": "none", "why": "the music ended",
                              "moved": moved}, 0
            continue
        except BaseException:
            out.abort()   # a stop while it was held: the lane must not keep the mixer's
            raise
        return out, {**rec, "bar": bar, "beat": at[1] if at else 1, "downbeat_s": round(t, 4),
                     **({"at": item["at"]} if at else {}),
                     "start_frame": f, "stress_frame": f + onset,
                     "waited_s": round(time.monotonic() - t0, 3), "moved": moved or None}, pre
    return None, {**rec, "hold": "none", "moved": moved,
                  "why": f"its frame was refused {_flow.TRIES} times: never late on the beat"}, 0


class Placed:
    """The next line, placed on its bar while the line before it plays (flow bars, step 4):
    its lane on the same mixer, held for its frame and handed whole (``after`` the
    playing line's sealed lane), the Music it was placed against, its flow record, the
    level it was shaped with, and the ``_SYNTH_KEYS`` it was rendered from. ``serve``
    keeps one; ``play_one`` adopts it at the line's turn, or it is cut."""

    def __init__(self, item: dict, synth: Synth, lane, music: "_flow.Music", rec: dict,
                 lev, level_rec: Optional[dict]) -> None:
        self.utt = item.get("utt")
        self.keys = tuple(item.get(k) for k in _SYNTH_KEYS)
        self.item, self.synth, self.lane, self.music = item, synth, lane, music
        self.rec, self.lev, self.level_rec = rec, lev, level_rec

    def fits(self, item: dict) -> bool:
        """Still this line, unchanged, and its lane still good on the same music."""
        lane = self.lane
        return (item.get("utt") == self.utt
                and tuple(item.get(k) for k in _SYNTH_KEYS) == self.keys
                and lane.late is None and not lane.closed and not lane._aborted
                and lane.held_on is self.music.lane and self.music.mix.bed is self.music.lane)

    def cut(self) -> None:
        try:
            self.lane.abort()
        except Exception:  # noqa: BLE001 - a lane already gone is cut
            pass


def _shape_for_place(item: dict, synth: Synth, d: Path) -> tuple:
    """``(subs, lev, level_rec)``: the line's blocks shaped as ``play_one`` shapes them (the
    voice's level, then the line's volume), on the item as it will run."""
    sr = synth.sample_rate
    step = int(sr * _backends.BLOCK_S)
    run_item = item if synth.backend.name == item.get("backend") else \
        {**item, "backend": synth.backend.name, "backend_asked": item.get("backend")}
    gain = _gain(run_item)
    lev, level_rec = _level.for_line(run_item, synth.backend.name, sr, d=d, log=_log)
    y = np.concatenate(synth.snapshot()) if synth.frames else np.zeros(0, dtype=np.float32)
    subs = []
    for i in range(0, len(y), step):
        sub = y[i:i + step]
        if lev is not None:
            sub = lev.apply(sub)
        subs.append(sub if gain is None else (sub * gain).astype(sub.dtype, copy=False))
    return subs, lev, level_rec


def _place_after(item: dict, synth: Synth, after, music: "_flow.Music", d: Path,
                 shaped: Optional[tuple] = None) -> Optional[Placed]:
    """Place ``item`` (rendered in ``synth``, its stress found ahead) on the first bar it
    can make after the sealed lane ``after``, on the same mixer, whole. None when it
    cannot be placed (NotAfter, or its frame refused :data:`flow.TRIES` times): its turn
    then goes as before. Shaped as ``play_one`` shapes it (``shaped``, from
    :func:`_shape_for_place`, so serve can shape outside its lock and open and write
    under it), and the flow record is ``_flow_place``'s with ``placed: "ahead"``."""
    loc = synth.located.loc
    sr = synth.sample_rate
    subs, lev, level_rec = shaped if shaped is not None else _shape_for_place(item, synth, d)
    if not subs:
        return None
    onset = int(round(float(loc["onset_s"]) * sr))
    rec = {"hold": _flow.HOLD, "word": loc.get("word"), "onset_s": loc["onset_s"],
           "onset_from": loc.get("onset_from"), "locate_s": synth.located.s,
           "located": "ahead", "placed": "ahead", "song": Path(music.song).name}
    if loc.get("stamps_off_ms"):
        rec["stamps_off_ms"] = loc["stamps_off_ms"]
    if loc.get("clone") is not None:
        rec["clone"] = loc["clone"]
    meta = {"text": item["text"], "who": item.get("agent")}
    moved: list = []
    at = _flow.parse_at(item.get("at"))   # mouth say --at: its own bar and beat, never later
    for _ in range(_flow.TRIES):
        earliest = max(after.last_frame + 1, music.mix.head() + int(_flow.MARGIN_S * sr))
        if at is None:
            f, bar, t = _flow.slot(music, earliest, onset)
        else:
            try:
                f, bar, t = _flow.slot_at(music, earliest, onset, *at)
            except _flow.Missed:
                return None   # its turn says it was missed
        try:
            lane = _output.open_output(item["device"], sr, item.get("pan"), meta=meta,
                                       start_frame=f, after=after)
        except _output.NotAfter:
            return None
        except _output.LateStart as e:
            moved.append({"from_bar": bar, "why": str(e)[:160]})
            continue
        try:
            lane.write_whole(subs)
        except (RuntimeError, _output.LateStart) as e:
            lane.abort()
            moved.append({"from_bar": bar, "why": str(e)[:160]})
            continue
        return Placed(item, synth, lane, music,
                      {**rec, "bar": bar, "beat": at[1] if at else 1, "downbeat_s": round(t, 4),
                       **({"at": item["at"]} if at else {}), "start_frame": f,
                       "stress_frame": f + onset, "moved": moved or None}, lev, level_rec)
    return None


def _said_missed(item: dict, why: Optional[str], flow_rec: Optional[dict]) -> dict:
    """An ``--at`` line whose spot cannot land (passed, no music, no beat map, the music
    ended): filed ``reason: missed`` with ``missed_at``, never opened, never spoken."""
    rec = {**(flow_rec or {}), "missed_at": item["at"]}
    return _said(item, **_common(item), device=item.get("device"), played_s=0.0,
                 cut=True, cut_at_s=0.0, text_played_est="", reason="missed",
                 detail=why or "its spot cannot land", missed_at=item["at"], flow=rec)


def play_one(item: dict, d: Path, synth: Optional[Synth] = None, prefetched: bool = False,
             beds: "Optional[_bed.Beds]" = None, on_poll: Optional[Callable[[], object]] = None,
             unheld: bool = False, locate_done: Optional[Callable[[], None]] = None,
             placed: Optional[Placed] = None,
             on_flowing: Optional[Callable[..., None]] = None,
             on_cut: Optional[Callable[[], None]] = None) -> dict:
    """Play one queued utterance; return its ``said`` record.

    ``synth`` is its synthesis if already started; ``prefetched`` says it was
    started while the previous utterance played (logged on ``saying``).
    ``beds`` hears the line's first frame: every bed weighs its dip now.
    ``on_poll`` runs every 100 ms while the line plays and is not being cut
    (``serve`` starts files for idle devices there); it never
    runs inside ``open_output`` or the final ``drain``, and its failure never
    stops the line.
    ``unheld``: its sender asked for no hold (``mouth say --hold none``), so it is
    never held for a downbeat of the music either (:mod:`mouth.flow`).
    ``locate_done`` is called once the line's stress is found, or it is known that it
    will not be asked (no flow): serve's locate thread waits for it (the turn goes first).
    ``placed``: this line, already placed on its bar while the line before played
    (:class:`Placed`). Adopted when it still fits (the same line, unchanged, its lane
    good on the same music); else cut, and the line goes as before. ``on_flowing(out,
    music)`` is told the line's sealed lane once it has one, so the next line can be
    placed after it. ``on_cut`` runs when the line is cut, before its lane is: serve
    cuts the placed line there when the stop reaches it too.
    """
    text, speed = item["text"], item.get("speed")
    if synth is None:
        try:
            synth = Synth(item)
        except Exception as e:  # noqa: BLE001 - a bad voice must still close the utterance
            return said_unplayed(item, "error", detail=str(e)[:300])
    backend = synth.backend
    adopted = None   # judged on the line as queued, before the backend it ran is written in
    if placed is not None:
        if placed.fits(item) and placed.synth is synth:
            adopted = placed
        else:
            placed.cut()   # amended, late, or the music changed: the line goes as before
    if backend.name != item.get("backend"):  # log what ran; keep what was asked (auto)
        item = {**item, "backend": backend.name, "backend_asked": item.get("backend")}
    # flow (mouth.flow): music with a beat map plays on this device, so the line's
    # stress waits for a downbeat. Its output opens once the render is whole.
    music, flow_rec = None, None
    try:
        if adopted is not None:
            music = adopted.music   # its own music: music_for refuses while a line is on the mixer
        else:
            music = _flow.music_for(item, beds, d, unheld=unheld)
    except _flow.Skip as e:
        flow_rec = {"hold": "none", "why": str(e)}
    except Exception as e:  # noqa: BLE001 - flow never loses a line: it is spoken as today
        flow_rec = {"hold": "none", "why": f"{type(e).__name__}: {e}"[:200]}
    if music is not None and backend.name not in ("kokoro", "clone"):
        music, flow_rec = None, {"hold": "none", "why": f"the {backend.name} backend cannot "
                                 "flow: only Kokoro and clone voices can"}
    if (music is None or adopted is not None) and locate_done is not None:
        locate_done()   # no locate for this line: the locate thread may go on
    if music is not None and synth.text != _flow.voice_text(text):
        # a synth told other words than the line's own, stars stripped, renders them again
        # before it flows; a Synth made from the line already has them (no second render)
        try:
            synth = synth.again(_flow.voice_text(text))
        except Exception as e:  # noqa: BLE001 - a bad voice must still close the utterance
            return said_unplayed(item, "error", detail=str(e)[:300])
    out = None
    if music is None and item.get("at"):
        # mouth say --at with no flow at its turn (no music, no beat map): never at once
        synth.cancel()
        return _said_missed(item, (flow_rec or {}).get("why") or "no music on its device",
                            flow_rec)
    if music is None:
        try:
            out = _output.open_output(item["device"], backend.sample_rate, item.get("pan"),
                                      meta={"text": text, "who": item.get("agent")})
        except Exception as e:  # noqa: BLE001 - absent, or PortAudio refusing to open it
            synth.cancel()
            return said_not_opened(item, e)

    sr = backend.sample_rate
    step = int(sr * _backends.BLOCK_S)
    written = 0
    reason, detail = "done", None
    started = False
    gain = _gain(item)   # applied where the samples are written: every output, one place
    # the voice's own gain and limiter, before the volume: read once a line
    if adopted is not None:   # shaped already, when it was placed: the same level, one record
        lev, level_rec = adopted.lev, adopted.level_rec
    else:
        lev, level_rec = _level.for_line(item, backend.name, sr, d=d, log=_log)   # no ffmpeg: one warn row, once

    first_frame_t = None
    # a flow line's lane is its device mixer's: that mixer's name until it opens
    barge_here = _hold.barge_device(getattr(out, "name", music.mix.name if music is not None
                                            else item["device"]), d=d)
    barge_who = _hold.barge_in(item["device"])   # read once a line: a change applies to the next
    # the ONE barge policy: N, the duck and the ignore list, each from its
    # layer (the line's own, the mouth barge override, the user's setting, the default);
    # likewise read once a line, the override from this mouth dir
    if "barge_words" in item:   # a harder-to-cut flag from a seat without barge_permit is dropped
        from . import permit as _permit

        _permit.gate_line(item, _hold.barge_policy(item["device"], item=None, d=d)["words"])
    policy = _hold.barge_policy(item["device"], item=item, d=d)
    barge_need = _hold.need_of(policy)   # math.inf: --no-barge (a stop ask still cuts)
    barge_ignore = policy["ignore"]   # the record names it as it always has
    blog = BargeLog(item["utt"], "setting" if policy["ignore_from"] == "user" else "default")
    barge_trace: list = []
    call_name = getattr(out, "name", item["device"])
    on_call = _hold.is_call(call_name)
    call_echoes = _hold.call_echoes(call_name)   # our words came back over one of its last lines
    own_back: set = set()   # and over this one, as of the last poll
    counted = [[]]   # the user's words counted toward the cut, as of the last poll that weighed any
    cut_named: dict = {}   # the CUT_KEYS of the barge-in stop that cut it
    bduck: "Optional[_onset.BargeDuck]" = None   # dips the line at the user's voice onset
    nq = _box.Queue(d)
    next_look = [0.0]

    def check_stop() -> None:
        nonlocal reason
        due = time.monotonic() >= next_look[0]
        if due:
            next_look[0] = time.monotonic() + 0.1
            why = None if (d / "stop").exists() else _cut_by_mail(nq, item)
            if why:
                _write_stop(d, {"t": time.time(), "reason": why, "flush": False, "utt": item["utt"]})
        if first_frame_t is None and _superseded(nq, item):
            # amended before it was heard: it is closed unspoken, and the
            # amend, which carries its utt, plays next in its place
            reason = "amended"
            raise _Cut
        if first_frame_t is not None and barge_here:
            est = max(synth.frames / sr, len(text) / 15.0 / (speed or 1.0))
            # a line handed whole has written its end at once: where it is, is what played
            at = out.frames_played if getattr(out, "sealed", False) else written
            words = _hold.barge(first_frame_t, _hold.near(text, at / sr, est),
                                sources=_hold.barge_sources_for(item["device"]),
                                words=barge_need, who=barge_who, ignore=barge_ignore,
                                trace=barge_trace, **({"said": _hold.spoken(text, at / sr, est), "echoes": call_echoes,
                                                       "own": own_back} if on_call else {}))
            if barge_trace:   # every partial since the first frame, re-weighed: the whole count
                counted[0] = list(dict.fromkeys(w for e in barge_trace for w in e.get("counted") or ()))
            try:
                blog.emit(barge_trace)   # before the stop: the cut record precedes it
            except Exception:  # noqa: BLE001 - a record that cannot be written never changes the line
                pass
            if words is not None:
                # The user's words cut the line, and every line queued before them
                # (stale now); an opener queued after them survives.
                # the stop names the words that cut it, for this line and each it flushes
                # ``t`` stays the partial's ARRIVAL: a line queued
                # before the system KNEW the user's words could not have answered them. `barge`
                # counts only fresh partials, so arrival is within BARGE_FRESH_S of audio.
                _write_stop(d, {"t": _hold._ts(words) or time.time(), "reason": "barge-in",
                                "flush": True, "heard": str(words.get("text") or "")[:120],
                                **_cut_fields(barge_trace, policy)})
        stop = _read_stop(d)
        if stop:
            # A stop aimed at one line (retract, --now) cuts only that line;
            # a general stop cuts every line requested at or before it.
            hit = stop["utt"] == item["utt"] if stop.get("utt") else stop.get("t", 0) >= item["requested_t"]
            if hit:
                reason = stop.get("reason") or "stop"
                cut_named.update(_stop_cut_fields(stop))
                raise _Cut
        if due and on_poll is not None:
            try:
                on_poll()
            except Exception:  # noqa: BLE001 - a file that cannot start never stops the line
                pass

    lead, lead_from = _voices.lead_setting(item=item, d=d)   # a clone's 3 s, else 0, unless asked
    held = None   # wall seconds the lead held the first frame (saying.held_s)

    def begin() -> None:
        """The line's first frame reaches the output: the log, the duck and the barge
        watch start here (a flow line's when the music reaches its frame). A line placed
        ahead may have begun before its turn: its first frame is then back-dated by the
        frames the mixer has taken (the frame clock), so the saying row and the barge
        count start where it did."""
        nonlocal first_frame_t, bduck, started
        if isinstance(out, _output.CallOut):
            out.on_wait = check_stop   # a stop still cuts a line whose call has stalled
        first_frame_t = time.time()
        early = None   # a placed line that began before its turn: when it did
        if adopted is not None and out.frames_played:
            first_frame_t -= out.frames_played / sr
            early = _iso(first_frame_t)
        _mark_heard(d, item, first_frame_t)   # amend refuses it from now
        _duck_on(None, d, line=item)   # a spoken line: the override and the host answer
        if barge_here:
            try:
                bduck = _onset.for_line(out, item["device"], policy=policy,
                                        words=lambda: counted[0])   # a capped duck's record
            except Exception:  # noqa: BLE001 - no duck is today's line, never a lost one
                bduck = None
        if beds is not None:
            beds.line_started()
        _saying(item, text, **_common(item), device=getattr(out, "name", item["device"]),
                speed=speed, gen_s=synth.gen_s, prefetched=prefetched or None,
                lead_s=lead or None, lead_from=lead_from if lead else None, held_s=held,
                pan_ignored=getattr(out, "pan_ignored", None), level=level_rec, flow=flow_rec,
                first_frame_ts=early)
        started = True

    def shape(sub):
        """The voice's own level, then the line's volume: every output, one place."""
        if lev is not None:
            sub = lev.apply(sub)
        return sub if gain is None else (sub * gain).astype(sub.dtype, copy=False)

    try:
        fell = None   # a placed line whose lane never began: why it went the ordinary way
        if adopted is not None:
            # placed on its bar while the line before played: wait for its frame (stops
            # still cut it), then watch it, as a line handed whole is watched
            t_turn = time.monotonic()
            out, pre = adopted.lane, 0
            while out.held and not out.closed:
                if music.mix.error is not None or time.monotonic() > out.hold_until:
                    out.late = out.late or "the mixer never reached its frame"
                    break
                check_stop()
                time.sleep(0.005)
            if out.late is not None or out.closed or music.mix.error is not None:
                # it never began (the song ended, the lane was cut, the mixer failed): flow
                # never loses a line. Cut it, and the line goes as an unplaced line goes:
                # the next bar if the music is still there, its own output if not.
                why = out.late or ("the mixer failed" if music.mix.error is not None
                                   else "its lane was cut")
                fell = {"placed": "ahead", "unplaced": str(why)[:160]}
                out.abort()
                adopted, out, flow_rec = None, None, None
                # a fresh leveller: the placed one already ran over the placed blocks, and it
                # carries its rider's gain and its limited count from block to block
                lev, level_rec = _level.for_line(item, backend.name, sr, d=d, log=_log)
                try:
                    music = _flow.music_for(item, beds, d, unheld=unheld)
                except _flow.Skip as e:
                    music, flow_rec = None, {"hold": "none", "why": str(e)}
                except Exception as e:  # noqa: BLE001 - flow never loses a line
                    music, flow_rec = None, {"hold": "none", "why": f"{type(e).__name__}: {e}"[:200]}
                if music is None:
                    flow_rec = {**(flow_rec or {"hold": "none", "why": "the music ended"}), **fell}
                    if item.get("at"):   # mouth say --at: its spot cannot land, never at once
                        synth.cancel()
                        return _said_missed(item, flow_rec.get("why"), flow_rec)
                    out = _output.open_output(item["device"], sr, item.get("pan"),
                                              meta={"text": text, "who": item.get("agent")})
        if adopted is not None:
            begun_before = out.frames_played / sr
            flow_rec = {**adopted.rec,
                        "waited_s": 0.0 if begun_before else round(time.monotonic() - t_turn, 3)}
            if begun_before:   # it sounded this long before the player turned to it
                flow_rec["adopted_after_s"] = round(begun_before, 3)
            begin()
            if on_flowing is not None:
                on_flowing(out, music)
            written = out.frames_queued
            left = (out.frames_queued - out.frames_played) / sr
            watch_until = time.monotonic() + left + out.lost_after_s
            while (out.frames_played < out.frames_queued and not out.closed
                   and out.mixer.error is None and time.monotonic() < watch_until):
                check_stop()
                time.sleep(_backends.BLOCK_S)
            out.drain()
        elif music is not None:
            # flow: the whole render first (the beat goes on a moment found in the
            # audio); stops still cut it while it renders and while it is held
            # (also a placed line whose lane never began: ``fell`` names that)
            while not synth.wait_for(sys.maxsize):
                check_stop()
            check_stop()
            if synth.error is not None:
                raise synth.error
            y = (np.concatenate(synth.snapshot()) if synth.frames
                 else np.zeros(0, dtype=np.float32))
            subs = [shape(y[i:i + step]) for i in range(0, len(y), step)]
            out, flow_rec, pre = _flow_place(item, music, y, sr, subs, synth.voice, check_stop,
                                             beds, backend=backend.name, render=synth,
                                             locate_done=locate_done)
            if fell:
                flow_rec = {**flow_rec, **fell}
            if item.get("at") and (out is None or not isinstance(out, _output.MixLane)):
                # mouth say --at: its spot passed while it rendered or waited its turn, or
                # it cannot land (the music ended or changed): never spoken at once
                if out is not None:
                    _abort(out)
                    out = None
                return _said_missed(item, flow_rec.get("why"), flow_rec)
            if out is None:   # spoken at once: flow_rec says why
                try:
                    out = _output.open_output(item["device"], sr, item.get("pan"),
                                              meta={"text": text, "who": item.get("agent")})
                except Exception as e:  # noqa: BLE001 - absent, or PortAudio refusing to open it
                    return said_not_opened(item, e)
            begin()
            if getattr(out, "sealed", False) and on_flowing is not None:
                # begun, so never placed again on a later bar: the next line may follow it
                on_flowing(out, music)
            written = sum(len(x) for x in subs[:pre])
            if getattr(out, "sealed", False):
                # handed whole: nothing to feed, so watch it play out (a stop, a barge-in),
                # then drain. drain raises if the mixer fails or the lane is cut meanwhile.
                left = (out.frames_queued - out.frames_played) / sr
                watch_until = time.monotonic() + left + out.lost_after_s
                while (out.frames_played < out.frames_queued and not out.closed
                       and out.mixer.error is None and time.monotonic() < watch_until):
                    check_stop()
                    time.sleep(_backends.BLOCK_S)   # as often as the fed loop looked: once a block
            for sub in subs[pre:]:
                check_stop()
                out.write(sub)
                written += len(sub)
            out.drain()
        if music is None and lead > 0:
            # a clone renders barely faster than it plays, so a line
            # asked to hold waits for ``lead`` seconds of audio (or the whole
            # line, if shorter): a stall or a slow stretch then eats into the
            # lead, not into the line. Stops still cut it while it holds.
            hold_t0 = time.monotonic()
            need = int(round(lead * sr))
            while not synth.wait_for(need):
                check_stop()
            check_stop()
            first = synth.t_first if synth.t_first is not None else hold_t0
            held = round(max(0.0, time.monotonic() - max(hold_t0, first)), 3)
        for block in (synth.blocks() if music is None else ()):
            if block is None:
                check_stop()
                continue
            for i in range(0, len(block), step):
                check_stop()
                if not started:
                    begin()
                sub = shape(block[i:i + step])
                out.write(sub)
                written += len(sub)
        if music is None:
            out.drain()
    except _Cut:
        synth.cancel()
        if on_cut is not None:   # first: a stop that cuts this line must not hand the
            try:                 # mixer to the line placed after it
                on_cut()
            except Exception:  # noqa: BLE001 - the line is cut whatever
                pass
        _abort(out)
    except Exception as e:  # noqa: BLE001
        synth.cancel()
        try:
            _abort(out)
        except Exception:  # noqa: BLE001
            pass
        name = type(e).__name__
        lost = isinstance(e, _output.DeviceLost) or "PortAudio" in name
        reason = "device-lost" if lost else "error"
        detail = f"{name}: {e}"[:300]
    finally:
        if bduck is not None:   # after the drain or the abort: a bed on the device comes back
            bduck.stop()

    cut = reason != "done"
    if on_call and first_frame_t is not None:   # the call remembers whether it came back
        _hold.echo_line(call_name, len(own_back))
    if bduck is not None:   # its duck record, after stop(): the counters are final
        try:
            _log_duck(item, out, bduck, reason)
        except Exception:  # noqa: BLE001 - a record that cannot be written never changes the line
            pass
    played = getattr(out, "frames_played", written) / sr
    if cut:
        played = max(0.0, played - getattr(out, "latency", 0.0))
    dur = synth.frames / sr if synth.finished else None
    est_dur = dur or max(synth.frames / sr, len(text) / 15.0 / (speed or 1.0))
    # The mouth keeps what it says (audio.py): the whole line, once its
    # synthesis finished, even if the playback was cut.
    kept = _audio.keep(item, synth.snapshot(), sr, backend.name) if synth.finished else None
    if kept:
        _level.after_kept(item, backend.name, level_rec, d=d)   # an unmeasured voice: measure it now
    if lev is not None and level_rec is not None:
        level_rec = {**level_rec, "limited": lev.limited}
    return _said(
        item, **_common(item), device=getattr(out, "name", item["device"]),
        audio=str(kept) if kept else None,
        played_s=round(played, 3), dur_s=round(dur, 3) if dur is not None else None,
        cut=cut, cut_at_s=round(played, 3) if cut else None,
        text_played_est=text if not cut else text_at(text, played / est_dur if est_dur else 0.0),
        underrun_s=round(getattr(out, "underrun_frames", 0) / sr, 3),
        underruns=getattr(out, "underruns", 0),
        # the device's own gaps (its callback ran late), beside the underruns
        device_gaps=getattr(out, "device_gaps", 0),
        device_gap_s=round(getattr(out, "device_gap_s", 0.0), 3),
        device_gap_max_s=round(getattr(out, "device_gap_max_s", 0.0), 3),
        reason=reason, detail=detail,
        # mixed over a bed: the music it played over; None is dropped
        over=out.over if isinstance(out, _output.MixLane) else None,
        # music played on its device: the bar its stress landed on, or why it was
        # spoken at once (mouth.flow); None (no music) is dropped
        flow=flow_rec,
        level=level_rec,   # the voice's levelling; None (a file, silence) is dropped
        **(cut_named if reason == "barge-in" else {}))   # the words that cut it


def _next(d: Path, q: "_box.Queue", beds: "Optional[_bed.Beds]" = None) -> tuple[Optional[dict], bool]:
    """The first line that may play now, and whether any line is held back.

    A held line (hold.py) keeps its place and is skipped while the user talks; a
    line past its expiry is filed P with ``said reason=expired``, and a held
    line queued before the user's turn began is filed P with ``reason=stale`` (kept,
    never spoken). Lines with neither just play.

    Each line is judged by a look of its own, and the user's turn can end between two
    looks: the first held line was told to wait, the next to play, and they were heard
    out of order. So before a line is handed back, those told to wait ahead of it are
    asked again (:func:`_freed`); if one may play now, nothing is, and the next pass
    starts from the front.

    A file whose device has a live bed (bed.py) keeps its place
    the same way and is skipped (``held``): a second file waits for its
    device's bed. Lines and files for other devices behind it still
    play. A line to a bed's device plays at once, duck on or off:
    ``open_output`` mixes it over the bed.

    A play waiting for its file's split (``split_wait``, :mod:`mouth.splitwait`) keeps
    its place and is skipped (``held``) while the split runs, and so is every later
    FILE for its device, so plays keep their order. Lines are not held by it.

    Before it hands back a line, every eligible file queued behind it starts
    its bed (:func:`_leapfrog`): a file for an idle device never waits
    behind lines for another.
    """
    held = False
    waited: list = []         # the lines this pass told to wait for the user
    split_held: set = set()   # the device keys a waiting play holds files on
    playing = _read_playing(d)
    for x in q.lines(act=True, playing=[playing, *beds.items()] if beds and beds.any() else playing):
        if x.get("hold") or x.get("expires_t") is not None:
            verdict = _held_verdict(x, beds, d)
            if verdict in ("expire", "stale"):
                if q.drop_line(x, "P"):
                    item = _box.public(x)
                    _done(d, item, said_unplayed(item, "expired" if verdict == "expire" else "stale",
                                                 detail=getattr(verdict, "detail", None)))
                continue
            if verdict != "play":
                held = True
                waited.append(x)
                continue
        if waited and _freed(waited, beds, d):
            return None, True
        if _bed.is_file(x):
            if _splitwait.waiting(x, d):
                split_held.add(_bed.device_key(x.get("device")))
                held = True
                continue
            if split_held and _bed.device_key(x.get("device")) in split_held:
                held = True          # behind a play that waits for its split
                continue
        bed = beds.on(x) if beds else None
        if bed is None:
            if not _bed.is_file(x):
                _leapfrog(d, q, beds, x)   # files for idle devices first
            return x, held
        if not _bed.is_file(x):
            if bed.ready.is_set():   # its mixer is open: open_output mixes the line in
                _leapfrog(d, q, beds, x)
                return x, held
            held = True              # milliseconds: never a second output beside it
            continue
        held = True
    return None, held


def _freed(waited: list, beds: "Optional[_bed.Beds]", d: Optional[Path]) -> bool:
    """May a line that was told to wait play now? The user's turn ended since."""
    return any(_held_verdict(x, beds, d) == "play" for x in waited)


def _held_verdict(x: dict, beds: "Optional[_bed.Beds]", d: Optional[Path]) -> str:
    """``hold.check``'s verdict for a queued line, with ``mouth flow on``: a line held for
    the end of the user's turn does not wait when mapped music plays on its device
    (``flow.would_flow``, the line's own no-hold aside). Expire and stale stand."""
    verdict = _hold.check(x)
    if verdict == "wait" and x.get("hold") == "turn-end" and _flowswitch.on_for(d or mouth_dir(), x.get("device"))[0]:
        try:
            if _flow.would_flow(_box.public(x), beds, d):
                return "play"
        except Exception:  # noqa: BLE001 - a line that cannot be judged holds, as before
            pass
    return verdict


def _playable(x: dict, beds: "Optional[_bed.Beds]", d: Optional[Path] = None) -> bool:
    """``_next``'s own test, read-only: would it hand ``x`` out now? Not a line
    held for the user's turn (or past its moment: ``_next`` files that one), not a play
    waiting for its file's split (:mod:`mouth.splitwait`), and not one
    waiting on its device's bed (a file, or a line whose bed's mixer is not
    open yet). Nothing is filed here."""
    if (x.get("hold") or x.get("expires_t") is not None) and _held_verdict(x, beds, d) != "play":
        return False
    if _bed.is_file(x) and _splitwait.waiting(x, d):
        return False
    bed = beds.on(x) if beds else None
    if bed is None:
        return True
    return bool(not _bed.is_file(x) and bed.ready.is_set())


def _leapfrog(d: Path, q: "_box.Queue", beds: "Optional[_bed.Beds]", playing: Optional[dict]) -> list:
    """Start a bed for every ELIGIBLE queued file, in playlist order: no device
    waits on another.
    The queue is one playlist across all devices, so without this a
    laptop Tink queued behind call lines waits for every one of them.

    ``playing`` is the line playing now (``play_one``'s poll), or the one
    ``_next`` is about to hand back. A file is eligible when its device

    1. has no live bed (one bed per device: a second file waits);
    2. is not ``playing``'s device (a line that has opened its own output takes
       no mixer mid-line); and
    3. has no PLAYABLE line queued ahead of it (:func:`_playable`, ``_next``'s
       own test): same-device order is kept, and a held line keeps its place
       and is skipped, as ``_next`` skips it; and
    4. is not waiting for its split, nor queued behind a file for its device that is
       (:mod:`mouth.splitwait`): plays keep their order.

    A file that is itself held (or past its moment) is left to ``_next``. Its
    ``saying`` carries ``leapfrog: true`` when it jumped a playable line queued
    ahead of it. Returns the beds started."""
    if beds is None:
        return []
    queued = q.lines()    # read-only: the player's own _next acts (files, drops)
    if not any(_bed.is_file(x) for x in queued):
        # the common case, every 100 ms on the line's write path: nothing to
        # start, so no device look-up (a "call"/"default" key can probe)
        return []
    busy = {_bed.device_key(playing.get("device"))} if playing else set()
    jumped = False
    out = []
    for x in queued:
        key = _bed.device_key(x.get("device"))
        if not _bed.is_file(x):
            if _playable(x, beds, d):
                busy.add(key)
                jumped = True
            continue
        if (x.get("hold") or x.get("expires_t") is not None) and _hold.check(x) != "play":
            continue
        if _splitwait.waiting(x, d):
            busy.add(key)    # it keeps its place, and later files for its device wait too
            continue
        if key in busy or beds.on(x) is not None:
            busy.add(key)
            continue
        item = _bed_item(x, d)
        q.ack(x)            # a mail from outside: its queued root, as _next's act gives it
        taken = q.take(x)
        if taken is None:   # retracted or taken meanwhile
            continue
        out.append(beds.start(item, taken, leapfrog=jumped))
        busy.add(key)
    return out


def _bed_item(x: dict, d: Path) -> dict:
    """A queued file as its bed takes it: its level and duck filled in
    (``voices.fill_item``), and its instrumental in its place when the setting is
    on and its sidecar has one (``instrumental.swap``). ``_raw`` is the box's
    local-drop mark: a mail from outside plays only an instrumental in the sounds
    directory. A ``--stem`` line has its stems found first (``stems.resolve``), and is
    never swapped. A play that waited for its split carries what the split came to
    (``splitwait.settle``)."""
    local = bool(x.get("_raw"))
    item = _stems.resolve(_voices.fill_item(_box.public(x), d), local=local, d=d)
    return _splitwait.settle(_instrumental.swap(item, local=local, d=d), x, d)


def _read_playing(d: Path) -> Optional[dict]:
    try:
        return json.loads((d / "playing.json").read_text())
    except (FileNotFoundError, ValueError):
        return None


def _flags(rec: dict) -> str:
    """S if any of it was heard; P if it passed its moment; else T."""
    if (rec.get("played_s") or 0) > 0:
        return "S"
    return "P" if rec.get("reason") in ("expired", "stale") else "T"


#: ``resume_why`` for a replay cut again: the once-only rule, in the notice's words.
NEVER_TWICE = "a replay is never replayed"
#: ``resume_why`` for a say-again replay the user's words cut: the user heard it again,
#: and a cut one stays cut. Asked BEFORE the played-file check, which its ``file`` would
#: otherwise answer first as "it is a played file".
AGAIN_NOT_RESUMED = "a say-again replay is not resumed"
#: How much of the cut line's text its replay carries, for the replay's notices.
RESUME_TEXT_MAX = 200


def _plan(item: dict, rec: dict) -> dict:
    """The replay decision for a line the user's words cut, made ONCE, before its notice:
    ``_said`` writes it on the said row and the notice is written from
    it, so the words cannot disagree with the act; ``_resume`` then acts on it and
    never decides again. ``{"resume": "will", "resume_utt": <the replay's utt,
    minted now>, "resume_s": s}`` or ``{"resume": "won't", "resume_why": why}``.
    Never raises: a decision that cannot be made is a ``won't``."""
    try:
        if _hold.resume_s() <= 0:
            return {"resume": "won't", "resume_why": "replay is off (resume_s is 0)"}
        if item.get("again_of"):
            return {"resume": "won't", "resume_why": AGAIN_NOT_RESUMED}
        if item.get("backend") == "file" or item.get("file"):
            return {"resume": "won't", "resume_why": "it is a played file"}
        if item.get("resume_of"):
            # once: a resumed line the user cuts again is dropped, never resumed again
            # (else one long sentence restarts from its start after each of the user's
            # cuts)
            return {"resume": "won't", "resume_why": NEVER_TWICE}
        since = time.time() - float(rec.get("played_s") or 0) - 0.5     # the line's first frame
        if _hold.asked_for_quiet(since, str(item.get("text") or ""),
                                 sources=_hold.barge_sources_for(item.get("device"))):
            # the user asked for quiet, not a pause: the cut stands
            return {"resume": "won't", "resume_why": _hold.QUIET}
        if not _hold.rest_of(str(item.get("text") or ""), rec.get("text_played_est") or ""):
            return {"resume": "won't", "resume_why": "nothing of it was left unsaid"}
        import uuid

        return {"resume": "will", "resume_utt": uuid.uuid4().hex[:12], "resume_s": _hold.resume_s()}
    except Exception as e:  # noqa: BLE001 - a decision must never stop the player
        return {"resume": "won't", "resume_why": f"the mouth could not decide ({type(e).__name__})"}


def _resume(d: Path, item: dict, rec: dict) -> None:
    """The fast follow: a line the user's words cut is
    queued again from the start of the sentence it was cut in, HELD for the
    end of the user's turn and expiring in resume_s(). A short turn then hears it
    with no agent round trip; its agent may amend or retract it meanwhile
    (``resume_of`` names the cut line).

    It ACTS on the decision ``_said`` wrote on the row (:func:`_plan`),
    under the utt the notice named; a row with no decision (``rec`` not from
    ``_said``) is decided here, once."""
    plan = rec if rec.get("resume") else _plan(item, rec)
    if plan.get("resume") != "will":
        return   # once only: a replay's plan is always won't (NEVER_TWICE)
    rest = _hold.rest_of(item["text"], rec.get("text_played_est") or "")
    from . import say

    # the level it was cut at comes back with it. Given, say() reads
    # no cascade, so the player runs no `session settings` (under ITS session) here.
    level = _voices._pct(item.get("volume"))
    carry = {"volume_from": item.get("volume_from") or "flag"} if level is not None else {}
    try:
        say(rest, voice=item.get("voice"), speed=item.get("speed"),
            backend=item.get("backend_asked") or item.get("backend"), device=item.get("device"),
            pan=item.get("pan"), log_dir=Path(item["log_dir"]) if item.get("log_dir") else None,
            d=d, spawn=False, hold="turn-end", expires_s=plan.get("resume_s") or _hold.resume_s(),
            volume=level,
            # an alert line's rest is an alert line too: the host's own, never a seat's
            alert=item.get("alert") is True,
            extra={"agent": item.get("agent"), "session": item.get("session"),
                   # its rest is From the line's own sender, never the player's env
                   "mail_from": item.get("mail_from"),
                   # the utt its notice named, and the cut line it names back
                   "utt": plan["resume_utt"], "resume_of": item["utt"],
                   "resume_text": str(item.get("text") or "")[:RESUME_TEXT_MAX], **carry,
                   # how much of it played: hold's echo test reads the user's turn against
                   # only what the mic could have heard (hold._heard_window)
                   **({"resume_played": str(rec.get("text_played_est") or ""),
                       "resume_played_s": rec["played_s"]}
                      if rec.get("played_s") is not None else {}),
                   # its own barge count (--barge-words/--no-barge), and its device's rung
                   **{k: item[k] for k in ("barge_words", "barge_words_from", "device_from")
                      if k in item},
                   # its levelling as its caller answered it; else the host's, at take
                   **{k: item[k] for k in ("normalize", "normalize_from", "normalize_lufs",
                                           "normalize_lufs_from") if k in item},
                   # a reply's rest stays in its thread: no second lookup
                   **{k: item[k] for k in _box.REPLY if item.get(k)}})
    except (ValueError, OSError) as e:  # a resume must never stall the player
        print(json.dumps({"resume_failed": item["utt"], "error": str(e)[:200]}), flush=True)
        # its notice said WILL: the second notice says it was dropped
        from . import notice

        notice.dropped({**item, "utt": plan["resume_utt"], "text": rest, "wait": False,
                        "resume_of": item["utt"], "resume_text": str(item.get("text") or "")},
                       {"reason": "resume-failed", "cut": True, "played_s": 0.0,
                        "detail": str(e)[:200]})


def _write_stop(d: Path, rec: dict) -> None:
    """The player's own stop (barge-in): the same file `mouth stop` writes.

    The part file is per THREAD: a bed's barge test and a line's over it can
    write at the same moment, and a shared name loses one rename."""
    part = d / f".stop.player.{os.getpid()}.{threading.get_ident()}.part"
    part.write_text(json.dumps(rec))
    part.rename(d / "stop")


def _handle_stop(d: Path, q: "Optional[_box.Queue]" = None, beds: "Optional[_bed.Beds]" = None) -> None:
    """After a cut or while idle: flush what the stop covers, then retire it.

    Every live bed hears the stop BEFORE it is unlinked (``mouth stop`` stops
    the music too); a bed's own poll also reads it meanwhile."""
    stop = _read_stop(d)
    if not stop:
        return
    if beds is not None:
        beds.on_stop(stop)
    if stop.get("flush", True) and not stop.get("utt"):
        q = q or _box.Queue(d)
        barge = stop.get("reason") == "barge-in"
        for x in q.lines():
            if x.get("requested_t", 0) > stop.get("t", 0):
                continue
            if barge and _is_music(x):
                continue   # music, not stale words: the user's words never drop it
            if q.drop_line(x, "T"):
                item = _box.public(x)
                _done(d, item, said_unplayed(item, stop.get("reason") or "stop",
                                             cut_named=_stop_cut_fields(stop)))   # the words that cut it
    (d / "stop").unlink(missing_ok=True)


def _is_music(x: dict) -> bool:
    """A queued played file: a barge-in flush spares it, duck on or off
    (every played file, not only a duck-on one)."""
    return _bed.is_file(_box.public(x))


def _done(d: Path, item: dict, rec: dict) -> None:
    if item.get("wait"):
        p = d / "done" / f"{item['utt']}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec))
        tmp.rename(p)


#: The said detail of a line recovered from a dead player.
LOST_DETAIL = ("the player stopped before it filed this line (crash, kill or reboot); "
               "how much was heard is unknown")
#: A ``done/<utt>.wait`` older than this and held by no one is a killed waiter's:
#: ``mouth.say``'s default wait timeout.
STALE_WAIT_S = 300.0


def recover(d: Path, q: "_box.Queue") -> int:
    """Lines a dead player took (``cur/NAME:2,``, never filed): each filed T and
    said ``lost``. Returns how many.

    ``Queue.lines`` calls it once per Queue, on the first ``act=True``, which
    only the lock holder makes, before it takes anything: so every unflagged
    line in ``cur/`` is a dead player's, and ``playing.json`` is stale. A live
    waiter gets its done file; a young line's sender is mailed (``notice``
    decides by age). ``bed.json`` is the bed's and is left alone. Each file
    is handled in its own ``try``: recovery never raises."""
    n = 0
    try:
        names = sorted(os.listdir(q.bx / "cur"))
    except OSError:
        names = []
    for name in names:
        if not name.endswith(":2,"):
            continue
        path = q.bx / "cur" / name
        try:
            try:
                x = _box.read(path, d)
            except Exception as e:  # noqa: BLE001 - X-Mouth-Requested: nan raises today
                if _box.file_to(path, "T"):
                    print(json.dumps({"recover_failed": name, "error": f"{type(e).__name__}: {e}"[:200]}),
                          flush=True)
                continue
            if x is None or _box.file_to(path, "T") is None:
                continue
            item = _box.public(x)
            _done(d, item, said_unplayed(item, "lost", detail=LOST_DETAIL))
            n += 1
        except Exception as e:  # noqa: BLE001 - recovery must never stop the player
            print(json.dumps({"recover_failed": name, "error": f"{type(e).__name__}: {e}"[:200]}), flush=True)
    try:
        (d / "playing.json").unlink(missing_ok=True)
    except OSError:
        pass
    _sweep_waits(d)
    return n


def _sweep_waits(d: Path) -> None:
    """Unlink ``done/*.wait`` files left by killed waiters: older than
    ``STALE_WAIT_S`` AND not locked. A held one is a live waiter's, whatever its age."""
    import stat  # here: the module's top-level imports stay as they are

    try:
        names = os.listdir(d / "done")
    except OSError:
        return
    cutoff = time.time() - STALE_WAIT_S
    for name in names:
        if not name.endswith(".wait"):
            continue
        p = d / "done" / name
        try:
            fd = os.open(str(p), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_mtime > cutoff:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                continue  # held: a waiter is live
            p.unlink(missing_ok=True)
        except OSError:
            pass
        finally:
            os.close(fd)


_warned = False


def _warn_retired() -> None:
    """Once per process, when it first holds the player lock: a ``kind: warn``
    record on player.log for each barge warning (``hold.barge_warnings``:
    a $MOUTH_BARGE_WORDS that is not a count). It never stops the mouth."""
    global _warned
    if _warned:
        return
    _warned = True
    try:
        for rec in _hold.barge_warnings():
            _log(rec)
    except Exception:  # noqa: BLE001 - a warning never stops the player
        pass


def serve(d: Optional[Path] = None, idle_exit_s: Optional[float] = None, poll_s: float = 0.02) -> int:
    """Play the queue until it has been empty ``idle_exit_s``. 0 if another player holds the lock."""
    d = d or mouth_dir()
    d.mkdir(parents=True, exist_ok=True)
    q = _box.Queue(d)
    _box.ensure(q.bx)
    pq = _box.Queue(d)  # prefetch's own view (it runs on synth threads too)
    beds: Optional[_bed.Beds] = None   # made once this player holds the lock (below)
    if idle_exit_s is None:
        idle_exit_s = float(envnames.get("MOUTH_IDLE_S", "600"))
    while True:
        lock_fd = os.open(str(d / "player.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock_fd)
            return 0
        (d / "player.pid").write_text(str(os.getpid()))
        (d / "player.features").write_text("record\n")   # mouth record start asks this player for its remap
        _warn_retired()
        if beds is None:
            # played files, one per device, each on its own thread. Only
            # the lock holder may clear bed.json: a second serve that loses the race
            # must leave the live player's beds alone.
            beds = _bed.Beds(d)
        idle_since = time.monotonic()
        # renders ahead, utt -> Synth in queue order; the playing line's utt and its own
        # render; renders cancelled but not yet ended (the server is still busy with them)
        ahead: dict = {"renders": {}, "playing": None, "synth": None, "turn_owes": False,
                       "flowing": None, "placed": None}
        dying: list = []
        failed: set = set()   # renders that could not start: play_one reports them in turn
        guard = threading.Lock()
        # Every prefetch pass runs on ONE thread (below), woken by ask(): the playing
        # line's poll, a render's on_done, the turn and the held loop only ask. A pass
        # reads the queue and may build a Synth, whose backends.resolve can be a TCP
        # probe (0.3 s timeout): on the playing thread that was a hole in the line.
        # guard is held by that thread for a pass, and by this one at a turn and a flush.
        wake = threading.Event()
        quit_prefetch = threading.Event()

        def ask(_finished: Optional[Synth] = None) -> None:
            """Wake the prefetch thread for a pass. Never blocks: safe on the write path."""
            wake.set()

        def drop(utt: str) -> None:
            """Cancel the render ahead for ``utt`` (under ``guard``)."""
            s = ahead["renders"].pop(utt)
            s.cancel()
            dying.append(s)

        def prefetch() -> None:
            """One pass, on the prefetch thread: render queued lines ahead, in queue
            order, never the one playing nor a bed.

            One render at a time on the speech server: no render ahead starts while
            another runs, the playing line's own and a cancelled one still ending
            included; each render's ``on_done`` asks for the next pass. The next starts
            while the renders ahead hold under ``AHEAD_S`` of audio, and one line ahead
            always does. A render whose line has left the queue, or was amended, is
            cancelled. The exception is the turn: a line with no render ahead renders
            at once, and a render ahead still running is cancelled, not waited for, so
            for a block the server can have two (the playing line's latency wins)."""
            with guard:
                want: dict = {}
                unheld: dict = {}
                for x in pq.lines():
                    item = _box.public(x)
                    if item.get("utt") == ahead["playing"] or _bed.is_file(item):
                        continue   # a bed decodes its own file, ~2 s ahead
                    want.setdefault(item.get("utt"), item)
                    unheld.setdefault(item.get("utt"), bool(x.get("_unheld")))
                renders = ahead["renders"]
                for utt in list(renders):
                    if utt not in want or not _same_render(renders[utt], want[utt]):
                        drop(utt)
                ahead["renders"] = renders = {u: renders[u] for u in want if u in renders}
                dying[:] = [s for s in dying if not s.done]
                failed.intersection_update(k for k in list(failed) if k[0] in want)
                mine = ahead["synth"]
                if dying or (mine is not None and not mine.done) or any(
                        not s.done for s in renders.values()):
                    return
                held_s = sum(_ahead_s(s) for s in renders.values())
                for utt, item in want.items():
                    if utt in renders:
                        continue
                    if renders and held_s >= AHEAD_S:
                        return
                    key = (utt, *(item.get(k) for k in _SYNTH_KEYS))
                    if key in failed:
                        continue
                    try:
                        renders[utt] = Synth(item, on_done=ask)
                    except Exception:  # noqa: BLE001 - play_one reports it when its turn comes
                        failed.add(key)
                        continue
                    renders[utt].unheld = unheld.get(utt, False)
                    return

        def prefetcher() -> None:
            said: set = set()   # each distinct failure once: a stuck one cannot flood the log
            while not quit_prefetch.is_set():
                wake.wait()
                wake.clear()
                if quit_prefetch.is_set():
                    return
                try:
                    prefetch()
                except Exception as e:  # noqa: BLE001 - a pass that fails never stops the player
                    why = f"{type(e).__name__}: {e}"[:300]
                    if why not in said:
                        said.add(why)
                        print(json.dumps({"prefetch": "failed", "detail": why}), flush=True)
                try:
                    # every pass (100 ms, and on each line found and each line begun),
                    # never behind a locate: a clone's 1.8 s must not cost B its bar
                    check_placed()
                    place_some()
                except Exception as e:  # noqa: BLE001 - the turn still checks the line
                    why = f"{type(e).__name__}: {e}"[:300]
                    if why not in said:
                        said.add(why)
                        print(json.dumps({"place_ahead": "failed", "detail": why}), flush=True)
                lwake.set()   # a render may have finished: its stress can be found now

        # The stress of a finished render ahead is found on a thread of its own, beside
        # the prefetch thread: a locate takes up to 1.8 s (a clone), and must hold back
        # neither the next render nor the playing line. One at a time (_LOCATE_LOCK), in
        # queue order, and only for a line that would flow (flow.would_flow; a no is asked
        # again at most once a second). A render already claimed is skipped before that.
        # The turn goes first: from a line's turn with no answer kept until its placement
        # is decided (ahead["turn_owes"], cleared by locate_done) the thread starts none,
        # so a turn waits only on a locate already in flight.
        lwake = threading.Event()

        def to_locate() -> Optional[Synth]:
            if not _flow.stamps().ready():
                return None   # loading or not running: nothing asked, nothing warmed, no beat map read
            now = time.monotonic()
            with guard:
                if ahead["turn_owes"]:
                    return None   # a turn is finding its own line's stress: it goes first
                ready = [s for s in ahead["renders"].values()
                         if s.finished and s.located is None and s.no_until <= now
                         and s.backend.name in ("kokoro", "clone")]
            for s in ready:
                try:
                    # not music_for: its mixer takes no second line while the line before
                    # is on it, which is when this runs
                    flows = _flow.would_flow(s.item, beds, d, unheld=s.unheld)
                except Exception:  # noqa: BLE001 - play_one decides at the turn, and says why
                    flows = False
                if not flows:
                    s.no_until = time.monotonic() + 1.0   # a no is asked again at most once a second
                    continue
                with guard:   # the brake and the mark together: a turn cannot slip between
                    if ahead["turn_owes"]:
                        return None
                    if ahead["renders"].get(s.utt) is not s:
                        continue   # dropped meanwhile (amended, flushed)
                    if s.claim_locate(ahead=True)[1]:
                        return s
            return None

        def locate_done() -> None:
            """The playing line's placement is decided (or it never asks): the locate
            thread may start again. Called by play_one, and after it whatever happened."""
            with guard:
                if not ahead["turn_owes"]:
                    return
                ahead["turn_owes"] = False
            lwake.set()

        def locate_some() -> None:
            while not quit_prefetch.is_set():
                s = to_locate()
                if s is None:
                    return
                found = s.located
                found.find(s)
                ask()   # a line found: the prefetch pass may place it now
                if getattr(found.skip, "not_ready", False):
                    # the helper went away between the check and the ask: no answer about
                    # THIS render, so the turn (or a pass once it is ready) finds it again
                    s.unclaim(found)
                    return

        pq_place = _box.Queue(d)   # place_some's view (the prefetch thread, outside guard)
        pq_check = _box.Queue(d)   # the prefetch thread's, for check_placed (outside guard)

        def on_flowing(out, music) -> None:
            """play_one: the playing line has a sealed lane over ``music``: the next line
            may be placed after it."""
            with guard:
                ahead["flowing"] = (out, music, ahead["playing"])
            ask()

        def drop_placed() -> None:
            """Cut the placed next line (under guard)."""
            pl, ahead["placed"] = ahead["placed"], None
            if pl is not None:
                pl.cut()

        def stop_cuts_placed() -> None:
            """A stop that would cut the placed line at its turn (a general stop at or
            after it was asked, a barge-in's flush, one aimed at it) cuts its lane now,
            before its frame can come: after a stop, nothing new begins."""
            with guard:
                pl = ahead["placed"]
            if pl is None:
                return
            st = _read_stop(d)
            if st is None:
                return
            hit = st.get("utt") == pl.utt if st.get("utt") else \
                st.get("t", 0) >= float(pl.item.get("requested_t") or 0)
            if hit:
                with guard:
                    if ahead["placed"] is pl:
                        drop_placed()

        def check_placed() -> None:
            """Each pass: a placed line whose lane has not begun is cut when it may no longer
            play now (the user started talking: the hold), or left the queue, or changed."""
            with guard:
                pl = ahead["placed"]
            if pl is None or not pl.lane.held:
                return
            x = next((e for e in pq_check.lines() if e.get("utt") == pl.utt), None)
            now_item = _voices.fill_item(_box.public(x), d) if x is not None else None
            ok = now_item is not None and _same_render(pl.synth, now_item) \
                and _playable(x, beds, d) and pl.fits(now_item)
            if not ok:
                with guard:
                    if ahead["placed"] is pl:
                        drop_placed()

        def place_some() -> None:
            """Place the next line on its bar while the playing line sounds: when the
            playing line's lane is sealed and the mixer's line, and the line _next would
            hand out next is playable now, rendered, located ahead, and would flow over
            the same music on the same device. Never while a turn owes its locate."""
            with guard:
                fl = ahead["flowing"]
                if fl is None or ahead["placed"] is not None or ahead["turn_owes"]:
                    return
                lane, music, playing_utt = fl
            if not lane.sealed or music.mix.speech is not lane or lane.late is not None \
                    or lane.closed or music.mix.bed is not music.lane:
                return
            nxt = None
            for x in pq_place.lines():   # the line _next would hand out: the first playable
                if x.get("utt") != playing_utt and _playable(x, beds, d):
                    nxt = x
                    break
            if nxt is None:
                return
            item = _voices.fill_item(_box.public(nxt), d)
            if _bed.is_file(item) or _bed.device_key(item.get("device")) != \
                    _bed.device_key(music.mix.device):
                return
            with guard:
                s = ahead["renders"].get(item.get("utt"))
            if s is None or not s.finished or not _same_render(s, item):
                return
            found = s.located
            if found is None or not found.done.is_set() or found.loc is None \
                    or found.skip is not None or found.error is not None:
                return
            if not _flow.would_flow(item, beds, d, unheld=bool(nxt.get("_unheld"))):
                return
            shaped = _shape_for_place(item, s, d)   # the slow part, outside the lock
            # the re-check, the open, the hand-over and the store, all under guard: a turn
            # comes before (nothing placed) or after (adopted), never between. Lock order:
            # guard, then the mixer's own lock (speech_lane); nothing takes them the other way.
            with guard:
                if not (ahead["flowing"] is fl and ahead["placed"] is None
                        and not ahead["turn_owes"] and ahead["renders"].get(item.get("utt")) is s):
                    return
                pl = _place_after(item, s, lane, music, d, shaped=shaped)
                if pl is not None:
                    ahead["placed"] = pl

        def locater() -> None:
            said: set = set()   # each distinct failure once, as the prefetcher says its own
            while not quit_prefetch.is_set():
                lwake.wait()
                lwake.clear()
                try:
                    locate_some()
                except Exception as e:  # noqa: BLE001 - every later line is located at its turn
                    why = f"{type(e).__name__}: {e}"[:300]
                    if why not in said:
                        said.add(why)
                        print(json.dumps({"locate_ahead": "failed", "detail": why}), flush=True)

        prefetch_thread = threading.Thread(target=prefetcher, daemon=True, name="prefetch")
        prefetch_thread.start()
        locate_thread = threading.Thread(target=locater, daemon=True, name="locate")
        locate_thread.start()

        def poll(playing_item: dict) -> None:
            """The playing line's 100 ms poll: files for idle devices start, and lines
            queued meanwhile render ahead."""
            try:
                _leapfrog(d, q, beds, playing_item)
            finally:
                ask()

        next_ask = 0.0
        try:
            while True:
                # A placed line that has begun is sounding: it is the line now, whatever
                # _next would say (held for the floor, behind a now line, past its moment).
                # Its turn comes at once, so it is watched (stops, barge-in) and logged; if
                # its queue entry is gone, it is cut.
                stop_cuts_placed()
                with guard:
                    pl = ahead["placed"]
                f = None
                if pl is not None and pl.lane.started:
                    f = next((x for x in q.lines() if x.get("utt") == pl.utt), None)
                    if f is None:
                        with guard:
                            if ahead["placed"] is pl:
                                drop_placed()
                if f is not None:
                    held = False
                else:
                    f, held = _next(d, q, beds)
                if f is None:
                    beds.lines_done()   # nothing playable: the beds' say cause lets go
                if f is None and held:
                    # Lines wait for the end of the user's turn (or for a bed on their
                    # device): keep their synthesis warm, honour a stop, and do
                    # not idle out.
                    _handle_stop(d, q, beds)
                    if time.monotonic() >= next_ask:   # at most every 100 ms, not every poll
                        next_ask = time.monotonic() + 0.1
                        ask()
                    idle_since = time.monotonic()
                    time.sleep(poll_s)
                    continue
                if f is None:
                    if not beds.any():   # a bed playing keeps the DJ down, as a file did
                        _duck_off()
                    with guard:
                        for utt in list(ahead["renders"]):   # their lines were flushed by a stop
                            drop(utt)
                        drop_placed()
                    _handle_stop(d, q, beds)
                    if beds.any():
                        idle_since = time.monotonic()   # never idle out under the music
                    elif time.monotonic() - idle_since > idle_exit_s:
                        break
                    time.sleep(poll_s)
                    continue
                # a mail from outside has no caller to read a cascade for: its level
                # (and a file's duck) come from the host file now
                item = _voices.fill_item(_box.public(f), d)
                if _bed.is_file(item):
                    # A played file (any duck setting) leaves the speech queue as a
                    # bed on its device, and the loop goes straight back to the
                    # queue: nothing for another device waits behind it.
                    item = _stems.resolve(item, local=bool(f.get("_raw")), d=d)
                    item = _instrumental.swap(item, local=bool(f.get("_raw")), d=d)
                    item = _splitwait.settle(item, f, d)   # it waited for its split
                    taken = q.take(f)
                    if taken is not None:
                        beds.start(item, taken)
                    idle_since = time.monotonic()
                    continue
                playing = d / "playing.json"
                with guard:
                    # its render ahead, if it is still this line's; else it renders afresh
                    # now, and a render ahead still running stops first: one at a time
                    ahead["playing"] = item.get("utt")
                    synth = ahead["renders"].pop(item.get("utt"), None)
                    placed, ahead["placed"] = ahead["placed"], None
                    if placed is not None and placed.utt != item.get("utt"):
                        placed.cut()   # another line came first: never out of order
                        placed = None
                    if synth is not None and not _same_render(synth, item):   # amended
                        synth.cancel()
                        dying.append(synth)
                        synth = None
                    if synth is None:
                        for utt in [u for u, s in ahead["renders"].items() if not s.done]:
                            drop(utt)
                    taken = q.take(f)
                    if taken is None:  # retracted or flushed meanwhile
                        if synth is not None:
                            synth.cancel()
                            dying.append(synth)
                        if placed is not None:
                            placed.cut()
                        continue
                    tmp = d / ".playing.json.part"
                    tmp.write_text(json.dumps({**item, "box_file": str(taken)}))
                    tmp.rename(playing)
                    prefetched = synth is not None
                    unheld_now = bool(f.get("_unheld"))
                    # a turn with no answer kept for its line owes its own locate: the locate
                    # thread starts none until the line's placement is decided (locate_done)
                    ahead["turn_owes"] = synth is None or synth.located is None
                    if synth is None:
                        try:
                            synth = Synth(item, on_done=ask)
                        except Exception:  # noqa: BLE001 - play_one makes the said line
                            synth = None
                    ahead["synth"] = synth
                    if synth is not None:
                        synth.unheld = unheld_now   # its turn's own ask, for the locate thread
                if synth is not None and synth.finished:
                    ask()
                try:
                    # files for idle devices start while the line plays. The synth handed
                    # over matches the line's _SYNTH_KEYS, text included, so play_one never
                    # re-renders it (Synth.again) here: if it ever did, that render would be
                    # invisible to prefetch, which would start another beside it.
                    rec = play_one(item, d, synth, prefetched, beds=beds,
                                   on_poll=functools.partial(poll, item),
                                   unheld=bool(f.get("_unheld")), locate_done=locate_done,
                                   placed=placed, on_flowing=on_flowing,
                                   on_cut=stop_cuts_placed)
                except Exception as e:  # noqa: BLE001 - one bad utterance must not stall the queue
                    rec = said_unplayed(item, "error", detail=f"{type(e).__name__}: {e}"[:300])
                finally:
                    locate_done()   # a line that failed never leaves the locate thread off
                    with guard:
                        ahead["flowing"] = None
                stop_cuts_placed()   # before the filing: a stop must not let B begin meanwhile
                _box.file_to(taken, _flags(rec))
                playing.unlink(missing_ok=True)
                _done(d, item, rec)
                if rec.get("cut"):
                    _handle_stop(d, q, beds)
                if rec.get("reason") == "barge-in":
                    _resume(d, item, rec)
                print(json.dumps({k: rec.get(k) for k in ("seq", "utt", "reason", "played_s", "dur_s")}),
                      flush=True)
                idle_since = time.monotonic()
        finally:
            with guard:
                drop_placed()   # a player leaving never leaves a line placed on the mixer
            quit_prefetch.set()
            wake.set()
            lwake.set()
            prefetch_thread.join(timeout=2.0)   # a pass in flight ends with its resolve
            locate_thread.join(timeout=2.0)     # a locate in flight: up to a clone's line-up
            (d / "player.pid").unlink(missing_ok=True)
            (d / "player.features").unlink(missing_ok=True)
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        # A say that landed while we were letting go saw the lock held and did
        # not start a player: look once more before leaving.
        if not q.lines():
            return 0


if __name__ == "__main__":
    sys.exit(serve())
