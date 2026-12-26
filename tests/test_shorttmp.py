import os
import tempfile

import pytest

from tests._shorttmp import short_tmp

GT = "/virt/gt"


@pytest.fixture
def vfs(monkeypatch):
    """A virtual filesystem: no real dir is made, so path lengths are ours."""
    s = type("S", (), {})()
    s.calls, s.live, s.removed, s.refuse = [], set(), [], set()
    monkeypatch.delenv("SESSIONVOICE_TEST_SHORT_DIR", raising=False)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: GT)
    monkeypatch.setattr(os, "makedirs", lambda p, exist_ok=False: None)

    def mk(suffix=None, prefix=None, dir=None):
        s.calls.append(dir)
        if dir in s.refuse:
            raise PermissionError(dir)
        d = f"{dir}/{prefix}abc123"
        s.live.add(d)
        return d

    def rm(p):
        s.live.discard(p)
        s.removed.append(p)
    monkeypatch.setattr(tempfile, "mkdtemp", mk)
    monkeypatch.setattr(os, "rmdir", rm)
    return s


def test_refused_tmp_falls_to_gettempdir(vfs):
    vfs.refuse.add("/tmp")
    d = short_tmp("zz-")
    assert vfs.calls == ["/tmp", GT]
    assert d == f"{GT}/zz-abc123"


def test_tmp_is_used_when_it_works(vfs):
    assert short_tmp("zz-") == "/tmp/zz-abc123"
    assert vfs.calls == ["/tmp"]


def test_override_is_tried_first(vfs, monkeypatch):
    monkeypatch.setenv("SESSIONVOICE_TEST_SHORT_DIR", "/virt/ov")
    d = short_tmp("zz-")
    assert vfs.calls == ["/virt/ov"]
    assert d == "/virt/ov/zz-abc123"


def test_too_long_is_skipped_and_removed(vfs, monkeypatch):
    long = "/virt/" + "x" * 90
    monkeypatch.setenv("SESSIONVOICE_TEST_SHORT_DIR", long)
    d = short_tmp("zz-")
    assert vfs.calls == [long, "/tmp"]
    assert vfs.removed == [f"{long}/zz-abc123"]
    assert d == "/tmp/zz-abc123"
    assert vfs.live == {d}


def test_none_fits_fails_naming_env_var(vfs, monkeypatch):
    monkeypatch.setenv("SESSIONVOICE_TEST_SHORT_DIR", "/virt/ov")
    with pytest.raises(pytest.fail.Exception, match="SESSIONVOICE_TEST_SHORT_DIR"):
        short_tmp("zz-", tail="s" * 200)
    assert vfs.live == set()
    assert len(vfs.removed) == 3
