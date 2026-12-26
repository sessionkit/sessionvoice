"""A loop in which nothing changed starts no python: ears.json and the heard log are parsed only
when there is something new to read in them.

The keeper asks ears.json four questions a loop, each a python start, and on a call the heard log
grows every second, a fifth. The settings are now parsed again only when their text changed, and
the log only when a line in it is one the keeper acts on. These tests hold that nothing is lost by
it: a change of the text alone is seen at the next look, and the events the keeper acts on are the
same, line for line, with the filter and without. The regions are cut from the shell file; every
test runs under bash 5 and macOS's /bin/bash 3.2.
"""
from __future__ import annotations

import json
import os
import random
import shlex
import stat
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

KEEPER = Path(__file__).resolve().parents[1] / "keeper" / "ears-keeper.sh"
shells = pytest.mark.parametrize("sh", ["bash", "/bin/bash"])
ALL = 'echo "conf=$(conf)"; echo "listen=$(listen_on)"; echo "stt=$(stt_conf)"; echo "room=$(room_on_call)"; echo "to=$(target)"\n'
DEFAULTS = ["conf=1 default", "listen=1", "stt=  final", "room=0", "to=Mic"]


def _settings() -> str:
    s = KEEPER.read_text()
    fn = [s[s.index(f"\n{n}() {{") + 1:].split("\n", 1)[0] for n in ("stt_conf", "room_on_call")]
    return (s[s.index('conf_text=""'):s.index("# --- end decisions")] + s[s.index("target() {"):s.index("# The output check")]
            + "\n".join(fn) + "\n" + s[s.index("listen_on() {"):s.index("note() {")]
            + 'FOLLOW=1; builtin_mic=Built; default_input() { echo Mic; }\n')


def _heard() -> str:
    s = KEEPER.read_text()
    acts = {"lag_alarm": "alarm", "lag_ok": "ok", "beat_seen": "beat", "stt_stopped": "stopped", "spk_seen": "spk"}
    return (s[s.index("# --- heard:"):s.index("# --- end heard ---")]
            + "".join(f'{f}() {{ echo "{w} $*"; }}\n' for f, w in acts.items())
            + 'stt_heard() { [ "$3" = mic ] || return 0; echo "heard $*"; }\n')   # stt_room: only the room's count


