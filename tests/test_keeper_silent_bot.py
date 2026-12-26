"""A bot that gives no answer keeps its calls, so the room mic stays off while a call may be live.

call-ears asks every bot, once a second, which calls are live. On a busy Mac a bot in a call was
silent for some seconds. That was read as "no call": the room mic came on in the live call, for
about 10 s, three times in an hour. Only a bot that answers, or one that is gone (no socket, or one
that refuses), says that a call is over.

The bots here are real sockets in a temp dir, and the call ears they get are `false`: no test opens
a call or a microphone, and no argv here reads as a capture to a keeper that runs on this Mac.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests._shorttmp import short_tmp

ROOT = Path(__file__).resolve().parents[1]
KEEPER = ROOT / "keeper" / "ears-keeper.sh"
shells = pytest.mark.parametrize("sh", ["bash", "/bin/bash"])


class Bot:
    """A bot's ear leg. says: a list of calls; "silent" (takes the question, answers nothing);
    "closes"; or "late" (the bot's own reply when it read the question too late)."""

    def __init__(self, path: Path, says) -> None:
        self.path, self.says, self.held = path, says, []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen(100)
        self.sock.settimeout(0.05)
        self.up = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while self.up:
            try:
                c, _ = self.sock.accept()
            except OSError:
                continue
            c.recv(4096)
            if self.says == "silent":
                self.held.append(c)
                continue
            if self.says == "late":
                c.sendall(b'{"ok": false, "error": "bad header: TimeoutError"}\n')
            elif self.says != "closes":
                c.sendall(json.dumps({"ok": True, "calls": self.says}).encode() + b"\n")
            c.close()

    def dies(self) -> None:
        """The process ends: its socket's file stays, and refuses."""
        self.up = False
        self.thread.join()
        self.sock.close()
        for c in self.held:
            c.close()


@pytest.fixture
def bots(monkeypatch):
    d, made = Path(short_tmp("sb")), []

    def make(*says):
        made.extend(Bot(d / f"{len(made) + i}.sock", s) for i, s in enumerate(says))
        monkeypatch.setenv("EARS_CALL_SOCKS", ":".join(str(b.path) for b in made))
        return made

    yield make
    for b in made:
        if b.up:
            b.dies()
    shutil.rmtree(d)


@pytest.fixture
def ears(monkeypatch, tmp_path):
    monkeypatch.setenv("CALL_EARS_DIR", str(tmp_path / "ce"))
    loader = importlib.machinery.SourceFileLoader("call_ears_sb", str(ROOT / "keeper" / "call-ears"))
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("call_ears_sb", loader))
    loader.exec_module(m)
    return m


# -- what the bots say ------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["silent", "closes", "late"])
def test_no_answer_keeps_the_calls_of_the_last_one(ears, bots, capsys, how):
    [bot] = bots([5, 9])
    assert ears.live_calls() == {5, 9} and ears.unanswered() == set()
    assert capsys.readouterr().out == ""
    bot.says = how
    for _ in range(2):
        assert ears.live_calls() == {5, 9} and ears.unanswered() == {5, 9}
    bot.says = [9]      # one of them ended while it was silent
    for _ in range(2):
        assert ears.live_calls() == {9} and ears.unanswered() == set()
    log = capsys.readouterr().out.splitlines()
    assert [ln.split(" ", 1)[1].replace(str(bot.path), "BOT") for ln in log[:1]] \
        == ["BOT: no answer; its calls stay live: [5, 9]"]
    assert len(log) == 2 and log[1].endswith("s, now its calls are [9]"), log


@pytest.mark.parametrize("before", [[5], "silent"])
@pytest.mark.parametrize("file", ["stays", "goes", "is not named"])
def test_a_bot_that_is_gone_has_no_calls(ears, bots, monkeypatch, before, file):
    """It refuses, or its socket is not there, whether it answered to the end or fell silent first."""
    [bot] = bots([5])
    assert ears.live_calls() == {5}
    bot.says = before
    assert ears.live_calls() == {5}
    bot.dies()
    if file == "goes":
        bot.path.unlink()
    if file == "is not named":      # as the search that finds the sockets: an absent one is not listed
        monkeypatch.setattr(ears, "socks", lambda: [])
    assert ears.live_calls() == set() and ears.unanswered() == set()


def test_a_bot_silent_from_the_start_has_no_calls_and_holds_up_no_other(ears, bots, capsys):
    bots("silent", [7])
    for _ in range(2):
        assert ears.live_calls() == {7} and ears.unanswered() == set()
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_a_call_another_bot_answers_for_is_answered(ears, bots):
    """A call's number is its bot's own: two bots can have the same one."""
    first, _ = bots([5, 6], [5])
    assert ears.live_calls() == {5, 6}
    first.says = "silent"
    assert ears.live_calls() == {5, 6} and ears.unanswered() == {6}


# -- the call's ear ---------------------------------------------------------------------------

