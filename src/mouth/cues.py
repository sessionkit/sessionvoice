"""Cues: a short sound that rides the speech lane, in step with the lines.

A cue is not ``mouth play``. Every played file is a BED (:mod:`mouth.bed`): the
player hands it to its own thread at once, lines mix over it and it dips under
them, so it never waits for the line ahead of it. The user heard that on the
audition: "it was saying the words and it was playing the sounds and they
weren't together."

A cue is queued as a LINE whose audio is a WAV (``file`` plus ``cue: NAME``),
as a say-again replay is (``again_of``). So it waits behind the line queued
before it, plays at a line's volume and dips the music as a line does. It is
never a bed, never split, never resumed and never mailed about
(``voices.played_file``, ``notice._decide``). The machinery's own droplet
for a landed line stays quiet for it (keeper/mouth-sounds.py).

The first cues are the clipboard's (the user, on AirPods): "when
you write to the clipboard or read from the clipboard, there's two similar
sounds ... and then a sound plays, and then I can do the thing and I'll just
know." :func:`hook` is the PostToolUse command that plays them.
"""
from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Optional

#: The cues that ship: ``NAME.wav`` here. scripts/clip-sounds.py makes them.
SOUNDS = Path(__file__).resolve().parent / "sounds"

#: A cue's line expires if it has not played by then: a ding a minute late
#: says nothing.
EXPIRES_S = 20.0

#: A cue NAME is a shipped sound's name; anything else must be a WAV path.
_NAME = re.compile(r"[a-z][a-z0-9-]{0,40}")


def names() -> list[str]:
    """The shipped cues' names, sorted."""
    return sorted(p.stem for p in SOUNDS.glob("*.wav"))


def resolve(sound: str) -> tuple[str, Path]:
    """(name, path) for SOUND: a shipped cue's name (``clip-write``), or a path
    to a WAV, whose name is its stem. ValueError when there is no such sound."""
    if _NAME.fullmatch(sound) and (SOUNDS / f"{sound}.wav").is_file():
        return sound, SOUNDS / f"{sound}.wav"
    p = Path(sound).expanduser()
    if p.suffix.lower() == ".wav" and p.is_file():
        return p.stem, p.resolve()
    raise ValueError(f"mouth: no cue {sound!r}: a WAV path, or one of {', '.join(names()) or 'none'}")


# -- the clipboard hook ------------------------------------------------

#: A heredoc's start: ``<<WORD``, ``<<-WORD``, ``<<'WORD'``, ``<<"WORD"``; never a
#: here-string (``<<<word``), which has no body.
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
#: Punctuation: each run of these ends one command and starts the next.
_PUNCT = ";&|()\n"
#: Words that, in command position, leave the next word in command position.
_KEYWORDS = {"{", "}", "!", "then", "do", "else", "elif", "if", "while", "until", "`"}
#: Words that run the command after them (``nice -n 15 pbcopy``, ``timeout 5 pbpaste``),
#: each with its options that take an argument (``sudo -u x pbcopy``).
_WRAPPERS = {"command": set(), "builtin": set(), "exec": set(), "nohup": set(), "time": set(),
             "nice": {"-n"}, "env": {"-u"}, "sudo": {"-u", "-g", "-C", "-p", "-h"},
             "timeout": {"-s", "-k"}, "xargs": {"-I", "-n", "-P", "-L", "-d", "-s", "-E"}}
#: A wrapper's bare argument: ``nice 15``, ``timeout 5``, ``timeout 2.5s``.
_WRAPPER_ARG = re.compile(r"\d+(\.\d+)?[smhd]?")


def _quoted_at(line: str, end: int) -> bool:
    """Whether position END of LINE is inside a quote (a ``<<`` there is text)."""
    q = None
    i = 0
    while i < end:
        c = line[i]
        if q is None and c == "\\":
            i += 2
            continue
        if q is None and c in "'\"":
            q = c
        elif q == c:
            q = None
        elif q == '"' and c == "\\":
            i += 2
            continue
        i += 1
    return q is not None


def _strip_heredocs(text: str) -> str:
    """TEXT with each heredoc's body taken out: its words are data, never a
    command (a mail that says pbcopy must not ding). The body ends at a line
    that is its word alone; ``<<-`` lets tabs lead it, as the shell does."""
    out, lines, i = [], text.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        ends = [(m.group(1) == "-", m.group(3)) for m in _HEREDOC.finditer(line)
                if not _quoted_at(line, m.start())]
        i += 1
        for tabs, word in ends:
            while i < len(lines) and (lines[i].lstrip("\t") if tabs else lines[i]).rstrip("\r") != word:
                i += 1
            i += 1     # the closing word
    return "\n".join(out)


