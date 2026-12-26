"""Who may make a line harder to cut: ``barge_permit`` in mouth.json (host-only).

``"any"`` (built-in), ``"none"``, or a list of seat names. The person always passes.
Not a security boundary: a seat can unset its own variables."""
from __future__ import annotations

import os
from typing import Mapping, Optional

from . import sender

PERMIT_KEY = "barge_permit"


class Refused(Exception):
    """A seat without barge permission asked for a harder-to-cut line or override."""


def caller_seat(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    env = os.environ if env is None else env
    for var in sender.IDENTITY_VARS:
        value = (env.get(var) or "").strip()
        if value:
            return sender.seat_name(value) or None
    return None


def seat_of_from(mail_from: Optional[str]) -> Optional[str]:
    local = str(mail_from or "").strip().split("@", 1)[0].strip()
    if not local or local.lower() == "mouth":
        return None
    if sender.fold(local) == sender.fold(sender._login()):
        return None
    return sender.seat_name(local) or None


def allowed(seat: Optional[str], settings: Optional[dict] = None) -> bool:
    if seat is None:
        return True
    if settings is None:
        from . import voices

        settings = voices.settings()
    try:
        value = settings.get(PERMIT_KEY)
    except AttributeError:
        return True
    if value == "none":
        return False
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return seat.lower() in {v.lower() for v in value}
    return True


def check(verb: str, env: Optional[Mapping[str, str]] = None, settings: Optional[dict] = None) -> None:
    seat = caller_seat(env)
    if not allowed(seat, settings):
        raise Refused(f"mouth {verb}: {seat} lacks barge permission (barge_permit in mouth.json)")


def harder(flag, scope_words) -> bool:
    if scope_words is None or scope_words == "off":   # the scope never cuts: nothing is harder
        return False
    from . import hold

    n, given = hold.line_barge_words({"barge_words": flag})   # every form a line plays: 5, "5", "Off"
    if not given:
        return False
    if n is None:           # off: never cut on a word count
        return True
    return n > scope_words


def gate_line(item: dict, scope_words, settings: Optional[dict] = None) -> dict:
    """Drop a harder-to-cut ``barge_words`` the line's sender may not set."""
    if "barge_words" in item and harder(item["barge_words"], scope_words) \
            and not allowed(seat_of_from(item.get("mail_from")), settings):
        item["barge_refused"] = str(item.pop("barge_words"))
    return item
