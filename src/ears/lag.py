"""lag - when the audio behind a heard record was SPOKEN, and how late it was written.

A heard record's ``ts`` is the wall time it was WRITTEN. Its ``t0``/``t1`` are
STREAM seconds, counted from the capture's first frame. When the recogniser
falls behind, the two come apart: on 10-07 partials were written 64-108 s after
their audio, and the mouth's barge-in took them for fresh talk-over.

So the capture stamps each ``partial``, ``turn``, ``turn-discarded``, ``vad``
and ``heartbeat`` it writes with two fields:

- ``audio_ts``: the wall time of the END of the record's audio, an ISO string in
  the same format as ``ts``. It is ``wall0 + t1`` for a partial or turn,
  ``wall0 + at`` for a ``vad`` edge and ``wall0 + stream_s`` for a heartbeat.
  ``wall0`` is the wall time of the capture's ``listen-started``, re-anchored to
  the audio's arrival on a source that notes it (below).
- ``lag_s``: the write's wall time minus ``audio_ts``, in seconds. A partial's is the
  recogniser's lag (plus the chunker's ~0.35 s quiet cut). A turn's also includes the
  detector's ``silence_s`` (2 s) wait for quiet after the last word, by construction, so
  a lag alarm reads partials and heartbeats, never turns.

The minimal clock is ``listen-started`` plus stream time. Audio the device
dropped, or delivered slower than real time, does not advance stream time, so on
that clock ``audio_ts`` reads EARLY and ``lag_s`` reads LARGE after a loss, and
past the 4 s barge-in bound every word reads stale. Nothing counted those losses
in the field (``input_overflows`` read 0 throughout). So a source that notes when
each frame ARRIVED (``arrived``: the mic's callback, a call's socket read) gets
:class:`AudioClock`: the anchor follows the arrival whenever the two
drift more than :data:`GAP_BOUND_S` apart, and each move is written as an
``audio-gap`` event (:data:`GAP_EVENT`, its seconds in :data:`GAP_S`). A source
without ``arrived`` keeps the minimal clock.

Records without the fields (old ears, a non-real-time source, another writer)
read as None here. A reader then falls back to what it did before.

``LAG_WARN_S`` is the recogniser-lag alarm threshold. It lives here, in one
place, because both sides read it: the ears raise the alarm (:class:`LagAlarm`:
a ``recogniser-lag`` event once per episode, which the keeper mails),
and the mouth's barge-in freshness bound (``hold.BARGE_FRESH_S``) must
sit above it, so that every word barge-in drops for lateness comes after a
visible alarm.

Standard library only, like :mod:`ears.heard`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from . import envnames

AUDIO_TS = "audio_ts"
LAG_S = "lag_s"

# Above the 1.2 s healthy
# ceiling measured on 10-07, below the 4 s barge-in freshness bound.
LAG_WARN_S = 2.0


def lag_warn_s() -> float:
    """The alarm threshold: ``$EARS_LAG_WARN_S``, else :data:`LAG_WARN_S`."""
    try:
        return float(envnames.get("EARS_LAG_WARN_S", LAG_WARN_S))
    except ValueError:
        return LAG_WARN_S


def iso(t: float) -> str:
    """Epoch seconds as ``heard`` writes ``ts``: local time, milliseconds, with offset."""
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds")


def stamp(spoken_t: float, now: float) -> dict:
    """The two fields for a record whose audio ended at ``spoken_t``, written at ``now``."""
    return {AUDIO_TS: iso(spoken_t), LAG_S: round(now - spoken_t, 3)}


def audio_t(rec: dict) -> Optional[float]:
    """The record's ``audio_ts`` as epoch seconds; None when it has none or it is bad."""
    try:
        return datetime.fromisoformat(rec[AUDIO_TS]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def lag_of(rec: dict) -> Optional[float]:
    """The record's ``lag_s``; None when it has none or it is not a number."""
    v = rec.get(LAG_S)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


# -- the recogniser-lag alarm ------------

LAG_ALARM = "recogniser-lag"      # the capture fell behind: one per episode
LAG_ALARM_OK = "recogniser-lag-ok"  # it caught up again: the episode's end
# Hysteresis: the alarm clears only once every reading is this far under the threshold,
# so a lag that hovers around it is one episode, not an alarm per heartbeat.
LAG_HYSTERESIS_S = 0.5


def lag_clear_s(threshold_s: float) -> float:
    """The level every reading must be under for the alarm to clear: the threshold less
    :data:`LAG_HYSTERESIS_S`, or less half of it when the threshold is that small."""
    return threshold_s - min(LAG_HYSTERESIS_S, threshold_s / 2)


class LagAlarm:
    """When the recogniser is behind its audio, say so ONCE per episode.

    Two readings feed it, each the newest of its kind (a turn's ``lag_s`` never does:
    it includes the detector's wait for quiet, by construction):

    - ``partial``: a partial's ``lag_s``, how late the recogniser wrote words;
    - ``heartbeat``: the larger of a heartbeat's ``lag_s`` (the frame loop) and its
      ``stt_backlog_s`` (the oldest chunk waiting on the STT). It sees a backlog while
      the user is silent, which no partial can.

    The alarm is RAISED when either reading is over the threshold, and CLEARS when the
    newest reading of each kind is under :func:`lag_clear_s`. So a sustained lag is one
    ``recogniser-lag`` event and, when it ends, one ``recogniser-lag-ok``: never one per
    record. A late partial stays the newest partial reading until the next partial, so
    the alarm can outlast the lag until the user speaks again, unless a heartbeat says no
    words are waiting (``words_waiting=False``, chunk mode with nothing pending): then
    the stale partial reading is dropped. A streaming engine's own queue cannot be seen
    from a heartbeat, so there only a fresh partial clears it.

    Pure: no I/O, no clock of its own. Each call returns None, or ``(event, fields)``
    for the caller to write.
    """

    def __init__(self, threshold_s: Optional[float] = None) -> None:
        self.threshold_s = lag_warn_s() if threshold_s is None else float(threshold_s)
        self.clear_s = lag_clear_s(self.threshold_s)
        self._latest: dict[str, float] = {}
        self._backlog: Optional[float] = None
        self._since: Optional[float] = None  # wall time the open episode was raised
        self._worst = 0.0

    @property
    def raised(self) -> bool:
        return self._since is not None

    def partial(self, lag_s: Optional[float], now: float) -> Optional[tuple[str, dict]]:
        """A partial was written ``lag_s`` after its audio ended."""
        if lag_s is None:
            return None
        return self._observe("partial", lag_s, now)

    def heartbeat(self, lag_s: Optional[float], stt_backlog_s: Optional[float], now: float,
                  *, words_waiting: bool = True) -> Optional[tuple[str, dict]]:
        """A heartbeat's loop lag and STT backlog. ``words_waiting=False`` says no words can
        still be on their way (chunk mode, nothing pending): an old partial reading goes."""
        vals = [v for v in (lag_s, stt_backlog_s) if v is not None]
        if not vals:
            return None
        self._backlog = stt_backlog_s
        if not words_waiting:
            self._latest.pop("partial", None)
        return self._observe("heartbeat", max(vals), now)

    def _observe(self, on: str, value: float, now: float) -> Optional[tuple[str, dict]]:
        self._latest[on] = value
        if self._since is None:
            if value > self.threshold_s:
                self._since, self._worst = now, value
                fields = {"lag_s": round(value, 3)}
                if self._backlog is not None:
                    fields["stt_backlog_s"] = round(self._backlog, 3)
                return LAG_ALARM, {
                    **fields,
                    "threshold_s": self.threshold_s,
                    "since": iso(now),
                    "on": on,
                    "text": f"recogniser {value:.1f} s behind its audio (alarm over {self.threshold_s:g} s)",
                }
            return None
        self._worst = max(self._worst, value)
        if all(v < self.clear_s for v in self._latest.values()):
            since, worst = self._since, self._worst
            self._since, self._worst = None, 0.0
            return LAG_ALARM_OK, {
                "lag_s": round(value, 3),
                "max_lag_s": round(worst, 3),
                "threshold_s": self.threshold_s,
                "since": iso(since),
                "lasted_s": round(now - since, 3),
                "on": on,
                "text": f"recogniser caught up after {now - since:.0f} s (worst {worst:.1f} s behind)",
            }
        return None


# -- the audio clock: stream time re-anchored to when the audio ARRIVED ---------------

GAP_EVENT = "audio-gap"  # stream time and arrival time came apart past the bound: re-anchored
GAP_S = "gap_s"          # the seconds that event moved the anchor (signed)
# Above a live source's arrival jitter (a 30 ms block, give or take a callback),
# far below the 2 s alarm and the 4 s barge-in bound, so after a re-anchor a stamp
# is never more than this far from the time its audio arrived.
GAP_BOUND_S = 0.25
# How far back in stream time the re-anchors are kept. A record is stamped by the
# anchor in force at ITS stream second, and the oldest one still written can be a
# turn's re-decode (``DEFAULT_REDECODE_MAX_S``, 300 s) or a chunk queued on the STT.
ANCHOR_KEEP_S = 600.0


class AudioClock:
    """When the audio at a stream second was spoken, re-anchored to when it ARRIVED.

    The minimal clock is ``wall0 + stream_s``. Audio the source never delivers, or
    delivers slower than real time, does not advance stream time, so that clock falls
    behind and every ``audio_ts`` after it reads early. Nothing counts that loss on the
    field's devices (``input_overflows`` read 0 through every incident), so this never
    waits for a count. It reads the source's own arrival time for each frame (stamped
    where the audio came in: the mic's callback, a call's socket read) and:

    - on the FIRST frame, anchors to it silently: the time before it is the device
      opening, not lost audio;
    - whenever the arrival and the clock differ by more than ``bound_s``, re-anchors
      to the arrival and returns the gap (:meth:`arrived`), which the capture writes as
      an :data:`GAP_EVENT`. Positive is audio lost or late; negative is audio that
      arrived sooner than the anchor allowed (a late block's burst catching up, or the
      system clock stepping back).

    Arrival is taken at the source, not when the frame loop gets to the frame, so a
    frame loop that falls behind its audio is NOT re-anchored away: it still shows as
    ``lag_s``.

    Each re-anchor holds from its stream second on; a record is stamped by the anchor
    in force where its audio ended (or, for a voice onset, began), so a partial cut
    before a gap and written after it keeps its own time. Pure: no I/O, no clock.
    """

    def __init__(self, wall0: float, bound_s: float = GAP_BOUND_S, keep_s: float = ANCHOR_KEEP_S) -> None:
        self.bound_s = float(bound_s)
        self.keep_s = float(keep_s)
        self._anchors: list[tuple[float, float]] = [(float("-inf"), float(wall0))]  # (from stream s, wall0)
        self._first = True
        self.total_gap_s = 0.0  # every re-anchor's gap, summed (signed)
        self.gaps = 0

    @property
    def wall0(self) -> float:
        """The anchor in force now: audio wall time = this + stream seconds."""
        return self._anchors[-1][1]

    def wall(self, stream_s: float, *, start: bool = False) -> float:
        """The wall time of stream second ``stream_s``. A second exactly on a re-anchor is
        the END of the audio before the gap, or with ``start`` the START of the audio after
        it; the earlier reading errs toward stale, never toward fresh."""
        eps = 1e-6
        for from_s, w0 in reversed(self._anchors):
            if (stream_s >= from_s - eps) if start else (stream_s > from_s + eps):
                return w0 + stream_s
        return self._anchors[0][1] + stream_s

    def arrived(self, end_s: float, arrived_t: float, start_s: Optional[float] = None) -> Optional[dict]:
        """The audio of a frame ending at stream second ``end_s`` arrived at wall time
        ``arrived_t``; the frame began at ``start_s`` (default ``end_s``). Returns the gap
        when it re-anchored, as ``{"gap_s", "at", "total_gap_s"}``, else None."""
        start_s = end_s if start_s is None else start_s
        drift = arrived_t - self.wall(end_s)
        if self._first:
            self._first = False
            self._anchors = [(float("-inf"), arrived_t - end_s)]
            return None
        if abs(drift) <= self.bound_s:
            return None
        self._anchors.append((start_s, arrived_t - end_s))
        self._prune(end_s)
        self.total_gap_s += drift
        self.gaps += 1
        return {GAP_S: round(drift, 3), "at": round(start_s, 3), "total_gap_s": round(self.total_gap_s, 3)}

    def _prune(self, now_s: float) -> None:
        """Drop anchors no record can still need: all but the newest one that began
        before ``now_s - keep_s``."""
        cut = now_s - self.keep_s
        k = 0
        while k + 1 < len(self._anchors) and self._anchors[k + 1][0] <= cut:
            k += 1
        if k:
            self._anchors = self._anchors[k:]
