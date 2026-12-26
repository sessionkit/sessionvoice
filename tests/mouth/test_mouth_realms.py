"""``realms``: another domain's senders may speak, and no more.

The operator block is stubbed by ``test_mouth_allowed_operator.py``'s ``session``
fixture: no test runs this host's ``session operator`` or reads its block.
"""
from __future__ import annotations

import json
from email.message import EmailMessage

import pytest

from ears import operator_config as oc
from mouth import box, notice

from tests import env_fence
from tests.mouth.test_mouth_allowed_operator import (  # noqa: F401 - fixtures
    ALLOW, CONFIGURED, HOST, UNCONFIGURED, _fresh, session)

REALM = "team.example.internal"
SENDER = f"dexter@{REALM}"
REALMS = "MOUTH_MAIL_REALMS"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """``settings(value)``: a host settings file whose ``realms`` is VALUE."""
    f = tmp_path / "settings.json"
    monkeypatch.setenv("MOUTH_SETTINGS", str(f))
    env_fence.delenv(monkeypatch, ALLOW)
    return lambda value: f.write_text(json.dumps({"realms": value}))


def test_the_env_beats_the_file_and_empty_is_none(settings, monkeypatch):
    settings(["filed.example"])
    assert box.realms() == ("filed.example",)
    monkeypatch.setenv(REALMS, "a.example, b.example,")
    assert box.realms() == ("a.example", "b.example")
    monkeypatch.setenv(REALMS, "")
    assert box.realms() == ()


def test_an_entry_is_folded_and_what_is_no_string_is_skipped(settings, monkeypatch):
    settings(["@TEAM.example.internal ", 7, None, "", " @ "])
    assert box.realms() == (REALM,)
    monkeypatch.setenv(REALMS, " @TEAM.example.internal ")
    assert box.realms() == (REALM,)
    assert box.in_realm("Dexter@Team.Example.Internal") and not box.in_realm(REALM)


@pytest.mark.parametrize("value", [REALM, {REALM: True}, 7, None])
def test_a_file_value_that_is_no_list_is_no_realm(settings, value):
    settings(value)
    assert box.realms() == ()


@pytest.mark.parametrize("block", [CONFIGURED, UNCONFIGURED], ids=["configured", "unconfigured"])
def test_a_listed_realm_may_speak_and_only_it(settings, session, block):
    session(block)
    assert not box.allowed(SENDER)   # nothing listed: refused, as before
    settings([REALM])
    assert box.allowed(SENDER)
    assert not box.allowed(f"dexter@x.{REALM}")
    assert not box.allowed(f"dexter@{REALM}.evil")


def test_allow_still_narrows_a_realm_sender(settings, session, monkeypatch):
    session(CONFIGURED)
    settings([REALM])
    monkeypatch.setenv(ALLOW, "other@host.example")
    assert not box.allowed(SENDER)
    monkeypatch.setenv(ALLOW, SENDER)
    assert box.allowed(SENDER)


def test_a_realm_sender_is_never_privileged(settings, session):
    session(CONFIGURED)
    settings([REALM])
    assert box.allowed(SENDER)
    assert not oc.is_privileged(SENDER, HOST)


def test_a_realm_sender_is_told_of_a_dropped_line(settings, session):
    session(CONFIGURED)
    assert notice._refuse(SENDER) == "not an address the mouth takes lines from"
    settings([REALM])
    assert notice._refuse(SENDER) is None


def read(tmp_path, **headers) -> dict:
    """An unsigned mail from the realm's sender, as the owner's mouth reads it."""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = SENDER, f"mouth@{HOST}", "hi"
    m["Message-ID"] = f"<1.test@{REALM}>"
    for k, v in headers.items():
        m[k.replace("_", "-")] = v
    m.set_content("hello")
    new = tmp_path / "maildir" / "new"
    new.mkdir(parents=True, exist_ok=True)
    (new / "1.test").write_bytes(bytes(m))
    return box.read(new / "1.test", tmp_path / "owner")


def test_a_realm_does_not_skip_the_signature_rule_for_now(tmp_path, settings, session):
    session(CONFIGURED)
    settings([REALM])
    got = read(tmp_path, X_Mouth_Priority="now")
    assert got["_allowed"] is True
    assert got["priority"] is None and got["_rank"] == box.DEFAULT_RANK


def test_a_realm_does_not_open_a_file(tmp_path, settings, session):
    session(CONFIGURED)
    settings([REALM])
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")
    got = read(tmp_path, X_Mouth_File=str(outside))
    assert got["_allowed"] is True
    assert "outside the sounds directory" in got["_untrusted"]
