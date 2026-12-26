"""CallSource: a live Delta call read as a mic, from a fake ear leg that speaks
a Delta bot's ear-leg protocol (probe; {"call": N} -> header, A frames, E)."""
import json
import os
import socket
import struct
import tempfile
import threading

import numpy as np
import pytest

from ears.listen.sources import FRAME_SAMPLES, CallSource, SourceError, open_source


def _serve(path, calls, frames, end=b"connection closed", rate=16000):
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(4)
    got = []

    def one(c):
        f = c.makefile("rb")
        hdr = json.loads(f.readline())
        got.append(hdr)
        if hdr.get("probe"):
            c.sendall((json.dumps({"ok": True, "calls": calls, "rate": rate}) + "\n").encode())
        elif hdr.get("call") in calls:
            c.sendall((json.dumps({"ok": True, "call": hdr["call"], "rate": rate}) + "\n").encode())
            for pcm in frames:
                c.sendall(b"A" + struct.pack(">I", len(pcm)) + pcm)
            if end is not None:
                c.sendall(b"E" + struct.pack(">I", len(end)) + end)
        else:
            c.sendall((json.dumps({"ok": False, "error": "not live", "calls": calls}) + "\n").encode())
        c.close()

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            one(c)

    threading.Thread(target=loop, daemon=True).start()
    return srv, got


@pytest.fixture
def sock():
    d = tempfile.mkdtemp(prefix="cs-")
    p = os.path.join(d, "call-ears.sock")
    yield p
    if os.path.exists(p):
        os.unlink(p)


def pcm(value, samples=320):  # the bot's frames: 20 ms at 16 kHz
    return (np.ones(samples, dtype="<i2") * value).tobytes()


def test_reads_his_audio_as_mic_frames_then_ends(sock):
    srv, got = _serve(sock, [1139], [pcm(i) for i in range(1, 7)])  # 6 x 320 = 1920 = 4 x 480
    try:
        src = CallSource(None, socks=[sock])
        assert (src.name, src.device, src.call) == ("call", "call:1139", 1139)
        out = list(src.frames())
        assert [len(f) for f in out] == [FRAME_SAMPLES] * 4
        assert int(out[0][0]) == 1 and int(out[-1][-1]) == 6   # in order, re-framed 20 ms -> 30 ms
        assert src.ended == "connection closed"
        assert got[0] == {"probe": True} and got[1] == {"call": 1139}
    finally:
        srv.close()


def test_call_n_must_be_live(sock):
    srv, _ = _serve(sock, [1139], [])
    try:
        with pytest.raises(SourceError, match="call 77"):
            CallSource(77, socks=[sock])
    finally:
        srv.close()


def test_no_ear_leg_is_a_clear_error():
    with pytest.raises(SourceError, match="no ear leg"):
        CallSource(None, socks=[])


def test_open_source_parses_call_specs(sock, monkeypatch):
    srv, _ = _serve(sock, [1120, 1139], [])
    monkeypatch.setenv("EARS_CALL_SOCKS", sock)
    try:
        assert open_source("call").device == "call:1139"      # the newest
        assert open_source("call:1120").device == "call:1120"
        with pytest.raises(SourceError, match="bad call spec"):
            open_source("call:x")
    finally:
        srv.close()


def test_a_dropped_connection_ends_the_source(sock):
    srv, _ = _serve(sock, [5], [pcm(1), pcm(2), pcm(3)], end=None)
    try:
        src = CallSource(5, socks=[sock])
        out = list(src.frames())
        assert len(out) == 2 and src.ended == "eof"           # 960 samples = 2 frames; the rest is < 1 frame
    finally:
        srv.close()


def _serve_raw(path, call, tail, hold_s=0.0):
    """An ear leg that sends ``tail`` (raw bytes) after the header, then holds the
    connection ``hold_s`` before it closes."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(4)
    done = threading.Event()

    def one(c):
        hdr = json.loads(c.makefile("rb").readline())
        if hdr.get("probe"):
            c.sendall((json.dumps({"ok": True, "calls": [call], "rate": 16000}) + "\n").encode())
        else:
            c.sendall((json.dumps({"ok": True, "call": call, "rate": 16000}) + "\n").encode() + tail)
            done.wait(hold_s)
        c.close()

    def loop():  # each connection on its own thread: a held one does not block the next
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(c,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return srv, done


def test_a_bad_frame_off_the_reader_thread_is_raised_on_the_frame_loops(sock):
    """The ear leg is read on its own thread; what goes wrong there is raised where the
    capture reads frames, after the good audio before it."""
    good = b"A" + struct.pack(">I", 960) + pcm(1, 480)
    srv, done = _serve_raw(sock, 5, good + b"X" + struct.pack(">I", 2) + b"\0\0")
    try:
        src = CallSource(5, socks=[sock])
        got = []
        with pytest.raises(SourceError, match="bad frame"):
            for f in src.frames():
                got.append(f)
        assert len(got) == 1 and src.ended is None
    finally:
        done.set()
        srv.close()


def test_a_call_that_goes_quiet_still_stalls(sock):
    """No audio for ``stall_s``: a SourceError on the frame loop's thread, as before the
    reader thread."""
    srv, done = _serve_raw(sock, 5, b"A" + struct.pack(">I", 960) + pcm(1, 480), hold_s=5.0)
    try:
        src = CallSource(5, socks=[sock], stall_s=0.3)
        with pytest.raises(SourceError, match="no audio"):
            list(src.frames())
    finally:
        done.set()
        srv.close()


def test_close_ends_a_frames_loop_waiting_on_the_reader(sock):
    """close() from another thread (a stop) while the frame loop waits on a quiet call:
    the reader sees the socket shut and ends the queue, with no error."""
    srv, done = _serve_raw(sock, 5, b"", hold_s=5.0)
    try:
        src = CallSource(5, socks=[sock], stall_s=5.0)
        out = []
        t = threading.Thread(target=lambda: out.append(list(src.frames())), daemon=True)
        t.start()
        threading.Timer(0.2, src.close).start()
        t.join(3.0)
        assert not t.is_alive() and out == [[]]
    finally:
        done.set()
        srv.close()


def test_close_ends_the_reader_thread_promptly_not_at_its_stall_timeout(sock):
    """close() on a quiet call ends the ear leg's reader within a poll, not after
    ``stall_s``: on macOS shutdown() does not always wake a waiting recv, and a reader
    left in it holds a socket close() has already closed. Ten trials, since a woken
    recv passes by luck."""
    srv, done = _serve_raw(sock, 5, b"", hold_s=30.0)
    try:
        for _ in range(10):
            src = CallSource(5, socks=[sock], stall_s=10.0)
            before = set(threading.enumerate())
            t = threading.Thread(target=lambda: list(src.frames()), daemon=True)
            t.start()
            reader = None
            for _ in range(500):  # bounded: a reader that never starts fails, not hangs
                reader = next((th for th in set(threading.enumerate()) - before
                               if th.name == "ear-leg-call:5"), None)
                if reader is not None:
                    break
                threading.Event().wait(0.01)
            assert reader is not None, "the ear leg's reader thread never started"
            src.close()
            t.join(2.0)
            reader.join(2.0)
            assert not t.is_alive() and not reader.is_alive()
    finally:
        done.set()
        srv.close()
