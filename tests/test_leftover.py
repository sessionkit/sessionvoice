"""`ears services uninstall` ends the captures the keeper leaves running (ears.leftover).

A capture outlives its keeper by design, so that the next one adopts it. After an uninstall
nobody does, and up to 0.5.0 it went on with the microphone open. No test here sees this
machine's processes or signals one: conftest's no_real_captures answers ps, and the one real
run looks at its own child alone."""
import os
import signal
import subprocess
import sys

import pytest

from ears import leftover, services
from test_services_install_checks import fence  # noqa: F401  (a fixture)

REAL_PS = leftover._ps         # before conftest's no_real_captures replaces it for each test
PY = "/Users/robin/.local/share/uv/tools/sessionkit/bin/python"
KEEPER = "/bin/bash /x/ears/_keeper/ears-keeper.sh default"


def room(run, module="ears"):
    return (f"{PY} -m {module}.listen capture --source mic --device Robin's Two Word Mic --heartbeat 15 "
            f"--session ears-keeper --stop-file {run}/STOP-capture-keeper-182729 --turn-text redecode")


CALL = f"{PY} -m ears.listen capture --source call:12 --heartbeat 15 --agent ears"


class Machine:
    """Processes by pid. ``deaf``: the signals a pid ignores."""

    def __init__(self, monkeypatch, procs, deaf=()):
        self.procs, self.deaf, self.sent, self.now = dict(procs), dict(deaf), [], 0.0
        monkeypatch.setattr(leftover, "_ps", lambda: "".join(f"{p:5d} {a}\n" for p, a in self.procs.items()))
        monkeypatch.setattr(leftover, "_kill", self.kill)
        monkeypatch.setattr(leftover, "_clock", lambda: self.now)
        monkeypatch.setattr(leftover, "_sleep", self.sleep)

    def kill(self, pid, sig):
        self.sent.append((pid, sig))
        if pid not in self.procs:
            raise ProcessLookupError(pid)
        if sig not in self.deaf.get(pid, ()):
            del self.procs[pid]

    def sleep(self, s):
        self.now += s


@pytest.fixture
def run(tmp_path):
    d = tmp_path / "keeper run"             # a space, as a home folder may hold
    d.mkdir()
    return d


def lines(run, **kw):
    said, listens = leftover.stop(run, **kw)
    assert listens is any("WARNING" in ln for ln in said)
    return said


def test_the_room_and_a_call_are_ended(monkeypatch, run):
    m = Machine(monkeypatch, {71: room(run), 72: CALL, 73: room(run, "voice_mode")})
    said = lines(run)
    assert m.procs == {} and sorted(m.sent) == [(p, signal.SIGTERM) for p in (71, 72, 73)]
    assert said == ["keeper stopped listening to the room (pid 71)", "keeper stopped listening to call:12 (pid 72)",
                    "keeper stopped listening to the room (pid 73)"]


@pytest.mark.parametrize("other", [
    f"{PY} -m ears.listen capture --source mic --device Mic",
    f"{PY} -m ears.listen capture --source mic --stop-file /tmp/STOP",
    f"{PY} -m ears.listen capture --source mic --stop-file /another/run/STOP-capture-keeper-182729",
    f"{PY} -m ears.listen captured --source call:1",
    f"/bin/zsh -c '{CALL}'",
    f"grep -- {CALL}",
    f"{PY} -m mouth mail",
], ids=["no stop file", "a stop file of his", "another keeper's folder", "another word", "a shell quotes it",
        "grep quotes it", "the mouth"])
def test_what_is_not_the_keepers_is_left_alone(monkeypatch, run, other):
    m = Machine(monkeypatch, {71: other})
    assert lines(run) == [] == leftover.would_stop(run)
    assert m.sent == [] and m.procs == {71: other}


