"""A ``message send`` that is slow on demand: it waits at a gate the test holds. Stdlib only.

Called as ``gated_sendmail.py GATE_DIR WHEN send TO ...`` with the body on stdin
(``$MOUTH_SENDMAIL`` names it with its first two arguments; the notice appends the
rest). It hands the send to ``fake_sendmail.py`` (which builds and "delivers" the
mail under ``$MOUTH_FAKE_MAIL_ROOT``), and waits at the gate:

- WHEN ``before``: it writes ``GATE_DIR/started``, waits for ``GATE_DIR/release``,
  and only then sends. Killed while it waits, nothing was delivered.
- WHEN ``after``: it sends first, writes ``GATE_DIR/started`` (the mail is in its
  box by then), and waits for ``GATE_DIR/release`` before it answers. A send that
  went out but is slow to say so.

Either way, once released it answers as the fake did (its stdout, its exit code):
a send that succeeds, however late. There is no clock in it: the gate is a file the
test writes. ``HANG_S`` is only a guard, so a stub a broken test left behind ends.
"""
import os
import subprocess
import sys
import time

HANG_S = 60.0
FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_sendmail.py")

gate, when, argv = sys.argv[1], sys.argv[2], sys.argv[3:]
body = sys.stdin.buffer.read()


def hold() -> None:
    with open(os.path.join(gate, "started"), "w") as f:
        f.write(str(os.getpid()))
    end = time.monotonic() + HANG_S
    while not os.path.exists(os.path.join(gate, "release")):
        if time.monotonic() > end:
            sys.exit(75)
        time.sleep(0.01)


def send() -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, FAKE, *argv], input=body, capture_output=True,
                          check=False)


if when == "before":
    hold()
    p = send()
else:
    p = send()
    hold()
sys.stdout.buffer.write(p.stdout)
sys.stderr.buffer.write(p.stderr)
sys.exit(p.returncode)
