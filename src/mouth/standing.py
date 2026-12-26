"""Standing per-device values in mouth.json: ``devices.<name>.<key>``.

``mouth barge off --device B1 --standing`` writes ``devices.B1.barge_words: "off"``.
A device with a value here has a value of its own that no timed override needs to
renew; the host's ``barge_*`` keys are untouched. A ``call:N`` device never has one.
"""
import json
import os
import tempfile
from pathlib import Path
from typing import Optional, Sequence

DEVICES_KEY = "devices"
BARGE_KEYS = ("barge_words", "barge_duck_level", "barge_duck_max_s")
KEYS = BARGE_KEYS + ("music_duck", "flow")


class WriteRefused(ValueError):
    """mouth.json cannot be written safely; nothing was written."""


def _is_call(device) -> bool:
    return str(device) == "call" or str(device).startswith("call:")


def _entry(devices, device: str):
    """(name, entry dict) for the case-insensitive match, else (None, {})."""
    if not isinstance(devices, dict):
        return None, {}
    want = str(device).lower()
    for name, ent in devices.items():
        if str(name).lower() == want:
            return name, ent if isinstance(ent, dict) else {}
    return None, {}


def device_values(device: Optional[str], settings: Optional[dict] = None, d: Optional[Path] = None) -> dict:
    """The standing values of ``device`` (a copy), or {}."""
    if not device or _is_call(device):
        return {}
    if settings is None:
        try:
            from . import voices
            settings = voices.settings(d)
        except Exception:  # noqa: BLE001 - an unreadable file is as if unset
            return {}
    if not isinstance(settings, dict):
        return {}
    return dict(_entry(settings.get(DEVICES_KEY), device)[1])


def route_values(who: str, route: str, settings: Optional[dict] = None, d: Optional[Path] = None) -> dict:
    """``devices.<who>.routes.<route>`` (a copy; ``who`` matched in any case), or {}."""
    if not who or not route:
        return {}
    if settings is None:
        try:
            from . import voices
            settings = voices.settings(d)
        except Exception:  # noqa: BLE001 - an unreadable file is as if unset
            return {}
    if not isinstance(settings, dict):
        return {}
    routes = _entry(settings.get(DEVICES_KEY), who)[1].get("routes")
    r = routes.get(route) if isinstance(routes, dict) else None
    return dict(r) if isinstance(r, dict) else {}


def has_routes(settings: Optional[dict]) -> bool:
    """True when any device entry in ``settings`` holds route values."""
    devs = settings.get(DEVICES_KEY) if isinstance(settings, dict) else None
    return isinstance(devs, dict) and any(isinstance(e, dict) and isinstance(e.get("routes"), dict) and e["routes"]
                                          for e in devs.values())


ROUTES = ("headphones", "speaker")


def _check(key: str, value):
    from . import bargeswitch
    if key not in KEYS:
        raise ValueError(f"mouth: {key} is not a standing device key")
    if key == "barge_words":
        return bargeswitch.check_words(value)
    if key == "barge_duck_level":
        return bargeswitch.check_duck(value)
    if key == "barge_duck_max_s":
        return bargeswitch.check_duck_max(value)
    if not isinstance(value, bool):
        raise ValueError(f"mouth: {key} is true or false")
    return value


def _load(p: Path):
    """(object, mode) of the file; ({}, None) when there is none."""
    if not p.exists():
        return {}, None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise WriteRefused(f"{p} cannot be read ({exc}): fix or move it, nothing written") from None
    except ValueError as exc:
        raise WriteRefused(f"{p} is not JSON ({exc}): fix or move it, nothing written") from None
    if not isinstance(obj, dict):
        raise WriteRefused(f"{p} is not a JSON object: fix or move it, nothing written")
    return obj, p.stat().st_mode & 0o777


def _write(p: Path, obj: dict, mode: Optional[int]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.chmod(tmp, 0o600 if mode is None else mode)
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _target(device: str) -> str:
    if not device or _is_call(device):
        raise WriteRefused("mouth: a standing value is for an output device, not a call")
    return str(device)


def set_value(device: str, key: str, value, d: Optional[Path] = None) -> str:
    """Set ``devices.<device>.<key>`` in mouth.json, in one atomic write that keeps every
    other key. Returns the path. ValueError for a bad value; WriteRefused for a file
    that is not a JSON object."""
    from . import voices
    device = _target(device)
    value = _check(key, value)
    p = Path(voices.settings_path(d))
    obj, mode = _load(p)
    devs = obj.get(DEVICES_KEY)
    if not isinstance(devs, dict):
        devs = {}
    name, ent = _entry(devs, device)
    if name is not None:
        del devs[name]
    ent = dict(ent)
    ent[key] = value
    devs[device] = ent
    obj[DEVICES_KEY] = devs
    _write(p, obj, mode)
    return str(p)


def set_route_value(device: str, route: str, key: str, value, d: Optional[Path] = None) -> str:
    """Set ``devices.<device>.routes.<route>.<key>`` in mouth.json, as :func:`set_value`."""
    from . import voices
    device = _target(device)
    if route not in ROUTES:
        raise ValueError(f"mouth: a route is {' or '.join(ROUTES)}")
    if key not in BARGE_KEYS:
        raise ValueError(f"mouth: {key} is not a standing route key")
    value = _check(key, value)
    p = Path(voices.settings_path(d))
    obj, mode = _load(p)
    devs = obj.get(DEVICES_KEY)
    if not isinstance(devs, dict):
        devs = {}
    name, ent = _entry(devs, device)
    if name is not None:
        del devs[name]
    ent = dict(ent)
    routes = dict(ent["routes"]) if isinstance(ent.get("routes"), dict) else {}
    r = dict(routes[route]) if isinstance(routes.get(route), dict) else {}
    r[key] = value
    routes[route] = r
    ent["routes"] = routes
    devs[device] = ent
    obj[DEVICES_KEY] = devs
    _write(p, obj, mode)
    return str(p)


def unset_values(device: str, keys: Sequence[str], d: Optional[Path] = None) -> bool:
    """Remove ``keys`` from the device's entry; drop the entry when empty. True if
    anything was removed."""
    from . import voices
    device = _target(device)
    p = Path(voices.settings_path(d))
    obj, mode = _load(p)
    devs = obj.get(DEVICES_KEY)
    name, ent = _entry(devs, device)
    if name is None or not any(k in ent for k in keys):
        return False
    ent = {k: v for k, v in ent.items() if k not in keys}
    if ent:
        devs[name] = ent
    else:
        del devs[name]
    _write(p, obj, mode)
    return True
