"""`ears services` on Linux: the speech server, kept up by the user's systemd.

The server is lightrun.py (Parakeet hears, Kokoro speaks, on the processor), on the port the bot
and the mouth ask on a Mac too. The other services are for a Mac so far, and are named as such.

- install: a venv of its own by uv, from speech/requirements-linux.lock; the models
  (lightmodels.py); the unit; and it waits until the server answers. Run again it is also the
  upgrade: only what is missing is fetched, and the server restarts only if its unit changed,
  which names this code's stamp and the lock's sum.
- uninstall stops it and removes the unit. The venv and the models stay, and it says where.

Whatever else holds the port is named and left alone. The unit runs while the person is logged
in, as a launch agent does. Without systemd, install makes the rest and prints the command.
"""
import getpass
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import codestamp, lightmodels, services, speech

UNIT = "dev.sessionkit.voice.speech.service"
PYTHON = "3.12"            # what the lock was made for
VENV_SIZE = 200_000_000    # the venv, and room to spare
RESTART_S, STOP_S = 5, 20
WAIT_S = 90                # for the models to load on a slow computer
OURS = "ours"
LINGERS = Path("/var/lib/systemd/linger")


class Refused(Exception):
    """One plain line for stderr, and exit 2."""


def _row(name: str, text: str) -> None:
    print(f"{name:6s} {text}", flush=True)


# --- systemd: the text and its escapes as in sessionphone's systemd.py ------------------------

def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, check=False)


def _why(r: subprocess.CompletedProcess) -> str:
    said = (r.stderr or r.stdout or "").strip()
    return said.splitlines()[0].rstrip(".") if said else f"exit {r.returncode}"


def no_systemd() -> str:
    """Why systemd cannot keep the server up for this user, or ""."""
    if shutil.which("systemctl") is None:
        return "there is no systemd here"
    r = _systemctl("show-environment")
    return "" if r.returncode == 0 else f"systemd does not answer for this user ({_why(r)})"


def unit_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or ""
    return (Path(base) if os.path.isabs(base) else Path.home() / ".config") / "systemd/user" / UNIT


def _word(s: str) -> str:
    """An argument: quoted, a percent sign and a dollar doubled."""
    return '"' + _path(s).replace("$", "$$") + '"'


def _path(s: str) -> str:
    if s != s.strip() or not s.isprintable() or set(s) & set("\"'\\"):
        raise Refused(f"systemd cannot use the path {s!r}: it has a quote, a backslash, or a space at an end. "
                      "EARS_SPEECH_HOME names another folder")
    return s.replace("%", "%%")


def command() -> list[str]:
    """What runs the server: the venv's python, apart from the one this runs on."""
    return [str(services.speech_py()), "-I", str(Path(__file__).with_name("lightrun.py")),
            "--models", str(models()), "--port", str(services._speech_port())]


def _libraries() -> str:
    """The lock's sum: a new one puts other libraries under a running server, and is no code."""
    return hashlib.sha256(services._speech_file("requirements-linux.lock").read_bytes()).hexdigest()[:12]


def unit_text() -> str:
    program, *args = command()
    log = _path(str(log_path()))
    return "\n".join([
        "[Unit]",
        f"Description=Session Kit speech {codestamp.stamp()}, libraries {_libraries()}",
        "StartLimitIntervalSec=0",       # never give up, however often it ends
        "",
        "[Service]",
        "Type=exec",                     # a program that is not there fails the start itself
        " ".join([f'ExecStart="{_path(program)}"', *map(_word, args)]),
        "Restart=always",
        f"RestartSec={RESTART_S}",
        f"TimeoutStopSec={STOP_S}",
        f"StandardOutput=append:{log}",
        f"StandardError=append:{log}",
        "",
        "[Install]",
        "WantedBy=default.target",
        ""])


def shown() -> dict:
    """{loaded, pid, last_exit} of our unit. Loaded: systemd runs it, or waits to start it again."""
    if shutil.which("systemctl") is None:
        return {"loaded": False, "pid": None, "last_exit": None}
    r = _systemctl("show", UNIT, "-p", "ActiveState", "-p", "MainPID", "-p", "ExecMainStatus")
    said = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    loaded = r.returncode == 0 and said.get("ActiveState", "inactive") not in ("inactive", "failed")
    pid = int(said.get("MainPID") or 0) if loaded else 0
    return {"loaded": loaded, "pid": pid or None, "last_exit": said.get("ExecMainStatus")}


# --- what is there ----------------------------------------------------------------------------

def models() -> Path:
    return services.speech_home() / "models"


def log_path() -> Path:
    return services.LOGS / "ears-speech.log"     # the Mac's name for it


