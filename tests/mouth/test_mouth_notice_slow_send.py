"""A slow notice send: it never holds up the player, and only a real loss is a failure.

On a call, a barge-in cut's notice row read ``failed: message send timed out after
5.0s``. The cut worked; the notice did not arrive. ``message send`` can spend many
seconds before it delivers (it looks up the parent it replies to), and the mouth gave it
5 s, one try, on the player's own thread, and counted the timeout as a failed notice.
These tests pin what the mouth does now:

(a) one try gets ``SEND_TIMEOUT_S`` (30 s); a try that TIMES OUT is tried once more,
    with the same ``--message-id``; a refusal never is. A slow send that goes out is
    ``sent``, and the notice alert counts it as sent. Only a notice whose send gave up
    (both tries timed out, or it was refused) counts as failed, once.
(b) the send runs on its own thread, after the said row is written: the cut line's said
    row says ``pending <addr>`` at once, the next line plays while the send is held, and
    the ``event: notice`` row that says how the send ended comes after the said row.
(c) a process that leaves with a notice queued waits for it; one it could not start
    before its bound is a failed notice, with its row and its ERROR line.

No clock decides any of them. The stub (``fixtures/gated_sendmail.py``) waits at a gate
the test holds, so it is slow for exactly as long as the test says. Where a try must
time out, its clock is cut short while the stub is held (``_tries``), so the timeout is
certain. No real mail, no real mouth.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import mouth
from mouth import notice
from tests import env_fence
from test_mouth_notice import HOST, env, flag, mails, mkbox, rows, run_player, say, sends  # noqa: F401

GATED = Path(__file__).parent / "fixtures" / "gated_sendmail.py"
#: A drop, as player._said hands it to dropped(): the user's words cut a playing line.
CUT = {"reason": "barge-in", "cut": True, "played_s": 0.85, "cut_at_s": 0.85,
       "text_played_est": "one two", "underruns": 0}
ITEM = {"utt": "u1", "text": "Building it now, three steps to go.", "session": "s-test"}
ALERT3 = ("The mouth's notices are failing: 3 in a row did not go out, so agents are not "
          "told when their lines are cut or dropped. The mouth's log says why.")
#: A guard against a broken test, never a bound: every wait here ends on a file or a row.
CEILING_S = 30.0
#: A try's clock when the test needs it to time out: the stub is held, so any budget runs out.
SHORT_S = 0.05
#: What a try that timed out at the default budget says.
TIMED_OUT = f"failed: message send timed out after {notice.SEND_TIMEOUT_S:.1f}s"


def _until(pred, what: str):
    end = time.monotonic() + CEILING_S
    while True:
        got = pred()
        if got:
            return got
        assert time.monotonic() < end, f"never: {what}"
        time.sleep(0.01)


@pytest.fixture
def gate(env, monkeypatch, tmp_path):
    """The stub as ``$MOUTH_SENDMAIL``, its gate shut. gate.use(when) points the notice at
    it (``before`` or ``after`` its delivery); gate.release() opens it; gate.started()
    says the stub is waiting at it."""
    g = tmp_path / "gate"
    g.mkdir()
    mkbox(env, "s-test")

    def use(when: str) -> None:
        monkeypatch.setenv("MOUTH_SENDMAIL", shlex.join([sys.executable, str(GATED), str(g), when]))

    def release() -> None:
        (g / "release").write_text("")

    def started() -> bool:
        return (g / "started").exists()

    def reset() -> None:
        for p in (g / "started", g / "release"):
            p.unlink(missing_ok=True)

    yield SimpleNamespace(dir=g, use=use, release=release, started=started, reset=reset)
    release()   # a stub still waiting ends at once


@pytest.fixture
def alerting(env, monkeypatch, tmp_path):
    """The notice alert on (the fence turns it off), a stub speaker, an endless budget."""
    monkeypatch.setenv("MOUTH_NOTICE_ALERT", "speak")
    env_fence.delenv(monkeypatch, "MOUTH_NOTICE_ALERT_AFTER")
    monkeypatch.setenv("MOUTH_SETTINGS", str(tmp_path / "mouth.json"))
    monkeypatch.setattr(notice, "BURST_BUDGET_S", 1e9)
    said: list = []

    def stub(text):
        said.append(text)
        return True, f"a1e7{len(said) - 1:08x}"

    monkeypatch.setattr(notice, "_say_alert", stub)
    return said


def _tries(monkeypatch, short: int, before_try=None) -> list:
    """``notice``'s ``subprocess.run``, with the clock of its first SHORT tries cut to
    ``SHORT_S`` (the stub is held, so they time out for certain) and later tries left
    whole. BEFORE_TRY(n) runs before try n (1-based). Returns the argv of every try."""
    real = subprocess
    argvs: list = []

    def run(args, *, timeout=None, **kw):
        argvs.append(list(args))
        n = len(argvs)
        if before_try is not None:
            before_try(n)
        try:
            return real.run(args, timeout=SHORT_S if n <= short else timeout, **kw)
        except real.TimeoutExpired as e:   # as the caller's own clock would have said
            raise real.TimeoutExpired(e.cmd, timeout) from None

    monkeypatch.setattr(notice, "subprocess",
                        SimpleNamespace(run=run, TimeoutExpired=real.TimeoutExpired))
    return argvs


def _ended(utt: str) -> dict:
    """The ``event: notice`` row of UTT, once its send has run (no log_dir: the default log)."""
    from ears import heard

    assert notice.drain(CEILING_S)
    got = [r for r in rows(heard.log_dir()) if r["kind"] == "event"
           and r.get("event") == "notice" and r.get("utt") == utt]
    assert len(got) == 1, got
    return got[0]


# -- (a) a try's budget, one retry after a timeout, and what counts --------------------

def test_one_try_has_thirty_seconds_and_a_timeout_is_tried_once_more():
    """The budget the incident's 5 s became, and the one retry."""
    assert notice.SEND_TIMEOUT_S == 30.0
    assert notice.SEND_TRIES == 2
    assert notice.EXIT_WAIT_S >= notice.SEND_TRIES * notice.SEND_TIMEOUT_S


