"""Another user's mouth: with ``mail_to`` set, a line is mailed there, never played here.

One mouth per host: two players would share no queue, duck or barge-in. A seat whose mouth
is another user's sends each spoken line to that mouth's box by sessionmail's ``message
send``, as itself; the owner's mouth reads it as any mail from outside (``box.read``).
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Optional

from ears import envnames, message_bin

from . import voices as _voices

#: One plain address: ``local@host``, no whitespace, no angle brackets.
_PLAIN = re.compile(r"[^\s<>@]+@[^\s<>@]+")
SEND_TIMEOUT_S = 30


def mail_to(d: Optional[Path] = None) -> Optional[str]:
    """The address this user's lines are mailed to, or None: the mouth is this user's.

    ``$MOUTH_MAIL_TO``, else ``mail_to`` in the host settings file. Set but empty, the
    variable is an off switch and the file is not read. ValueError for a value that is
    not one plain address."""
    env = envnames.get("MOUTH_MAIL_TO")
    if env is not None:
        value = env.strip()
    else:
        v = _voices.settings(d).get("mail_to")
        value = v.strip() if isinstance(v, str) else ""
    if not value:
        return None
    if not _PLAIN.fullmatch(value):
        raise ValueError(f"mouth: mail_to {value} is not a plain address ($MOUTH_MAIL_TO, "
                         "else mail_to in the settings file)")
    return value


def headers(item: dict, *, voice_asked: bool, device_asked: bool, backend_asked: bool) -> dict:
    """ITEM's ``--header`` pairs. Voice, device and backend ride only when the caller asked
    for them; otherwise the owner's mouth picks each by its own order."""
    from .box import _OWN, FIELDS

    out = {"X-Mouth-Utt": str(item["utt"]), "X-Mouth-Order": str(time.time_ns()),
           "X-Mouth-Requested": repr(float(item["requested_t"]))}
    # a file, a log or a resume is this user's: none of them means anything to the owner
    # session is X-Session-From: `message send` writes it itself, from the sender, and
    # refuses a --header that names it
    skip = {"file", "start", "end", "resume_of", "log_dir", "mail_log", "session"}
    asked = {"voice": voice_asked, "device": device_asked, "backend": backend_asked}
    for k, h in FIELDS.items():
        v = item.get(k)
        if k in skip or not asked.get(k, True) or v is None:
            continue
        out[h] = str(v)
    drop = {"device_from", "mail_log", "log_root"}
    extras = {k: v for k, v in item.items()
              if k not in FIELDS and k not in _OWN and k not in drop
              and not k.startswith("_") and v is not None}
    if extras:
        out["X-Mouth-Extra"] = json.dumps(extras, ensure_ascii=True, separators=(",", ":"))
    return out


def _command() -> tuple[Optional[list], str]:
    """(``$MOUTH_SENDMAIL``, else sessionmail's ``message``, "") or (None, why not)."""
    from .notice import SENDMAIL_VAR, _resolve

    explicit = envnames.get(SENDMAIL_VAR)
    if explicit:
        cmd, why = _resolve(shlex.split(explicit))
        return cmd, "" if cmd else f"no message binary (${SENDMAIL_VAR}: {why})"
    found = message_bin.find()
    if found:
        return [found], ""
    return None, "no message binary (it is sessionmail's)"


def send(addr: str, item: dict, *, voice_asked: bool, device_asked: bool, backend_asked: bool,
         in_reply_to: Optional[str] = None, call_id: Optional[str] = None) -> dict:
    """Mail ITEM to ADDR as the caller; return it with ``mail_id`` and ``mailed_to``.

    ValueError when it did not go. Never a fallback to a local drop or player. The
    caller's environment is passed as it is: the mail goes out, and is signed, as them."""
    from .notice import SUBJECT_MAX, _sclip

    def failed(why: str) -> ValueError:
        return ValueError(f"mouth: line not mailed to {addr}: {why}")

    cmd, why = _command()
    if cmd is None:
        raise failed(why)
    argv = [*cmd, "send", addr, "-s", _sclip(item["text"], SUBJECT_MAX), "-f", "-",
            "--raw", "--no-shorten", "--json"]
    if in_reply_to:
        argv += ["-r", in_reply_to]
    if call_id:
        argv += ["--header", f"Call-ID: {call_id}"]
    for k, v in headers(item, voice_asked=voice_asked, device_asked=device_asked,
                        backend_asked=backend_asked).items():
        argv += ["--header", f"{k}: {v}"]
    try:
        r = subprocess.run(argv, input=(item["text"] + "\n").encode("utf-8"),
                           capture_output=True, timeout=SEND_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise failed(f"timed out after {SEND_TIMEOUT_S} s") from None
    except OSError as e:
        raise failed(f"{type(e).__name__}: {e}") from None
    try:
        out = json.loads(r.stdout.decode("utf-8", "replace"))
    except ValueError:
        out = None
    if not isinstance(out, dict):
        out = {}
    if r.returncode != 0 or out.get("sent") != "yes":
        said = ": ".join(str(out[k]) for k in ("kind", "message") if out.get(k))
        if not said:
            lines = r.stderr.decode("utf-8", "replace").strip().splitlines()
            said = f"exit {r.returncode}" + (f": {lines[-1]}" if lines else "")
        raise failed(said)
    item["mail_id"] = out.get("id")
    item["mailed_to"] = addr
    return item