def _substitutions(text: str) -> list[str]:
    """The body of each command substitution in TEXT, ``$( ... )`` (balanced) or
    `` `...` ``, outside single quotes: inside double quotes too, where the shell
    runs it (``x="$(pbpaste)"``) and shlex keeps it inside one word."""
    out, q, i, n = [], None, 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\" and q != "'":
            i += 2
            continue
        if q == "'":
            if c == "'":
                q = None
            i += 1
            continue
        if c == "'" and q is None:
            q = "'"
        elif c == '"':
            q = None if q == '"' else '"'
        elif c == "$" and text.startswith("$(", i) and not text.startswith("$((", i):
            depth, j, sq = 1, i + 2, False
            while j < n and depth:
                d = text[j]
                if d == "'" :
                    sq = not sq
                elif not sq and d == "(":
                    depth += 1
                elif not sq and d == ")":
                    depth -= 1
                j += 1
            out.append(text[i + 2:j - 1] if depth == 0 else text[i + 2:])
            i = j
            continue
        elif c == "`":
            j = i + 1
            while j < n and text[j] != "`":
                j += 2 if text[j] == "\\" else 1
            out.append(text[i + 1:j])
            i = j + 1
            continue
        i += 1
    return out


def commands(text: str) -> list[str]:
    """The command words in shell TEXT, in order: the word in command position
    of each simple command, its path stripped (``/usr/bin/pbcopy`` is
    ``pbcopy``), then those of each command substitution. A quoted word, an
    argument and a heredoc body are not commands. Text that does not parse
    gives what parsed before the fault."""
    text = _strip_heredocs(text)
    lex = shlex.shlex(text.replace("`", " ` "), posix=True, punctuation_chars=_PUNCT)
    lex.whitespace = " \t\r"
    lex.commenters = "#"
    out, start, wrapper, skip_next = [], True, None, False
    try:
        for tok in lex:
            if not tok:
                continue
            if tok == "`" or set(tok) <= set(_PUNCT):
                start, wrapper, skip_next = True, None, False
                continue
            if not start:
                continue
            if skip_next:              # the argument of a wrapper's option: sudo -u x
                skip_next = False
                continue
            if wrapper is None and tok in _KEYWORDS:
                continue
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok):   # FOO=bar pbcopy
                continue
            word = tok.rsplit("/", 1)[-1]
            if word in _WRAPPERS:
                wrapper = word
                continue
            if wrapper is not None and tok.startswith("-"):     # a wrapper's options
                skip_next = tok in _WRAPPERS[wrapper]
                continue
            if wrapper is not None and _WRAPPER_ARG.fullmatch(tok):
                continue
            out.append(word)
            start, wrapper = False, None
    except ValueError:      # an open quote: keep what came before it
        pass
    for body in _substitutions(text):
        out.extend(commands(body))
    return out


def clip_kind(text: str) -> Optional[str]:
    """``write`` when shell TEXT runs pbcopy, else ``read`` when it runs
    pbpaste, else None. Both (``pbpaste | sed ... | pbcopy``) is a write: the
    clipboard changed."""
    cmds = commands(text)
    if "pbcopy" in cmds:
        return "write"
    if "pbpaste" in cmds:
        return "read"
    return None


def hook_cue(payload: dict) -> Optional[str]:
    """The cue a PostToolUse PAYLOAD earns: ``clip-write``, ``clip-read`` or
    None. Only a Bash call that ran to the end and did not fail: a failed
    pbcopy changed nothing, so no sound says it did."""
    if payload.get("hook_event_name", "PostToolUse") != "PostToolUse":
        return None
    if payload.get("tool_name") != "Bash":
        return None
    resp = payload.get("tool_response")
    if isinstance(resp, dict):
        if resp.get("interrupted") or resp.get("is_error"):
            return None
        for k in ("exit_code", "exitCode", "returncode", "code"):
            if isinstance(resp.get(k), int) and resp[k] != 0:
                return None
    cmd = (payload.get("tool_input") or {}).get("command")
    if not isinstance(cmd, str):
        return None
    kind = clip_kind(cmd)
    return f"clip-{kind}" if kind else None


def hook(stdin_text: str, *, queue=None) -> Optional[str]:
    """``mouth hook clipboard``: read the PostToolUse JSON, and queue the cue it
    earns while a player is running. Returns the cue queued, else None. It
    never raises: a broken hook must never fail the tool or slow it."""
    try:
        name = hook_cue(json.loads(stdin_text or "{}"))
        if name is None:
            return None
        if queue is None:
            from . import _player_running
            from . import cue as queue_cue
            from .paths import mouth_dir

            d = mouth_dir()
            if not d.exists() or not _player_running(d):
                return None     # no mouth: silence, never a start
            queue_cue(name, spawn=False)
        else:
            queue(name)
        return name
    except Exception:       # noqa: BLE001 -- a hook stays silent, whatever broke
        return None


def item_extra(name: str, path: Path) -> dict:
    """What rides on a cue's line besides say()'s own fields."""
    return {"file": str(path), "cue": name}


def label(name: str) -> str:
    """The text a cue's line carries, as the rows and the timeline show it."""
    return f"[cue {name}]"

