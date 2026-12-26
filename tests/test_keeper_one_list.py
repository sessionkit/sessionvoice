"""The keeper takes ONE process list a loop, and never answers from one that is out of date.

Each question about the running ears (is the room's capture up, is a call live, who else runs
call-ears) used to run its own `pgrep -f`, and on a Mac each of those has sysmond list every
process: five a second, all day. Now the loop takes one list and they read it, until something
starts or stops an ear: from then on each takes its own. The regions are cut from the shell file,
as test_keeper_room.py cuts them. Every test runs under bash 5 and macOS's /bin/bash 3.2.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

KEEPER = Path(__file__).resolve().parents[1] / "keeper" / "ears-keeper.sh"
shells = pytest.mark.parametrize("sh", ["bash", "/bin/bash"])

ROOM = "python -m ears.listen capture --source mic --device MacBook Pro Microphone --session room --stop-file /r/STOP-capture-keeper-1"
LEG = "python -m ears.listen capture --source call:7 --session call-ears-7"
TAP = "python -m ears.listen capture --source mic --device BlackHole 2ch --stop-file /t/STOP-ear"
CALL_EARS = "/usr/bin/python3 /x/keeper/call-ears"


def _program() -> str:
    s = KEEPER.read_text()
    return ("set -uo pipefail\nnote() { echo \"NOTE $*\"; }\nmail_unless_deaf() { :; }\n"
            + s[s.index("CAPTURE_PAT="):s.index("room_on_call() {")]
            + "room_on_call() { echo 0; }\n"
            + s[s.index("call_live() {"):s.index("calls_pid=\"\"; calls_wait")] + "calls_pid=\"\"\n"
            + s[s.index("other_call_ears() {"):s.index("calls_next_wait() {")]
            + s[s.index("# --- stop:"):s.index("# --- end stop ---")]
            + s[s.index("call_legs() {"):s.index("calls_off() {")])


def _run(sh: str, tmp: Path, script: str, rows=None, **env) -> str:
    """Run `script` in the keeper's functions. rows: what a fake `ps` lists (each run of it is one
    line in ps.log); None: the real ps. A pgrep is always a failure."""
    if sh.startswith("/") and not Path(sh).exists():
        pytest.skip(f"no {sh}")
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    fakes = {"pgrep": f'echo x >>"{tmp}/pgrep.log"; exec false'}
    if rows is not None:
        (tmp / "rows").write_text("".join(f"{p:5d} {a}\n" for p, a in rows))
        fakes["ps"] = f'echo "$*" >>"{tmp}/ps.log"; cat "{tmp}/rows"'
    for name, body in fakes.items():
        (bindir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bindir / name).chmod(stat.S_IRWXU)
    e = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CALL_EARS_DIR=str(tmp / "ce"),
             EARS_STOP_WAIT="1", EARS_TERM_WAIT="1", T=str(tmp))
    for k in ("EARS_CAPTURE_PAT", "EARS_CALL_EARS_PAT"):
        e.pop(k, None)
    e.update(env)
    out = subprocess.run([sh, "-c", _program() + "\n" + script], env=e, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert not (tmp / "pgrep.log").exists()
    return out.stdout


ALL = 'echo "room=$(capture_pid)"; capture_running && echo up; echo "dev=$(capture_arg --device)"; ' \
      'echo "stop=$(capture_arg --stop-file)"; echo "none=$(capture_arg --turn-text)"; echo "live=$(call_live)"; ' \
      'echo "legs=$(call_legs)"; echo "others=$(other_call_ears)"; foreign_captures\n'
ROWS = [(11, TAP), (12, LEG), (13, "vi notes about ears"), (14, ROOM), (15, CALL_EARS)]


@shells
def test_every_question_of_a_loop_reads_the_one_list(sh, tmp_path):
    out = _run(sh, tmp_path, "procs_look; " + ALL, ROWS)
    assert out.splitlines() == [
        "room=14", "up", "dev=MacBook", "stop=/r/STOP-capture-keeper-1", "none=", "live=call:7", "legs=12",
        f"others=15: {CALL_EARS}", f"11: {TAP}", f"12: {LEG}"]
    assert len((tmp_path / "ps.log").read_text().splitlines()) == 1


@shells
def test_with_no_kept_list_each_question_takes_its_own(sh, tmp_path):
    kept = _run(sh, tmp_path, "procs_look; " + ALL, ROWS)
    (tmp_path / "ps.log").unlink()
    assert _run(sh, tmp_path, ALL, ROWS) == kept
    assert len((tmp_path / "ps.log").read_text().splitlines()) >= 8


@shells
def test_nothing_running_is_no_capture_and_no_call(sh, tmp_path):
    out = _run(sh, tmp_path, "procs_look; " + ALL, [(13, "vi notes about ears")])
    assert out.splitlines() == ["room=", "dev=", "stop=", "none=", "live=", "legs=", "others="]


@shells
def test_a_call_seen_by_its_capture_and_its_file_is_one_call(sh, tmp_path):
    (tmp_path / "ce").mkdir()
    (tmp_path / "ce" / "live").write_text("call:7,call:3\n")
    assert _run(sh, tmp_path, "procs_look; call_live", ROWS) == "call:3,call:7\n"
    assert _run(sh, tmp_path, "procs_look; call_live", [(14, ROOM)]) == "call:3,call:7\n"


@shells
def test_the_usual_loops_call_question_starts_no_tool(sh, tmp_path):
    """No call, or one that its capture and call-ears' file both name: nothing to join or sort."""
    for tool in ("sed", "sort", "paste", "grep", "python3"):
        (tmp_path / "bin").mkdir(exist_ok=True)
        (tmp_path / "bin" / tool).write_text(f'#!/bin/sh\necho {tool} >>"{tmp_path}/tools.log"; exec false\n')
        (tmp_path / "bin" / tool).chmod(stat.S_IRWXU)
    assert _run(sh, tmp_path, "procs_look; call_live", [(14, ROOM)]) == ""
    (tmp_path / "ce").mkdir()
    (tmp_path / "ce" / "live").write_text("call:7\n")
    assert _run(sh, tmp_path, "procs_look; call_live", ROWS) == "call:7\n"
    assert not (tmp_path / "tools.log").exists()