def holder(port: int) -> str:
    """Who listens on PORT, in words: lsof's answer, else ss's."""
    found = speech.port_holder(port)
    if found:
        return found.describe()
    r = speech._run(["ss", "-Hltnp", f"sport = :{port}"])
    m = re.search(r'\("([^"]+)",pid=(\d+)', r.stdout) if r else None
    return f"pid {m[2]}, {m[1]}" if m else "a program neither lsof nor ss names"


def on_port(port: int) -> str | None:
    """None when nothing answers a connect on PORT, OURS for a server of this kind, else what it is."""
    from .lightspeech import WELCOME
    if not speech.connects(port=port):
        return None
    try:
        body = json.loads(speech._get(f"http://{speech.HOST}:{port}/", speech.ID_TIMEOUT)[1])
        if body.get("message") == WELCOME:
            return OURS
    except Exception:       # no answer, or none we know: held by another either way
        pass
    return holder(port)


def _whole(model: lightmodels.Model) -> bool:
    """There by its size: what status asks, which reads no 780 MB for a sum."""
    path = models() / model.name
    return path.is_file() and path.stat().st_size == model.size


def _free(folder: Path) -> int:
    while not folder.exists():
        folder = folder.parent
    return shutil.disk_usage(folder).free


# --- install ----------------------------------------------------------------------------------

def _build() -> None:
    """The venv, at the lock's pins; quick when it is there."""
    py = services.speech_py()
    if os.environ.get("EARS_SPEECH_PY"):
        return _row("speech", f"python {py} (EARS_SPEECH_PY: no venv built)")
    venv, uv, lock = py.parent.parent, services._uv(), services._speech_file("requirements-linux.lock")
    if not py.exists():
        _row("speech", f"building {venv} (python {PYTHON}; network)")
        venv.parent.mkdir(parents=True, exist_ok=True)
        r = services._speech_sh([uv, "venv", "--python", PYTHON, *(["--clear"] if venv.exists() else []), venv])
        if r.returncode:
            raise Refused(f"uv venv {venv} failed: {services._last_line(r)}")
    r = services._speech_sh([uv, "pip", "install", "--python", py, "--require-hashes", "--only-binary", ":all:",
                             "-r", lock])
    if r.returncode:
        raise Refused(f"uv pip install -r {lock} into {venv} failed: {services._last_line(r)}")


def _fetch(want: list[lightmodels.Model]) -> None:
    total, have, last = sum(m.size for m in want), {}, time.monotonic()

    def say(model, got):
        nonlocal last
        have[model.name] = got
        if got == model.size or time.monotonic() - last >= 10:
            last = time.monotonic()
            _row("models", f"{services._size(sum(have.values()))} of {services._size(total)}")

    try:
        lightmodels.fetch(models(), say, want)
    except lightmodels.NotFetched as e:
        raise Refused(f"the models did not all come: {e}. Run it again: it goes on from there") from None


def _answers(port: int) -> bool:
    end = time.monotonic() + WAIT_S
    while on_port(port) != OURS:
        if time.monotonic() > end:
            return False
        time.sleep(0.5)
    return True


def _start(text: str) -> None:
    """The unit on disk, at every login, and running from this text."""
    path = unit_path()
    if path.is_file() and path.read_text() == text and shown()["loaded"]:
        return _row("speech", "already runs from this unit: not restarted")
    path.parent.mkdir(parents=True, exist_ok=True)
    log_path().parent.mkdir(parents=True, exist_ok=True)      # systemd makes the file, not its folder
    path.write_text(text)
    for args in (("daemon-reload",), ("enable", UNIT), ("restart", UNIT)):
        r = _systemctl(*args)
        if r.returncode:
            raise Refused(f"systemctl --user {' '.join(args)}: {_why(r)}")
    _row("speech", f"started, and at each login: {path}")


def _last_said() -> str:
    try:
        lines = log_path().read_text(errors="replace").split("\n")[-20:]
    except OSError:
        return "nothing in its log"
    return next((line for line in reversed(lines) if line.strip()), "nothing in its log")


def _macs(names) -> str:
    """The services among NAMES that only a Mac has, as --only spells them."""
    return ", ".join(dict.fromkeys(services._service(n) for n in names if n != "speech"))


