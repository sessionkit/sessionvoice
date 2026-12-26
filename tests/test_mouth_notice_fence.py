"""The suite-wide send fence (EARS-164 T4, EARS-381): outside tests/mouth, HOME is
not fenced, so a drop notice must not be able to mail anyone. tests/conftest.py
points $MOUTH_SENDMAIL (the command notices go through, now with `message send`'s
arguments) at a stub that ignores its argv, writes nothing and exits 75."""

import os
import subprocess
import sys
from pathlib import Path

REFUSE = Path(__file__).parent / "fixtures" / "refuse_sendmail.py"


def test_suite_default_sendmail_refuses(tmp_path):
    assert os.environ["MOUTH_SENDMAIL"].endswith(REFUSE.name)
    p = subprocess.run([sys.executable, str(REFUSE), "send", "ivy@x", "-s", "x", "-f", "-",
                        "--json"],
                       input=b"x\n", cwd=tmp_path, capture_output=True, timeout=10, check=False)
    assert p.returncode == 75 and list(tmp_path.iterdir()) == []


def test_a_notice_outside_the_mouth_fence_is_recorded_failed(tmp_path):
    import json

    from mouth import notice

    # its heard rows in tmp: the send's own row is written where the line's are
    item = {"utt": "u1", "text": "x", "notice_to": "ivy@" + notice._host(),
            "log_dir": str(tmp_path)}
    assert notice.dropped(item, {"reason": "error", "cut": True}) == \
        "pending ivy@" + notice._host()
    assert notice.drain(60)
    (row,) = [json.loads(x) for f in tmp_path.glob("heard_*.jsonl")
              for x in f.read_text().splitlines()]
    assert row["event"] == "notice" and row["outcome"] == "failed: message send exit 75"