@shells
def test_a_call_capture_with_no_number_still_turns_the_room_off(sh, tmp_path):
    odd = LEG.replace("call:7 ", "call:x ")
    assert _run(sh, tmp_path, "procs_look; call_live", [(12, odd), (14, ROOM)]) == "call:?\n"


# -- a capture, and a process that only quotes one ----------------------------------------------
# An agent's tool call is a shell with its whole script in its argv. One that wrote a test file with a
# call leg's command in it was a live call to the keeper, and the room mic went off for as long as it ran.

RUNS = ROOM.split(" ", 1)[1]        # what follows the python, in ROOM and in LEG
LEG_RUNS = LEG.split(" ", 1)[1]
OURS = "/Users/a b/Code (1)/x+y [z]/.venv/bin/python"      # PY: a path that is no plain word


@shells
@pytest.mark.parametrize("py", [
    "python", "/x/.venv/bin/python3.12", OURS,
    "/opt/homebrew/Cellar/python@3.14/3.14.10/Frameworks/Python.framework/Versions/3.14/Resources/Python.app/"
    "Contents/MacOS/Python"])
def test_a_python_that_runs_the_capture_is_one(sh, py, tmp_path):
    for old in (False, True):       # and the captures an old VoiceMode started
        room, leg = (r.replace("ears.listen", "voice_mode.listen") if old else r for r in (RUNS, LEG_RUNS))
        out = _run(sh, tmp_path, "procs_look; " + ALL, [(14, f"{py} {room}"), (12, f"{py} {leg}")], PY=OURS)
        assert out.splitlines()[:7] == ["room=14", "up", "dev=MacBook", "stop=/r/STOP-capture-keeper-1", "none=",
                                        "live=call:7", "legs=12"]