def _run(sh: str, tmp: Path, program: str, script: str) -> str:
    """Run `script`; every python3 it starts is one line in py.log. $T/py-broken makes python3 fail."""
    if sh.startswith("/") and not Path(sh).exists():
        pytest.skip(f"no {sh}")
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    (tmp / "py.log").write_text("")
    for kind in ("heard", "speakers"):
        _log(tmp, kind).touch()
    py = bindir / "python3"
    py.write_text(f'#!/bin/sh\necho x >>"{tmp}/py.log"\n[ -e "{tmp}/py-broken" ] && exit 1\n'
                  f'exec {shlex.quote(sys.executable)} "$@"\n')
    py.chmod(stat.S_IRWXU)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", T=str(tmp), CONF=str(tmp / "ears.json"),
               EARS_HEARD_DIR=str(tmp), LOG=str(_log(tmp)), SPK=str(_log(tmp, "speakers")))
    out = subprocess.run([sh, "-c", "set -uo pipefail\n" + program + script], env=env, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0 and out.stderr == "", out.stderr
    return out.stdout


def _log(tmp: Path, kind: str = "heard") -> Path:
    return tmp / f"{kind}_{date.today():%Y-%m-%d}.jsonl"


def _pythons(tmp: Path) -> int:
    return len((tmp / "py.log").read_text().splitlines())


# -- ears.json ----------------------------------------------------------------------------------

SETTINGS = [
    (None, DEFAULTS), ("", DEFAULTS), ("{", DEFAULTS), ("[1]", DEFAULTS), ("{}", DEFAULTS),
    ('{"listen": false, "input": "AirPods Pro", "room_on_call": true, "partials": "nemotron", '
     '"final": {"url": "http://h:1/v1", "model": "a/b"}}',
     ["conf=0 AirPods Pro", "listen=0", "stt=http://h:1/v1 a/b nemotron", "room=1", "to=AirPods Pro"]),
    ('{"listen": 0, "input": "", "room_on_call": 1, "partials": "x", "stt": {"url": " u "}}',
     ["conf=1 default", "listen=1", "stt=u  final", "room=0", "to=Mic"]),
]


@shells
@pytest.mark.parametrize("text,want", SETTINGS)
@pytest.mark.parametrize("look", ["", "conf_look; "])
def test_the_answers_of_ears_json(sh, look, text, want, tmp_path):
    """Each question alone, and the loop's order (one look first): the same answers."""
    if text is not None:
        (tmp_path / "ears.json").write_text(text)
    assert _run(sh, tmp_path, _settings(), look + ALL).splitlines() == want
    assert _pythons(tmp_path) == (1 if look else 5)


@shells
def test_a_loop_that_finds_the_same_text_parses_nothing(sh, tmp_path):
    (tmp_path / "ears.json").write_text('{"input": "A"}')
    _run(sh, tmp_path, _settings(), "for i in 1 2 3 4; do conf_look; " + ALL + "done")
    assert _pythons(tmp_path) == 1


@shells
def test_a_change_of_the_text_alone_is_seen_at_once(sh, tmp_path):
    """The same length and the same time on the file: listening off must never wait for a clock."""
    script = '''
w() { printf '%s' "$1" >"$CONF"; touch -t 203001010000 "$CONF"; }
w '{"listen": true , "input": "A"}'; conf_look; echo "$conf_listen $(listen_on)"
w '{"listen": false, "input": "A"}'; conf_look; echo "$conf_listen $(listen_on)"
w '{"listen": true , "input": "B"}'; echo "$(listen_on) $(conf)"; conf_look; echo "$conf_input"
rm "$CONF"; conf_look; echo "$conf_listen $conf_input"'''
    out = _run(sh, tmp_path, _settings(), script)
    assert out.splitlines() == ["1 1", "0 0", "1 1 B", "B", "1 default"]


@shells
def test_a_python_that_fails_changes_no_answer_and_is_asked_again(sh, tmp_path):
    script = '''
echo '{"listen": false, "input": "A"}' >"$CONF"; conf_look
touch "$T/py-broken"; echo '{"listen": true, "input": "B"}' >"$CONF"; conf_look; echo "$conf_listen $conf_input"
rm "$T/py-broken"; conf_look; echo "$conf_listen $conf_input"'''
    assert _run(sh, tmp_path, _settings(), script).splitlines() == ["0 A", "1 B"]
    assert _pythons(tmp_path) == 3


# -- the heard log ------------------------------------------------------------------------------

CALL = {"source": "call", "session": "call-ears-7", "device": "call:7"}
MIC = {"source": "mic", "session": "room", "device": "AirPods"}


def _vad(who): return {"kind": "event", "event": "vad", **who, "speech": True}
def _said(kind, text, who): return {"kind": kind, "text": text, "pid": 5, **who}
def _beat(who): return {"kind": "event", "event": "heartbeat", "pid": 5, "peak": 9, **who}


DULL = [_vad(CALL), _said("partial", "hello", CALL), _said("turn", "hello there", CALL), _vad(MIC),
        _said("partial", "x", {**CALL, "source": "call:7"}),
        _said("turn", 'he typed "source": "mic" to me', CALL)]
LIVE = [_said("partial", "hi", MIC), _said("turn", "hi there", MIC), _beat(MIC), _beat(CALL),
        _said("turn", 'a line with "source": "call" in it', MIC),
        {"kind": "event", "event": "listen-stopped", "reason": "stop", "pid": 5, **CALL},
        {"kind": "event", "event": "recogniser-lag", "lag_s": 40, **CALL},
        {"kind": "event", "event": "recogniser-lag-ok", "lasted_s": 3, **CALL}]


def _add(row) -> str:
    return f"printf '%s\\n' {shlex.quote(json.dumps(row))} >>\"$LOG\"\n"


@shells
@pytest.mark.parametrize("row", DULL, ids=range(len(DULL)))
def test_a_line_the_keeper_does_not_act_on_starts_no_python(sh, row, tmp_path):
    out = _run(sh, tmp_path, _heard(), "heard_start\n" + _add(row) + "heard_watch; heard_watch\n" + _add(row) + "heard_watch")
    assert out == "" and _pythons(tmp_path) == 0


@shells
@pytest.mark.parametrize("row", LIVE, ids=range(len(LIVE)))
def test_a_line_it_acts_on_is_read_in_the_same_loop(sh, row, tmp_path):
    script = "heard_start\n" + _add(DULL[0]) + "heard_watch\n" + _add(row) + _add(DULL[1]) + "heard_watch; heard_watch"
    assert len(_run(sh, tmp_path, _heard(), script).splitlines()) == 1 and _pythons(tmp_path) == 1


@shells
def test_a_line_still_being_written_is_read_when_it_is_whole(sh, tmp_path):
    whole = json.dumps(_beat(MIC))
    for cut in (12, whole.index("heartbeat") + 4, len(whole)):
        _log(tmp_path).write_text("")
        a, b = shlex.quote(whole[:cut]), shlex.quote(whole[cut:])
        out = _run(sh, tmp_path, _heard(), "heard_start\n" + _add(DULL[0])
                   + f'printf %s {a} >>"$LOG"; heard_watch; echo =; printf "%s\\n" {b} >>"$LOG"; heard_watch')
        assert out.splitlines()[0] == "=" and out.splitlines()[1].startswith("beat 5 "), cut


@shells
def test_dull_lines_do_not_pile_up_for_ever(sh, tmp_path):
    out = _run(sh, tmp_path, _heard(), "heard_start; HEARD_PILE=400\n" + (_add(DULL[1]) + "heard_watch\n") * 12
               + 'echo "$(( $(wc -c <"$LOG") - heard_off ))"')
    assert int(out) <= 400 and 0 < _pythons(tmp_path) < 6


@shells
def test_the_speakers_log_a_calls_rows_are_dull_and_the_rooms_are_not(sh, tmp_path):
    def add(row): return _add(row).replace("$LOG", "$SPK")
    leg = {"kind": "turn", "speaker": "unheard", "device": "call:7", "leg": "call", "cover": 0.0}
    room = {"kind": "turn", "speaker": "luke", "device": "AirPods", "cover": 1.0}
    out = _run(sh, tmp_path, _heard(), "heard_start\n" + add(leg) + "heard_watch; echo =\n" + add({**room, "leg": None})
               + "heard_watch\n" + add(leg) + "heard_watch\n" + add(room) + "heard_watch")
    assert out.splitlines() == ["=", "spk 1 AirPods", "spk 1 AirPods"] and _pythons(tmp_path) == 2


def test_the_keeper_acts_on_the_same_events_with_the_filter_and_without(tmp_path):
    """Random rows, written in random pieces, some cut in half: the same events in the same order."""
    rng = random.Random(20261222)
    for n in range(6):
        d = tmp_path / str(n)
        d.mkdir()
        text = "".join(json.dumps(rng.choice(DULL * 4 + LIVE)) + "\n" for _ in range(60))
        script, i = "heard_start\n", 0
        while i < len(text):
            j = i + rng.randint(1, 900)
            script += f'printf %s {shlex.quote(text[i:j])} >>"$LOG"; heard_watch\n'
            i = j
        new = _run("bash", d, _heard(), script)
        fewer = _pythons(d)
        _log(d).unlink()
        old = _run("bash", d, _heard() + "heard_dull() { return 1; }\n", script)
        # python prints a run of one repeated `heard` line once, and the runs differ with the reads
        once = [[a for a, b in zip(x, [None] + x) if a != b] for x in (new.splitlines(), old.splitlines())]
        assert once[0] == once[1] and len(once[0]) > 5 and fewer < _pythons(d)


def test_the_loop_looks_at_ears_json_before_it_asks():
    s = KEEPER.read_text()
    loop = s[s.index("while :; do"):]
    assert loop.index("sleep ") < loop.index("\n  conf_look ") < loop.index("listen_on")