def test_a_try_that_times_out_is_tried_again_with_the_same_id_and_goes_out(
        env, gate, alerting, monkeypatch, capsys):
    """Held before it delivers, the first try times out and is killed (nothing went out);
    the second, its gate open, goes out. The row is pending, the notice ends ``sent``
    after 2 tries, both tries carry ONE Message-ID, and the alert counts it as sent."""
    gate.use("before")
    argvs = _tries(monkeypatch, short=1, before_try=lambda n: n == 2 and gate.release())
    assert notice.dropped(dict(ITEM), dict(CUT)) == f"pending s-test@{HOST}"
    end = _ended("u1")
    assert (end["outcome"], end["attempts"], end["to"]) == (f"sent s-test@{HOST}", 2,
                                                          f"s-test@{HOST}")
    assert len(argvs) == 2
    assert flag(argvs[0], "--message-id") == flag(argvs[1], "--message-id")
    assert len(mails(env, "s-test")) == 1
    err = capsys.readouterr().err
    assert "trying once more with the same Message-ID" in err
    assert "mouth: ERROR" not in err
    assert alerting == []
    assert (env.d / notice.ALERT_FILE).read_text() == '{"failed": 0, "alerted": false}'


def test_a_notice_whose_tries_both_time_out_is_one_failed_notice(env, gate, alerting,
                                                                 monkeypatch, capsys):
    """Both tries held and killed: ONE failed notice, one ERROR line, one count."""
    gate.use("before")
    argvs = _tries(monkeypatch, short=2)
    assert notice.dropped(dict(ITEM), dict(CUT)) == f"pending s-test@{HOST}"
    end = _ended("u1")
    assert (end["outcome"], end["attempts"]) == (TIMED_OUT, 2)
    assert len(argvs) == 2 and mails(env, "s-test") == []
    assert capsys.readouterr().err.count("mouth: ERROR: notice to s-test") == 1
    assert (env.d / notice.ALERT_FILE).read_text() == '{"failed": 1, "alerted": false}'


def test_a_refusal_is_never_tried_again(env, alerting, monkeypatch):
    """``message send`` said no: one try, one failed notice."""
    mkbox(env, "s-test")
    monkeypatch.setenv("MOUTH_FAKE_SENDMAIL_EXIT", "75")
    assert notice.dropped(dict(ITEM), dict(CUT)) == f"pending s-test@{HOST}"
    end = _ended("u1")
    assert end["outcome"].startswith("failed: message send exit 75") and end["attempts"] == 1
    assert len(sends(env)) == 1
    assert (env.d / notice.ALERT_FILE).read_text() == '{"failed": 1, "alerted": false}'


def test_slow_sends_that_go_out_are_counted_sent_and_never_alert(env, gate, alerting):
    """Three sends in a row that deliver and then are slow to answer: each is held until
    the test lets it answer. All three are sent, and the alert says nothing."""
    gate.use("after")
    for i in range(3):
        gate.reset()
        assert notice.dropped(dict(ITEM, utt=f"u{i}"), dict(CUT)) == f"pending s-test@{HOST}"
        _until(gate.started, "the stub delivered and is holding its answer")
        gate.release()
        end = _ended(f"u{i}")
        assert (end["outcome"], end["attempts"]) == (f"sent s-test@{HOST}", 1)
    assert len(mails(env, "s-test")) == 3
    assert alerting == []
    assert (env.d / notice.ALERT_FILE).read_text() == '{"failed": 0, "alerted": false}'


def test_three_notices_lost_in_a_row_still_speak_the_alert(env, gate, alerting, monkeypatch):
    """A real loss is still loud: three notices whose tries all time out are three failed
    notices, and the alert speaks once."""
    gate.use("before")
    _tries(monkeypatch, short=6)
    for i in range(3):
        notice.dropped(dict(ITEM, utt=f"u{i}"), dict(CUT))
    assert notice.drain(CEILING_S)
    assert alerting == [ALERT3]
    assert (env.d / notice.ALERT_FILE).read_text() == '{"failed": 3, "alerted": true}'
    assert mails(env, "s-test") == []


# -- (b) the send runs off the player's thread ------------------------------------------