def install(names, dry_run: bool = False, no_prefetch: bool = False) -> int:
    rest, port = _macs(names), services._speech_port()
    if "speech" not in names:
        raise Refused(f"{rest}: for a Mac so far. On Linux there is speech")
    if rest:
        print(f"{rest}: for a Mac so far. Speech alone is installed")
    at = on_port(port)
    if at == OURS and not shown()["loaded"]:
        _row("speech", f"one that is not this unit's answers on :{port} already ({holder(port)}): "
                       "it is used, and nothing is installed")
        return 0
    if at and at != OURS:
        raise Refused(f"speech: :{port} is held by {at}, which is not this server. Free the port, then run it again")
    text, py = unit_text(), services.speech_py()          # a path no unit can carry is refused here
    if os.environ.get("EARS_SPEECH_PY"):
        if not py.exists():
            raise Refused(f"EARS_SPEECH_PY={py}: no such python")
    elif not services._uv():
        raise Refused("no uv on PATH, which builds the server's venv: https://docs.astral.sh/uv/")
    want = lightmodels.missing(models())
    size = sum(m.size for m in want)
    if want and no_prefetch:
        raise Refused(f"the server fetches nothing by itself, and {models()} lacks "
                      f"{', '.join(m.name for m in want)}. Run it without --no-prefetch")
    need, free = size + (0 if py.exists() else VENV_SIZE), _free(services.speech_home())
    if need > free:
        raise Refused(f"{services._size(need)} are needed in {services.speech_home()}, {services._size(free)} are free")
    alone = no_systemd()
    if dry_run:
        _row("speech", f"would {'re-apply the pins to' if py.exists() else 'build'} {py.parent.parent}")
        _row("models", f"would fetch {services._size(size)} into {models()}" if want else f"all in {models()}")
        _row("speech", f"would not start it: {alone}" if alone else f"would write {unit_path()}:")
        print("" if alone else text, end="")
        return 0
    _build()
    if want:
        _row("models", f"fetching {services._size(size)} into {models()}")
        _fetch(want)
    if alone:
        raise Refused(f"{alone}, so nothing keeps the speech server up. The rest is installed; "
                      f"this runs it: {shlex.join(command())}")
    _start(text)
    if not _answers(port):
        raise Refused(f"the speech server does not answer on :{port} after {WAIT_S} s. systemd goes on trying. "
                      f"The last line of {log_path()}: {_last_said()}")
    _row("speech", f"answers on http://{speech.HOST}:{port}, log {log_path()}")
    if not (LINGERS / getpass.getuser()).exists():
        _row("speech", "runs while you are logged in. For a computer nobody stays logged in to: loginctl enable-linger")
    return 0


# --- status and uninstall ---------------------------------------------------------------------

def status() -> int:
    port, now = services._speech_port(), shown()
    at = on_port(port)
    if now["loaded"]:
        said = f"pid {now['pid']}" if now["pid"] else f"starts again: it ended with {now['last_exit']}"
        said += f", answers on :{port}" if at == OURS else f", does not answer on :{port}: see {log_path()}"
    else:
        said = "installed, NOT loaded" if unit_path().exists() else "not installed"
        said += f"; one started by hand answers on :{port}" if at == OURS else ""
    if at and at != OURS:
        said += f"; :{port} is held by {at}"
    there = [m for m in lightmodels.MODELS if _whole(m)]
    print(f"speech {said}\nmodels {len(there)} of {len(lightmodels.MODELS)} in {models()}\n"
          f"{_macs(services.jobs(services.ALL))}: for a Mac so far")     # in one go, for `| head -1`
    return 0


def uninstall(names, dry_run: bool = False) -> int:
    if "speech" not in names:
        raise Refused(f"{_macs(names)}: for a Mac so far. On Linux there is speech")
    path, there = unit_path(), shown()["loaded"]
    if not there and not path.exists():
        _row("speech", "not installed")
    elif dry_run:
        _row("speech", f"would stop it and remove {path}")
    else:
        r = _systemctl("stop", UNIT)          # alone: disable --now stops none whose file is gone
        _systemctl("disable", UNIT)
        _systemctl("reset-failed", UNIT)      # one that ended badly stays listed otherwise
        if shown()["loaded"]:
            raise Refused(f"speech still runs: systemctl --user stop said {_why(r)}. Its unit is kept; try again")
        path.unlink(missing_ok=True)
        _systemctl("daemon-reload")
        _row("speech", f"stopped, {path} removed")
    if services.speech_home().exists():
        _row("speech", f"its venv and models stay in {services.speech_home()}")
    return 0


def run(verb: str, names, dry_run: bool = False, no_prefetch: bool = False) -> int:
    try:
        if verb == "install":
            return install(names, dry_run, no_prefetch)
        return status() if verb == "status" else uninstall(names, dry_run)
    except (Refused, services.NoSpeech) as e:
        print(f"ears services {verb}: REFUSED: {e}", file=sys.stderr)
        return 2
