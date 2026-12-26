"""`ears services` on Linux (ears.speech_linux): the speech server as a unit of the user's systemd.

Against a fake systemd that, as the real one, knows a unit's file only from its last
daemon-reload, and a fake uv and fake models: nothing here starts, fetches or builds. What the
text must be for the real systemd was tried on systemd 255 (sessionphone's systemd.py)."""
import hashlib
import http.server
import json
import shutil
import subprocess
import sys
import threading

import pytest

from ears import cli, lightmodels, lightspeech, services, speech
from ears import speech_linux as sl

SMALL = (lightmodels.Model("one.onnx", "https://x/one", 3, "-"), lightmodels.Model("two/v.bin", "https://x/two", 5, "-"))
MACS = "mouth, keeper, mail, sounds"


class Systemd:
    """`systemctl --user` with one unit's state. FILE is what the last daemon-reload read; BAD
    answers a verb with a failure; SERVES is what the unit's start puts on the port."""

    def __init__(self, port):
        self.port, self.file, self.state, self.enabled, self.bad, self.calls = port, None, "inactive", False, {}, []
        self.serves = sl.OURS

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] in self.bad:
            return subprocess.CompletedProcess(args, 1, "", self.bad[args[0]] + "\nSee the journal.\n")
        if args[0] == "daemon-reload":
            self.file = sl.unit_path().read_text() if sl.unit_path().exists() else None
        elif args[0] == "show":
            pid = "4242" if self.state == "active" else "0"
            return subprocess.CompletedProcess(args, 0, f"MainPID={pid}\nExecMainStatus=1\nActiveState={self.state}\n", "")
        elif args[0] == "stop":
            self.state, self.port["on"] = "inactive", None
        elif args[0] in ("enable", "restart") and self.file is None:
            return subprocess.CompletedProcess(args, 1, "", f"Unit {args[1]} does not exist.\n")
        elif args[0] == "restart":
            self.state, self.port["on"] = "active", self.serves
        elif args[0] in ("enable", "disable"):
            self.enabled = args[0] == "enable"
        return subprocess.CompletedProcess(args, 0, "", "")

    def verbs(self):
        return [c[0] for c in self.calls if c[0] not in ("show", "show-environment")]