def test_a_keeper_that_still_runs_keeps_its_captures(monkeypatch, run):
    m = Machine(monkeypatch, {70: KEEPER, 71: room(run)})
    assert lines(run) == ["keeper left the capture of the room running: a keeper of your own has it"]
    assert m.sent == []


def test_our_own_keeper_that_will_not_go_is_not_taken_for_his(monkeypatch, run):
    m = Machine(monkeypatch, {70: KEEPER, 71: room(run)})
    said, listens = leftover.stop(run, ours_runs=True)
    assert listens and 71 not in m.procs
    assert said[0] == "keeper stopped listening to the room (pid 71)"
    assert said[1].startswith("keeper WARNING: launchd still has the keeper") and len(said) == 2


CALL_EARS = f"{PY} /x/ears/_keeper/call-ears"


def test_the_call_ears_of_a_killed_keeper_go_before_the_ears(monkeypatch, run):
    (run / "call-ears.pid").write_text("70\n")
    m = Machine(monkeypatch, {70: CALL_EARS, 72: CALL, 74: CALL_EARS})
    assert leftover.would_stop(run)[0] == "keeper would stop waiting for calls (pid 70)"
    assert lines(run) == ["keeper stopped waiting for calls (pid 70)", "keeper stopped listening to call:12 (pid 72)"]
    assert m.sent == [(70, signal.SIGTERM), (72, signal.SIGTERM)] and list(m.procs) == [74]


def test_an_ear_that_call_ears_opened_as_it_went_is_ended_too(monkeypatch, run):
    (run / "call-ears.pid").write_text("70\n")
    m = Machine(monkeypatch, {70: CALL_EARS})
    kill = m.kill

    def last_words(pid, sig):
        kill(pid, sig)
        if pid == 70:
            m.procs[72] = CALL
    monkeypatch.setattr(leftover, "_kill", last_words)
    assert "keeper stopped listening to call:12 (pid 72)" in lines(run) and m.procs == {}


@pytest.mark.parametrize("held", ["70\n", "", "none", "99\n"])
def test_a_pidfile_that_names_no_call_ears_ends_nothing(monkeypatch, run, held):
    (run / "call-ears.pid").write_text(held)
    m = Machine(monkeypatch, {70: "/usr/bin/vim call-ears"})
    assert lines(run) == [] and m.sent == []


def test_a_pager_on_the_script_is_no_keeper(monkeypatch, run):
    m = Machine(monkeypatch, {70: "less /x/ears/_keeper/ears-keeper.sh", 71: room(run)})
    leftover.stop(run)
    assert m.sent == [(71, signal.SIGTERM)]


def test_one_that_ignores_term_is_killed(monkeypatch, run):
    m = Machine(monkeypatch, {71: room(run)}, {71: [signal.SIGTERM]})
    assert lines(run) == ["keeper stopped listening to the room (pid 71)"]
    assert m.sent == [(71, signal.SIGTERM), (71, signal.SIGKILL)]
    assert leftover.TERM_WAIT_S <= m.now < leftover.TERM_WAIT_S + 1


def test_one_that_will_not_go_is_said(monkeypatch, run):
    Machine(monkeypatch, {71: room(run)}, {71: [signal.SIGTERM, signal.SIGKILL]})
    assert lines(run) == ["keeper WARNING: pid 71 still listens to the room: end it with `kill -9 71`"]


def test_a_pid_that_came_back_as_another_program_is_not_killed(monkeypatch, run):
    m = Machine(monkeypatch, {71: room(run)}, {71: [signal.SIGTERM]})

    def sleep(s):
        m.now += s
        m.procs[71] = "/usr/bin/vim notes"
    monkeypatch.setattr(leftover, "_sleep", sleep)
    leftover.stop(run)
    assert m.sent == [(71, signal.SIGTERM)] and 71 in m.procs


def test_ps_that_fails_is_no_capture(monkeypatch, run):
    def boom(*a, **kw):
        raise FileNotFoundError("ps")
    monkeypatch.setattr(leftover, "_ps", REAL_PS)
    monkeypatch.setattr(leftover.subprocess, "run", boom)
    assert lines(run) == []