def _main(m, monkeypatch, answers, ends_at=99, has_ear=lambda loop: False):
    """Run main() over ANSWERS, one a loop. The first ear ends at loop ends_at, exit 1. has_ear(loop):
    call 7 has an ear that a call-ears before this one started. Returns the loops an ear started in,
    and what LIVE held after each loop."""
    loop, started, live = [-1], [], []      # main() asks once before its first loop

    def ask(_path):
        return answers[max(loop[0], 0)]

    def sleep(_s):
        live.append(m.LIVE.read_text().strip())
        loop[0] += 1
        if loop[0] == len(answers):
            m.STOP.touch()
            loop[0] -= 1

    def start(call):
        n = len(started)
        started.append(loop[0])
        return SimpleNamespace(returncode=1, poll=lambda: 1 if n == 0 and loop[0] >= ends_at else None,
                               terminate=lambda: None)

    monkeypatch.setattr(m, "socks", lambda: ["bot"])
    monkeypatch.setattr(m, "captured", lambda: {7} if has_ear(loop[0]) else set())
    monkeypatch.setattr(m, "ask", ask)
    monkeypatch.setattr(m, "start", start)
    monkeypatch.setattr(m, "time", SimpleNamespace(sleep=sleep, time=lambda: loop[0] * 100.0, strftime=time.strftime))
    loop[0] = 0
    m.main()
    return started, live


def test_an_ear_that_ends_in_the_silence_starts_when_the_bot_answers(ears, monkeypatch, capsys):
    """And it costs no try: here there are none to spend."""
    monkeypatch.setattr(ears, "RETRIES", 0)
    started, live = _main(ears, monkeypatch, [{7}, {7}, None, None, None, {7}, {7}], ends_at=3)
    assert started == [0, 5]
    assert set(live) == {"call:7"}
    out = capsys.readouterr().out
    assert out.count("call 7: ear down (exit 1), its bot gives no answer - again when it does") == 1


def test_a_call_that_ended_in_the_silence_gets_no_ear(ears, monkeypatch):
    started, live = _main(ears, monkeypatch, [{7}, {7}, None, None, None, set(), set()], ends_at=3)
    assert started == [0]
    assert live[4] == "call:7" and live[5:] == ["", ""]


def test_a_live_call_whose_bot_answers_spends_its_tries_as_before(ears, monkeypatch):
    monkeypatch.setattr(ears, "RETRIES", 0)
    started, _ = _main(ears, monkeypatch, [{7}] * 5, ends_at=2)
    assert started == [0]


@pytest.mark.parametrize("dies_at,want", [(4, [6]), (99, [])])
def test_an_ear_from_before_that_dies_in_the_silence_is_replaced(ears, monkeypatch, dies_at, want):
    """The keeper restarted in the call and left its ear be. One that lives through is still left be."""
    answers = [{7}, {7}, None, None, None, None, {7}, {7}, {7}]
    asked = []      # the process list, read at the start and when the silence ends, not every loop
    started, _ = _main(ears, monkeypatch, answers, has_ear=lambda loop: asked.append(loop) or loop < dies_at)
    assert started == want and asked == [0, 6]


def test_an_ear_from_before_is_found_when_the_bot_was_silent_at_the_start(ears, monkeypatch):
    """Nothing was known of the bot's calls then, so nothing was left be: no second ear beside it."""
    started, _ = _main(ears, monkeypatch, [None, None, {7}, {7}], has_ear=lambda loop: True)
    assert started == []


# -- the keeper's room rule -------------------------------------------------------------------

def _functions() -> str:
    s = KEEPER.read_text()
    return ('note() { echo "NOTE $*"; }\n' + s[s.index('conf_text=""'):s.index("# --- decisions")]
            + s[s.index("CAPTURE_PAT="):s.index("# --- end calls ---")])