@shells
@pytest.mark.parametrize("quote", [
    "/bin/bash -c -l source /x/snapshot.sh && eval 'cat >t.py; python {}'", "/bin/zsh -c {py} {}", "-zsh -c python {}",
    "ssh h5 {py} {}", "claude why does python {} die", "vim notes on {py} {}", "/usr/bin/python3 -c x = 'python {}'",
    "/usr/bin/python3 /x/tool.py --cmd {py} {}", "/x/python-run {}", "{py} -m pytest -k python {}"])
def test_a_process_that_only_quotes_a_capture_is_none(sh, quote, tmp_path):
    """Neither the room's, which the keeper would stop by signal, nor a call, which stops the room's."""
    rows = [(20 + i, quote.format(r, py=OURS)) for i, r in enumerate((RUNS, LEG_RUNS))]
    out = _run(sh, tmp_path, "procs_look; " + ALL, rows, PY=OURS)
    assert out.splitlines() == ["room=", "dev=", "stop=", "none=", "live=", "legs=", "others="]


@shells
def test_a_shell_that_quotes_call_ears_is_no_other_job(sh, tmp_path):
    out = _run(sh, tmp_path, "procs_look; other_call_ears", [(15, CALL_EARS), (16, f"/bin/zsh -c {CALL_EARS} &")])
    assert out == f"15: {CALL_EARS}\n"


@shells
@pytest.mark.parametrize("act", ["stop_capture", "start_capture x", "stop_pid 999999 leg", "calls_down"])
def test_what_starts_or_stops_an_ear_ends_the_kept_list(sh, act, tmp_path):
    s = KEEPER.read_text()
    start = s[s.index("start_capture() {"):s.index("# --- stop:")]
    down = s[s.index("calls_down() {"):s.index("# --- end calls ---")]
    stubs = ('model_ready() { :; }; missed_reply_window() { echo 0; }; launch_capture() { :; }; model_started() { :; }\n'
             'sleep() { :; }; RUN="$T"; CALLS_PIDF="$T/none"\n')
    out = _run(sh, tmp_path, start + down + stubs + "procs_look; echo kept=$procs_kept; "
               + f"{act} >/dev/null; echo kept=$procs_kept", [(12, LEG)])
    assert out.split() == ["kept=1", "kept=0"]


@shells
def test_a_stop_after_the_loops_list_sees_the_capture_go(sh, tmp_path):
    """The real ps and a real process: a healthy capture ends by its stop file. Answered from the
    loop's list, it would seem to run on through SIGTERM and SIGKILL, and the stop would fail."""
    tag, stop = f"earstest{uuid.uuid4().hex[:8]}", tmp_path / "STOP-capture-keeper-1"
    code = ("import os,sys,time\nwhile not os.path.exists(sys.argv[-1]): time.sleep(0.05)")
    p = subprocess.Popen([sys.executable, "-c", code, f"{tag}.listen", "capture", "--source", "mic", "--device", "x",
                          "--stop-file", str(stop)], stdin=subprocess.DEVNULL)
    try:
        time.sleep(0.4)   # let ps see the argv
        out = _run(sh, tmp_path, "procs_look; capture_running && echo up; stop_capture; echo rc=$?; "
                   "capture_running || echo gone", EARS_CAPTURE_PAT=rf"{tag}\.listen capture")
        assert out.splitlines()[0] == "up" and out.splitlines()[-2:] == ["rc=0", "gone"]
        assert "SIGTERM" not in out and p.wait(5) == 0
    finally:
        p.kill()


def test_the_loop_takes_its_list_first():
    s = KEEPER.read_text()
    loop = s[s.index("while :; do"):]
    assert loop.count("procs_look  ") == 1
    assert loop.index("sleep ") < loop.index("procs_look") < loop.index("watch_up") < loop.index("listen_on")
    assert "procs_look" not in s[s.index("room_on_call() {"):s.index("while :; do")]   # kept by the loop alone