@pytest.mark.needs_host
def test_a_real_process_is_seen_and_ended(monkeypatch, run, tmp_path):
    """The real ps and the real kill, on a module of this test's own under the capture's name."""
    pkg = tmp_path / "site" / "ears" / "listen"
    pkg.mkdir(parents=True)
    (pkg.parent / "__init__.py").write_text("")
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text("import time; print('up', flush=True); time.sleep(60)")
    argv = room(run).split(" --source", 1)[1].split(" ")
    p = subprocess.Popen([sys.executable, "-m", "ears.listen", "capture", "--source", *argv[1:]],
                         env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONPATH": str(tmp_path / "site")},
                         cwd=tmp_path,
                         stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline() == "up\n"
        monkeypatch.setattr(leftover, "_ps", lambda: "".join(        # its own child alone, never the host's
            ln + "\n" for ln in REAL_PS().splitlines() if p.poll() is None and ln.split()[:1] == [str(p.pid)]))
        assert lines(run) == [f"keeper stopped listening to the room (pid {p.pid})"]
        assert p.wait(10) == -signal.SIGTERM
    finally:
        p.kill()
        p.wait(10)


# ---- services.uninstall ------------------------------------------------------------------------

def test_uninstall_ends_them_after_the_keeper_has_gone(fence, monkeypatch, capsys):  # noqa: F811
    order = []
    monkeypatch.setattr(services, "_gone_or_stuck",
                        lambda uid, labels, wait_s: order.append(("wait", list(labels), wait_s)) or [])
    m = Machine(monkeypatch, {71: room(services.keeper_run())})
    kill = m.kill
    monkeypatch.setattr(leftover, "_kill", lambda pid, sig: order.append(("kill", pid)) or kill(pid, sig))
    assert services.uninstall(["keeper"]) == 0
    assert [w[0] for w in order] == ["wait", "kill"] and services._label("keeper") in order[0][1]
    assert order[0][2] > 20                          # launchd's own wait before it kills a job
    assert "keeper stopped listening to the room (pid 71)" in capsys.readouterr().out


def test_a_keeper_launchd_will_not_let_go_exits_4_and_its_capture_is_ended(fence, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(services, "_gone_or_stuck", lambda uid, labels, wait_s: [labels[0]])
    m = Machine(monkeypatch, {70: KEEPER, 71: room(services.keeper_run())})
    assert services.uninstall(["keeper"]) == services.EXIT_LISTENS == 4
    said = capsys.readouterr()
    assert 71 not in m.procs and "of your own" not in said.out + said.err
    assert "keeper stopped listening to the room (pid 71)" in said.out and "launchd still has the keeper" in said.err


def test_one_that_still_listens_exits_4(fence, monkeypatch, capsys):  # noqa: F811
    Machine(monkeypatch, {71: room(services.keeper_run())}, {71: [signal.SIGTERM, signal.SIGKILL]})
    assert services.uninstall(["keeper"]) == 4
    assert "pid 71 still listens to the room" in capsys.readouterr().err


def test_uninstall_of_another_job_leaves_them(fence, monkeypatch):  # noqa: F811
    m = Machine(monkeypatch, {71: room(services.keeper_run()), 72: CALL})
    assert services.uninstall(["mouth", "mail"]) == 0
    assert m.sent == []


def test_a_dry_run_says_so_and_ends_none(fence, monkeypatch, capsys):  # noqa: F811
    m = Machine(monkeypatch, {71: room(services.keeper_run())})
    before = len(fence["calls"]["launchctl"])
    assert services.uninstall(["keeper"], dry_run=True) == 0
    assert "keeper would stop listening to the room (pid 71)" in capsys.readouterr().out
    assert m.sent == [] and len(fence["calls"]["launchctl"]) == before