@pytest.fixture
def box(monkeypatch, tmp_path):
    """A Linux computer with systemd and uv, and nothing of ours on it."""
    port = {"on": None}
    b = type("Box", (), {})()
    b.home, b.port, b.systemd, b.uv, b.fetched = tmp_path, port, Systemd(port), [], []
    b.tools = {"systemctl", "uv"}
    for name in ("XDG_CONFIG_HOME", "EARS_SPEECH_HOME", "EARS_SPEECH_PY", "EARS_SPEECH_PORT", "EARS_NO_PREFETCH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda cmd, *a, **k: f"/bin/{cmd}" if cmd in b.tools else None)
    monkeypatch.setattr(services, "LOGS", tmp_path / "log")
    monkeypatch.setattr(sl, "_systemctl", b.systemd)
    monkeypatch.setattr(sl, "on_port", lambda p: port["on"])
    monkeypatch.setattr(sl, "holder", lambda p: "pid 9, python")
    monkeypatch.setattr(sl, "LINGERS", tmp_path / "linger")
    monkeypatch.setattr(sl, "WAIT_S", 0)
    monkeypatch.setattr(lightmodels, "MODELS", SMALL)
    monkeypatch.setattr(lightmodels, "missing", lambda folder, models=SMALL: [m for m in models if not (folder / m.name).exists()])

    def fetch(folder, say, models):
        for m in models:
            b.fetched.append(m.name)
            (folder / m.name).parent.mkdir(parents=True, exist_ok=True)
            (folder / m.name).write_bytes(b"x" * m.size)
            say(m, m.size)
    monkeypatch.setattr(lightmodels, "fetch", fetch)

    def uv(argv):
        b.uv.append([str(a) for a in argv])
        if argv[1] == "venv":
            (argv[-1] / "bin").mkdir(parents=True)
            (argv[-1] / "bin/python").touch()
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(services, "_speech_sh", uv)
    b.data = tmp_path / ".local/share/ears/speech"
    b.unit = tmp_path / ".config/systemd/user" / sl.UNIT
    return b


def run(capsys, *argv):
    rc = cli.main(["services", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def nothing_written(box):
    return not box.data.exists() and not box.unit.exists() and not box.uv and not box.fetched and not box.systemd.verbs()


# --- the unit ---------------------------------------------------------------------------------

def test_the_unit_whole(box, monkeypatch):
    monkeypatch.setattr(sl.codestamp, "stamp", lambda: "0.4.0+abc")
    code = str(sl.Path(sl.__file__).with_name("lightrun.py"))
    lock = hashlib.sha256(services._speech_file("requirements-linux.lock").read_bytes()).hexdigest()[:12]
    assert sl.unit_text() == f"""\
[Unit]
Description=Session Kit speech 0.4.0+abc, libraries {lock}
StartLimitIntervalSec=0

[Service]
Type=exec
ExecStart="{box.data}/venv/bin/python" "-I" "{code}" "--models" "{box.data}/models" "--port" "8890"
Restart=always
RestartSec=5
TimeoutStopSec=20
StandardOutput=append:{box.home}/log/ears-speech.log
StandardError=append:{box.home}/log/ears-speech.log

[Install]
WantedBy=default.target
"""


def test_a_percent_and_a_dollar_in_a_path(box, monkeypatch):
    """%% is a percent sign everywhere; $$ is a dollar in an argument, and stays two in the
    program and in a log's path."""
    monkeypatch.setenv("EARS_SPEECH_HOME", "/a b/50%$x")
    monkeypatch.setattr(services, "LOGS", sl.Path("/l %$"))
    text = sl.unit_text()
    assert 'ExecStart="/a b/50%%$x/venv/bin/python" ' in text and '"/a b/50%%$$x/models"' in text
    assert "StandardOutput=append:/l %%$/ears-speech.log\n" in text


@pytest.mark.parametrize("folder", ['/a"b', "/a'b", "/a\\b", "/a\nb"], ids=repr)
def test_a_path_no_unit_can_carry_is_refused_before_anything(box, monkeypatch, capsys, folder):
    monkeypatch.setenv("EARS_SPEECH_HOME", folder)
    rc, _, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and "systemd cannot use the path" in err and len(err.splitlines()) == 1
    assert nothing_written(box)


def test_the_units_folder_follows_xdg(box, monkeypatch, tmp_path):
    assert sl.unit_path() == box.unit
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    assert sl.unit_path() == tmp_path / "c/systemd/user" / sl.UNIT
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")        # the XDG rule: not absolute, not used
    assert sl.unit_path() == box.unit


# --- install ----------------------------------------------------------------------------------

def test_install_on_an_empty_computer(box, capsys):
    rc, out, err = run(capsys, "install", "--only", "speech")
    assert (rc, err) == (0, "")
    venv, install = box.uv
    assert venv == ["/bin/uv", "venv", "--python", "3.12", str(box.data / "venv")]
    assert install[:8] == ["/bin/uv", "pip", "install", "--python", str(box.data / "venv/bin/python"),
                           "--require-hashes", "--only-binary", ":all:"]
    assert install[8] == "-r" and install[9].endswith("requirements-linux.lock")
    assert box.fetched == ["one.onnx", "two/v.bin"]
    assert box.unit.read_text() == sl.unit_text() == box.systemd.file
    assert box.systemd.verbs() == ["daemon-reload", "enable", "restart"] and box.systemd.enabled
    assert (box.home / "log").is_dir()                       # systemd makes the log, not its folder
    assert "8 B of 8 B" in out and "answers on http://127.0.0.1:8890" in out and "enable-linger" in out


def test_a_second_install_changes_nothing(box, capsys):
    run(capsys, "install", "--only", "speech")
    box.fetched.clear(), box.systemd.calls.clear()
    rc, out, _ = run(capsys, "install", "--only", "speech")
    assert rc == 0 and "not restarted" in out
    assert box.fetched == [] and box.systemd.verbs() == [] and [c[1] for c in box.uv] == ["venv", "pip", "pip"]


@pytest.mark.parametrize("why", ["new code", "new lock", "stopped"])
def test_an_install_after_a_change_restarts_it(box, capsys, monkeypatch, why):
    run(capsys, "install", "--only", "speech")
    box.systemd.calls.clear()
    if why == "new code":
        monkeypatch.setattr(sl.codestamp, "stamp", lambda: "9+new")
    elif why == "new lock":
        (box.home / "new.lock").write_text("onnxruntime==9\n")
        monkeypatch.setattr(services, "_speech_file", lambda name: box.home / "new.lock")
    else:
        box.systemd("stop", sl.UNIT)
    assert run(capsys, "install", "--only", "speech")[0] == 0
    assert box.systemd.verbs()[-3:] == ["daemon-reload", "enable", "restart"]
    assert box.systemd.file == sl.unit_text()


def test_only_what_is_missing_is_fetched(box, capsys):
    (box.data / "models").mkdir(parents=True)
    (box.data / "models/one.onnx").write_bytes(b"xxx")
    run(capsys, "install", "--only", "speech")
    assert box.fetched == ["two/v.bin"]


def test_a_venv_cut_short_is_built_again(box, capsys):
    (box.data / "venv").mkdir(parents=True)
    assert run(capsys, "install", "--only", "speech")[0] == 0
    assert "--clear" in box.uv[0]


def test_a_bare_install_is_speech_and_says_what_is_for_a_mac(box, capsys):
    rc, out, err = run(capsys, "install")
    assert (rc, err) == (0, "") and out.splitlines()[0] == f"{MACS}: for a Mac so far. Speech alone is installed"
    assert box.unit.exists()


@pytest.mark.parametrize("verb", ["install", "uninstall"])
def test_the_macs_services_alone_are_refused(box, capsys, verb):
    rc, out, err = run(capsys, verb, "--only", "mouth,sounds")
    assert (rc, out) == (2, "")
    assert err == f"ears services {verb}: REFUSED: mouth, sounds: for a Mac so far. On Linux there is speech\n"
    assert nothing_written(box)


def test_a_server_of_ours_run_by_hand_is_used(box, capsys):
    box.port["on"] = sl.OURS
    rc, out, _ = run(capsys, "install", "--only", "speech")
    assert rc == 0 and "pid 9, python" in out and "nothing is installed" in out and nothing_written(box)


@pytest.mark.parametrize("loaded", [False, True])
def test_another_program_on_the_port_is_named_and_left(box, capsys, loaded):
    box.port["on"], box.systemd.state = "pid 9, nginx", "activating" if loaded else "inactive"
    rc, _, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and ":8890 is held by pid 9, nginx" in err and nothing_written(box)


def test_no_uv(box, capsys):
    box.tools.discard("uv")
    rc, _, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and "no uv on PATH" in err and nothing_written(box)


def test_a_python_of_his_own_is_not_built(box, capsys, monkeypatch):
    monkeypatch.setenv("EARS_SPEECH_PY", str(box.home / "py"))
    rc, _, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and "no such python" in err and nothing_written(box)
    (box.home / "py").touch()
    assert run(capsys, "install", "--only", "speech")[0] == 0
    assert box.uv == [] and f'ExecStart="{box.home}/py"' in box.unit.read_text()


@pytest.mark.parametrize("off", [["--no-prefetch"], []])
def test_no_prefetch_is_refused_while_a_model_is_missing(box, capsys, monkeypatch, off):
    if not off:
        monkeypatch.setenv("EARS_NO_PREFETCH", "1")
    rc, _, err = run(capsys, "install", "--only", "speech", *off)
    assert rc == 2 and "one.onnx, two/v.bin" in err and nothing_written(box)


def test_no_room(box, capsys, monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", lambda p: type("D", (), {"free": sl.VENV_SIZE + 7})())
    rc, _, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and "200 MB are needed" in err and nothing_written(box)


def test_a_failed_build_starts_nothing(box, capsys, monkeypatch):
    monkeypatch.setattr(services, "_speech_sh", lambda argv: subprocess.CompletedProcess(argv, 1, "", "a\nno wheel\n"))
    rc, _, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and err.endswith("failed: no wheel\n") and not box.fetched and not box.unit.exists()


def test_a_failed_fetch_starts_nothing_and_says_it_goes_on(box, capsys, monkeypatch):
    def fetch(*a):
        raise lightmodels.NotFetched("one.onnx: reset, 1 of 3 bytes")
    monkeypatch.setattr(lightmodels, "fetch", fetch)
    rc, _, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and "1 of 3 bytes" in err and "goes on from there" in err and not box.unit.exists()


@pytest.mark.parametrize("how", ["none", "silent"])
def test_without_systemd_the_rest_is_made_and_the_command_said(box, capsys, how):
    if how == "none":
        box.tools.discard("systemctl")
    else:
        box.systemd.bad["show-environment"] = "Failed to connect to bus: No medium found"
    rc, _, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and box.fetched and not box.unit.exists() and box.systemd.verbs() == []
    assert ("there is no systemd here" if how == "none" else "No medium found") in err
    assert f"{box.data}/venv/bin/python -I " in err and err.count("\n") == 1


@pytest.mark.parametrize("verb", ["daemon-reload", "enable", "restart"])
def test_systemd_refuses(box, capsys, verb):
    box.systemd.bad[verb] = "Access denied."
    rc, _, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and f"systemctl --user {verb}" in err and err.endswith("Access denied\n")


def test_a_server_that_never_answers_is_a_failure(box, capsys):
    box.systemd.serves = None
    (box.home / "log").mkdir()
    (box.home / "log/ears-speech.log").write_text("old\nlightspeech: not started: Boom\n\n")
    rc, out, err = run(capsys, "install", "--only", "speech")
    assert rc == 2 and "does not answer on :8890" in err and err.endswith("lightspeech: not started: Boom\n")
    assert "answers on http" not in out and box.unit.exists()


def test_a_login_that_lingers_is_not_told_of_it(box, capsys):
    (box.home / "linger").mkdir()
    (box.home / "linger" / sl.getpass.getuser()).touch()
    assert "enable-linger" not in run(capsys, "install", "--only", "speech")[1]


def test_a_dry_run_writes_nothing(box, capsys):
    rc, out, _ = run(capsys, "install", "--dry-run")
    assert rc == 0 and nothing_written(box)
    assert "would build" in out and "would fetch 8 B" in out and sl.unit_text() in out


# --- status and uninstall ---------------------------------------------------------------------

def test_status_says_each_state(box, capsys):
    def said():
        rc, out, err = run(capsys, "status")
        assert (rc, err) == (0, "") and out.splitlines()[-1] == f"stt, {MACS.replace('mail', 'mail, speakers')}, talk: for a Mac so far"
        return out.splitlines()[:2]
    where = box.data / "models"
    assert said() == ["speech not installed", f"models 0 of 2 in {where}"]
    run(capsys, "install", "--only", "speech")
    assert said() == ["speech pid 4242, answers on :8890", f"models 2 of 2 in {where}"]
    (where / "one.onnx").write_bytes(b"x")                   # cut short
    box.port["on"], box.systemd.state = None, "activating"
    assert said() == ["speech starts again: it ended with 1, does not answer on :8890: see "
                      f"{box.home}/log/ears-speech.log", f"models 1 of 2 in {where}"]
    box.systemd.state, box.port["on"] = "failed", "pid 9, nginx"
    assert said()[0] == "speech installed, NOT loaded; :8890 is held by pid 9, nginx"
    assert box.systemd.verbs() == ["daemon-reload", "enable", "restart"]     # status only looks


def test_status_is_one_write(box, monkeypatch):
    """`ears services status | head -1` closes the pipe after a line: a second write would end
    in a traceback."""
    class Out:
        wrote = []

        def write(self, text):
            self.wrote.append(text)

        def flush(self):
            pass
    monkeypatch.setattr(sys, "stdout", Out())
    assert sl.status() == 0
    assert [w for w in Out.wrote if w != "\n"] == ["".join(Out.wrote).rstrip("\n")]


def test_uninstall_stops_it_and_keeps_the_models(box, capsys):
    run(capsys, "install", "--only", "speech")
    box.systemd.calls.clear()
    assert run(capsys, "uninstall", "--dry-run")[0] == 0 and box.unit.exists() and box.systemd.verbs() == []
    rc, out, _ = run(capsys, "uninstall")
    assert rc == 0 and not box.unit.exists() and box.systemd.state == "inactive" and not box.systemd.enabled
    assert box.systemd.file is None                          # reloaded after the file went
    assert (box.data / "models/one.onnx").exists() and f"stay in {box.data}" in out
    assert "not installed" in run(capsys, "uninstall")[1]


def test_uninstall_that_cannot_stop_it_keeps_the_unit(box, capsys):
    run(capsys, "install", "--only", "speech")
    box.systemd.bad["stop"] = "Access denied"
    rc, _, err = run(capsys, "uninstall")
    assert rc == 2 and "still runs" in err and "Access denied" in err and box.unit.exists()


# --- the real look at a port ------------------------------------------------------------------

@pytest.mark.needs_localhost
@pytest.mark.parametrize("answer,ours", [
    (json.dumps({"message": lightspeech.WELCOME}), True), (json.dumps({"message": speech.WELCOME}), False),
    ("[]", False), ("<html>", False)])
def test_on_port(monkeypatch, answer, ours):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(answer.encode())

        def log_message(self, *a):
            pass
    monkeypatch.setattr(sl, "holder", lambda port: "another")
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert sl.on_port(port) == (sl.OURS if ours else "another")
    finally:
        server.shutdown()
        server.server_close()
    assert sl.on_port(port) is None


@pytest.mark.parametrize("said,words", [
    ('LISTEN 0 32 127.0.0.1:8890 0.0.0.0:* users:(("nginx",pid=77,fd=5))\n', "pid 77, nginx"),
    ("LISTEN 0 32 127.0.0.1:8890 0.0.0.0:*\n", "a program neither lsof nor ss names"), (None, "a program neither lsof nor ss names")])
def test_holder_by_ss_where_there_is_no_lsof(monkeypatch, said, words):
    asked = []

    def run(argv):
        asked.append(argv[0])
        return None if argv[0] != "ss" or said is None else subprocess.CompletedProcess(argv, 0, said, "")
    monkeypatch.setattr(speech, "_run", run)
    assert sl.holder(8890) == words and asked == ["lsof", "ss"]