def _sh(sh: str, tmp: Path, script: str, **env) -> str:
    if sh.startswith("/") and not Path(sh).exists():
        pytest.skip(f"no {sh}")
    (tmp / "ce").mkdir(exist_ok=True)
    e = dict(os.environ, EARS_CAPTURE_PAT="earstest-none", EARS_CALL_EARS_PAT="earstest-none",
             EARS_CONF=str(tmp / "ears.json"), CALL_EARS_DIR=str(tmp / "ce"), PY=sys.executable,
             LOGDIR=str(tmp), CALLS_PIDF=str(tmp / "call-ears.pid"))
    e.update(env)
    out = subprocess.run([sh, "-c", "set -uo pipefail\n" + _functions() + script], env=e, capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout


@shells
@pytest.mark.parametrize("pid,since,age,want", [
    ("$$", 900, 30, "call:5"),       # ours, it runs, and it wrote the file: slow, not down
    ("$$", 10, 30, ""),              # ours, but the file is from before it started
    ("$$", 900, 90, ""),             # ours, but no longer slow: it can't write, or it hangs
    ("999999", 900, 30, ""),         # ours has ended
    ('""', 900, 30, ""),             # we run none
])
def test_an_old_file_counts_while_the_call_ears_that_wrote_it_runs(sh, pid, since, age, want, tmp_path):
    (tmp_path / "ce").mkdir()
    live = tmp_path / "ce" / "live"
    live.write_text("call:5\n")
    os.utime(live, (time.time() - age,) * 2)
    out = _sh(sh, tmp_path, f"calls_pid={pid}; calls_since=$(( $(date +%s) - {since} )); call_live")
    assert out.strip() == want


@shells
@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_the_room_stays_off_while_the_bot_is_silent_and_comes_back_when_it_is_gone(sh, bots, tmp_path):
    """The real call-ears, as the keeper's child, on a real socket. Its ears are `false`, under a
    module name of the test's own."""
    [bot] = bots([5])
    tag = f"earstest{uuid.uuid4().hex[:8]}"
    fake = tmp_path / tag / "call-ears"
    fake.parent.mkdir()
    fake.write_text("import importlib.machinery as im, importlib.util as iu\n"
                    f"ld = im.SourceFileLoader('call_ears', {str(ROOT / 'keeper' / 'call-ears')!r})\n"
                    "m = iu.module_from_spec(iu.spec_from_loader('call_ears', ld)); ld.exec_module(m)\n"
                    f"m.MOD = '{tag}.listen'\nm.main()\n")
    (tmp_path / "ce").mkdir()

    def acts() -> None:     # the shell says when: a line in $T/go names what the bot does next
        for step, act in (("silent", lambda: setattr(bot, "says", "silent")), ("dies", bot.dies)):
            while not (tmp_path / step).exists():
                time.sleep(0.02)
            act()
            (tmp_path / f"{step}.done").touch()

    threading.Thread(target=acts, daemon=True).start()
    out = _sh(sh, tmp_path, '''
until_is() { local i=0; while [ "$(call_live)" != "$1" ] && [ $i -lt 80 ]; do i=$((i+1)); sleep 0.1; done; echo "now=$(call_live)"; }
bot() { touch "$T/$1"; while [ ! -e "$T/$1.done" ]; do sleep 0.05; done; }
calls_up; until_is call:5
bot silent; for i in 1 2 3 4 5 6 7 8; do sleep 0.5; echo "silent=$(call_live)"; done
bot dies; until_is ""; calls_down
''', T=str(tmp_path), EARS_CALL_EARS=str(fake), EARS_CALL_EARS_PAT=rf"{tag}/call-ears( |$)",
              EARS_CAPTURE_PAT=rf"{tag}\.listen capture", CALL_EARS_PY=shutil.which("false"))
    lines = [ln for ln in out.splitlines() if not ln.startswith("NOTE ")]
    assert lines == ["now=call:5"] + ["silent=call:5"] * 8 + ["now="], out


# -- why the room mic is back -----------------------------------------------------------------

def _loop_says() -> str:
    s = KEEPER.read_text()
    loop = s[s.index("while :; do"):]
    return loop[loop.index('  c="$(call_live)"'):loop.index('  if [ -n "$c" ]; then\n    if capture_running')]


@shells
@pytest.mark.parametrize("on,published,why,mail", [
    (True, "call:5", "room_on_call is on: the room mic is back, and the call goes on",
     "ears: room mic back on in a live call (room_on_call), "),
    (True, "", "the call ended: the room mic is back", "ears: room mic back on, the call ended, "),
    (False, "", "the call ended: the room mic is back", "ears: room mic back on, the call ended, "),
])
def test_the_room_mic_comes_back_with_the_reason_it_did(sh, on, published, why, mail, tmp_path):
    """The Settings page turned room_on_call on in a live call, and every line said "the call ended"."""
    (tmp_path / "ears.json").write_text('{"room_on_call": false}')
    (tmp_path / "ce").mkdir()
    (tmp_path / "ce" / "live").write_text("call:5\n")
    after = (f"printf '%s' '{json.dumps({'room_on_call': on})}' >\"$EARS_CONF\"; "
             f"echo '{published}' >\"$CALL_EARS_DIR/live\"\n")
    out = _sh(sh, tmp_path, 'mail_me() { echo "MAIL $1"; }; heard() { echo "HEARD $*" >&3; }; HEARD=heard; exec 3>&1\n'
              'last_c=""; seen=0; t=Mic\n' + _loop_says() + "echo ---\n" + after + _loop_says() + _loop_says())
    before, back = out.split("---\n")
    assert "HEARD write event room-off --device call:5 " in before
    heard, mails = ([ln for ln in back.splitlines() if ln.startswith(w)] for w in ("HEARD", "MAIL"))
    assert heard == [f"HEARD write event room-on --device Mic --text {why}"]
    [line] = mails
    assert line.startswith(f"MAIL {mail}") and len(line.removeprefix("MAIL ")) <= 69
    assert ("ended" in back) is (not published)