def test_a_barge_in_cut_is_recorded_and_the_next_line_plays_while_its_notice_is_held(
        env, gate, monkeypatch):
    """A line plays; the user's words cut it (``stop barge-in``, the queue kept); its
    notice's send is held. While it is held, the cut line's said row is written
    (``notice: pending``) and the next line plays to its end. Once the send answers, its
    ``event: notice`` row follows the said row."""
    gate.use("before")
    a = say("word " * 20)                  # ~6.7 s of silence: it is cut long before its end
    b = say("the next line")
    th = run_player(env.d, idle=0.5)

    def kinds(utt):
        return [r["kind"] for r in rows(env.logs) if r.get("utt") == utt]

    _until(lambda: "saying" in kinds(a["utt"]), "the first line is playing")
    mouth.stop("barge-in", flush=False)
    _until(gate.started, "the cut line's notice is being sent")

    # held: the cut line is recorded and the next line plays all the same
    _until(lambda: "said" in kinds(b["utt"]), "the next line played while the send was held")
    got = {(r["kind"], r["utt"]): r for r in rows(env.logs)}
    cut = got[("said", a["utt"])]
    assert cut["cut"] is True and cut["reason"] == "barge-in"
    assert cut["notice"] == f"pending s-test@{HOST}"
    assert got[("said", b["utt"])]["reason"] == "done"
    assert cut["seq"] < got[("saying", b["utt"])]["seq"]
    assert not [r for r in rows(env.logs) if r.get("event") == "notice"]   # still held
    assert mails(env, "s-test") == []

    gate.release()
    th.join(CEILING_S)
    assert not th.is_alive()
    (end,) = [r for r in rows(env.logs) if r.get("event") == "notice"]
    assert end["utt"] == a["utt"] and end["source"] == "mouth"
    assert (end["outcome"], end["attempts"]) == (f"sent s-test@{HOST}", 1)
    assert end["seq"] > cut["seq"]
    assert [m["Mouth-Utt"] for m in mails(env, "s-test")] == [a["utt"]]


def test_the_burst_lock_is_free_while_a_send_is_held(env, gate):
    """A held send holds no lock a decision needs: another drop is decided at once."""
    gate.use("before")
    assert notice.dropped(dict(ITEM), dict(CUT)) == f"pending s-test@{HOST}"
    _until(gate.started, "the first notice is being sent")
    assert not notice._BUDGET.lock.locked()
    assert notice.dropped(dict(ITEM, utt="u2"), dict(CUT)) == f"pending s-test@{HOST}"
    gate.release()
    assert _ended("u1")["outcome"] == _ended("u2")["outcome"] == f"sent s-test@{HOST}"


# -- (c) a queued notice is not lost when its process leaves ------------------------------

def test_a_process_that_leaves_waits_for_its_queued_notice(env, gate, tmp_path):
    """A process (``mouth retract`` or ``again``, a player at its idle exit) queues a
    notice and returns: it is still there, waiting, while the send is held, and the
    notice goes out before it ends."""
    gate.use("before")
    code = textwrap.dedent(f"""
        from mouth import notice
        print(notice.dropped({dict(ITEM)!r}, {dict(CUT)!r}), flush=True)
    """)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=dict(os.environ))
    try:
        _until(gate.started, "the child's notice is being sent")
        assert p.poll() is None                      # it has not left: it waits for the send
        gate.release()
        out, err = p.communicate(timeout=CEILING_S)
    finally:
        if p.poll() is None:
            p.kill()
            p.communicate()
    assert p.returncode == 0, err
    assert out.decode().strip() == f"pending s-test@{HOST}"
    assert [m["Mouth-Utt"] for m in mails(env, "s-test")] == ["u1"]
    end = _ended_in_log("u1")
    assert (end["outcome"], end["attempts"]) == (f"sent s-test@{HOST}", 1)


def _ended_in_log(utt: str) -> dict:
    from ears import heard

    (end,) = [r for r in rows(heard.log_dir()) if r.get("event") == "notice"
              and r.get("utt") == utt]
    return end


def test_a_notice_still_queued_past_the_exit_bound_is_a_loud_failure(env, gate, alerting,
                                                                     monkeypatch, capsys):
    """Past ``EXIT_WAIT_S``: the notice being sent is named (it may yet go out), and one
    not started is a failed notice, with its row, its ERROR line and its count."""
    gate.use("before")
    monkeypatch.setattr(notice, "EXIT_WAIT_S", 0.0)
    notice.dropped(dict(ITEM), dict(CUT))
    _until(gate.started, "the first notice is being sent")
    notice.dropped(dict(ITEM, utt="u2"), dict(CUT))
    notice._at_exit()
    err = capsys.readouterr().err
    assert f"mouth: ERROR: notice to s-test@{HOST} {notice.EXITED}" in err
    assert "may yet go out" in err
    assert _ended_in_log("u2")["outcome"] == notice.EXITED
    assert (env.d / notice.ALERT_FILE).read_text() == '{"failed": 1, "alerted": false}'
    gate.release()
    assert _ended("u1")["outcome"] == f"sent s-test@{HOST}"
