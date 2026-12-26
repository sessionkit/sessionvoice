"""songmap - a song's map: where it is now, and its bars by number (song map v1, packet 1).

Bars are the address. Bar 1 starts at the beat map's ``bar1_s`` (:mod:`mouth.beats`), and
bar ``B`` beat ``N`` is a spot in the song. Three readers use it:

- **now** (:func:`now_of`): the player writes the song's clock in ``bed.json``
  (``song_s``, the wall time ``song_s_t`` it was read, ``held``); ``mouth status``
  advances it by the wall time since, unless held (:func:`now_s`), and names the bar and
  beat. Before bar 1 it is ``"bar": null, "before_bar1": true``, never bar 0.x.
- **mouth map [FILE] [--json]** (:func:`build`, :func:`render`, :func:`main`): the
  song's title, meter, tempo, bars and length; now (the song playing only); and its
  levels: the grid and who made it. Sections and words come in later packets: ``none``.
- **mouth say --at SPOT** (:func:`parse_spot`, :func:`resolve_spot`): ``BAR``,
  ``BAR.BEAT``, or ``+N``, the downbeat of now's bar plus N. A numbered spot already
  past is refused; the line carries ``at`` (``"BAR.BEAT"``) and the player lands its
  stress there (:func:`mouth.flow.slot_at`), or files it ``missed`` with ``missed_at``.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

from . import beats as _beats

EXIT_OK, EXIT_NONE, EXIT_REFUSED = 0, 1, 2
EPS = 1e-6


class Past(ValueError):
    """The spot asked for has passed."""


def now_s(row: dict, t: Optional[float] = None) -> Optional[float]:
    """The song second now, from a ``bed.json`` row's clock: ``song_s`` plus the wall
    time since ``song_s_t``, unless ``held``. None when the row has no clock."""
    s = row.get("song_s")
    if s is None:
        return None
    if row.get("held") or row.get("song_s_t") is None:
        return float(s)
    t = time.time() if t is None else t
    return float(s) + max(0.0, t - float(row["song_s_t"]))


def _bar_of(g: "_beats.Grid", song_s: float) -> int:
    """The index ``k`` (bar ``k + 1``) of the bar ``song_s`` falls in."""
    k = g.first_at(song_s)
    if g.downbeat(k) > song_s + EPS:
        k -= 1
    return k


def now_of(grid: dict, song_s: float) -> dict:
    """``{"bar": B, "beat": N, "song_s": S}``, or before bar 1 ``{"bar": None,
    "before_bar1": True, "song_s": S}``."""
    g = _beats.Grid(grid)
    k = _bar_of(g, song_s)
    s = round(float(song_s), 3)
    if k < 0:
        return {"bar": None, "before_bar1": True, "song_s": s}
    t0, t1 = g.downbeat(k), g.downbeat(k + 1)
    step = (t1 - t0) / g.per
    beat = min(g.per, int((song_s - t0) / step + EPS) + 1) if step > 0 else 1
    return {"bar": k + 1, "beat": beat, "song_s": s}


def parse_spot(spot: str) -> tuple:
    """``"BAR"``, ``"BAR.BEAT"`` or ``"+N"``: ``("bar", B, N)`` or ``("ahead", N, 1)``.
    ValueError for anything else."""
    s = str(spot).strip()
    if s.startswith("+"):
        n = s[1:]
        if not n.isdigit() or int(n) < 1:
            raise ValueError(f"mouth: --at +N takes a whole number of bars, 1 or more: {spot!r}")
        return ("ahead", int(n), 1)
    bar, dot, beat = s.partition(".")
    if not bar.isdigit() or (dot and not beat.isdigit()):
        raise ValueError(f"mouth: --at is BAR, BAR.BEAT or +N: {spot!r}")
    b, n = int(bar), int(beat) if dot else 1
    if b < 1 or n < 1:
        raise ValueError(f"mouth: --at counts bars and beats from 1: {spot!r}")
    return ("bar", b, n)


def where(now: dict) -> str:
    """``now bar B.N``, or ``now before bar 1``."""
    return "now before bar 1" if now.get("bar") is None else f"now bar {now['bar']}.{now['beat']}"


def resolve_spot(grid: dict, song_s: float, spot: str) -> tuple[int, int]:
    """The ``(bar, beat)`` a spot names, the song being at ``song_s``. ``+N``: the
    downbeat of now's bar plus N (before bar 1, now's bar counts as 0). A numbered spot
    at or before now is :class:`Past`, its message naming where the song is."""
    how, a, b = parse_spot(spot)
    now = now_of(grid, song_s)
    per = _beats.Grid(grid).per
    if how == "ahead":
        return (now["bar"] or 0) + a, 1
    if b > per:
        raise ValueError(f"mouth: bar {a} has {per} beats: {spot!r}")
    from .flow import spot_s

    if spot_s(grid, a, b) <= song_s + EPS:
        raise Past(f"mouth: bar {a}.{b} has passed: {where(now)}")
    return a, b


def _mss(s: Optional[float]) -> str:
    if s is None:
        return "-:--"
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}"


def _maker(grid: dict) -> str:
    by = (grid.get("fit") or {}).get("by")
    if by is None:
        by = _beats.made_by(grid)
    return str(by)


def build(grid: dict, song_s: Optional[float], meta: dict) -> dict:
    """The map of one song: ``meta`` gives its ``title`` and ``duration_s`` (None:
    the map's last beat). ``song_s``: where it plays now, None for no now."""
    g = _beats.Grid(grid)
    dur = meta.get("duration_s")
    if dur is None:
        bt = grid.get("beat_times") or grid.get("bar_times") or []
        span = (grid.get("fit") or {}).get("span_s") or []
        dur = float(bt[-1]) if bt else (float(span[-1]) if span else None)
    bars = max(0, _bar_of(g, float(dur) - 1e-3) + 1) if dur is not None else None
    bpm = grid.get("bpm")
    if bpm is None and grid.get("beat_s"):
        bpm = 60.0 / float(grid["beat_s"])
    return {"title": meta.get("title") or "?", "file": meta.get("file"),
            "meter": f"{g.per}/4", "beats_per_bar": g.per,
            "bpm": round(float(bpm), 1) if bpm is not None else None,
            "bars": bars, "bar1_s": grid.get("bar1_s"),
            "duration_s": round(float(dur), 3) if dur is not None else None,
            "now": now_of(grid, song_s) if song_s is not None else None,
            "levels": {"grid": _maker(grid), "sections": None, "words": None}}


def render(m: dict) -> str:
    """The text form: the song's line, now (when it plays), then its levels."""
    bpm = m.get("bpm")
    lines = [f"{m.get('title')}   {m.get('meter')}   {'?' if bpm is None else f'{bpm:g}'} bpm   "
             f"{'?' if m.get('bars') is None else m['bars']} bars   {_mss(m.get('duration_s'))}"]
    now = m.get("now")
    if now is not None:
        lines.append("now    before bar 1" if now.get("bar") is None
                     else f"now    bar {now['bar']}.{now['beat']}")
    lv = m.get("levels") or {}
    lines.append(f"levels: grid by {lv.get('grid')}; sections {lv.get('sections') or 'none'}; "
                 f"words {lv.get('words') or 'none'}")
    return "\n".join(lines)


def song_of(row: dict) -> Optional[str]:
    """The song a ``bed.json`` row plays: its ``source_file``, else its ``file``."""
    s = row.get("source_file") or row.get("file")
    return s if isinstance(s, str) and s else None


def playing(d: Path, device: Optional[str] = None) -> Optional[dict]:
    """The ``bed.json`` row of the song playing on ``device``, matched by its device key
    (:func:`mouth.bed.device_key`) and never another device's row; with ``device`` None
    (``mouth map`` with no FILE) the one row there is, else the first. None with no
    player or no song."""
    from . import _player_running, bed

    if not d.exists() or not _player_running(d):
        return None
    rows = [r for r in bed.read(d) if song_of(r)]
    if not rows:
        return None
    if device is None:
        return rows[0]
    key = bed.device_key(device)
    mine = [r for r in rows if key is not None and str(r.get("key")) == str(key)]
    return mine[0] if mine else None


def _title(path: str) -> str:
    return Path(path).stem


def main(file: Optional[str], as_json: bool = False, d: Optional[Path] = None,
         out=None, err=None) -> int:
    """``mouth map [FILE] [--json]``: 0 shown; 1 no song playing (no FILE) or no grid."""
    from . import mouth_dir

    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    song_s, dur = None, None
    if file is None:
        row = playing(d or mouth_dir())
        if row is None:
            print("mouth map: no song is playing (name a FILE)", file=err)
            return EXIT_NONE
        path = song_of(row)
        song_s = now_s(row)
        dur = row.get("dur_s")
    else:
        path = str(Path(os.path.expanduser(file)).resolve())
    grid = _beats.read(path)
    if grid is None:
        print(f"mouth map: no beat map for {path} (mouth beats FILE)", file=err)
        return EXIT_NONE
    m = build(grid, song_s, {"title": _title(path), "file": path, "duration_s": dur})
    print(json.dumps(m) if as_json else render(m), file=out)
    return EXIT_OK


def at_for(d: Path, device: Optional[str], spot: str) -> str:
    """``mouth say --at SPOT``'s ``at``, ``"BAR.BEAT"``, against the song playing on the
    line's device (``device``, else the default the player resolves), never another's. ValueError (exit 2) with no music, no grid, a bad spot or one past."""
    from . import resolve_device

    parse_spot(spot)
    # the line's device as the player resolves it: named, else $MOUTH_DEVICE, the host
    # settings' output, the system default; only that device's song is judged
    dev, _ = resolve_device(device, "flag", d)
    row = playing(d, dev)
    if row is None:
        raise ValueError("mouth: --at needs music playing on the line's device")
    grid = _beats.read(song_of(row))
    if grid is None:
        raise ValueError("mouth: --at needs a beat map for the music (mouth beats FILE)")
    s = now_s(row)
    if s is None:
        raise ValueError("mouth: --at: the music has not begun")
    bar, beat = resolve_spot(grid, s, spot)
    return f"{bar}.{beat}"
