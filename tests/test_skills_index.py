"""skills/sessionvoice is the index a seat loads first: it names every skill the plugin
ships, its links and doc paths exist, and every command in its install check is a real
verb of the CLI it names.

The verbs are read from each CLI's own parser: ``PROG [WORDS...] --help`` in this
process, which argparse answers from the parser and exits 0, or exits 2 on a word it
does not know. Nothing the command would do is run. Each flag the check names must
appear in that help, so a flag that is dropped from the parser fails here too.

No skill names a home path but the kit's own (``~/.sessionkit``, the old
``~/.sessionvoice``, ``~/.voicemode`` and ``~/.ears``): a seat's private files must not
ship in a public skill. No device, no network, no file outside the repo."""
from __future__ import annotations

import contextlib
import io
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
INDEX = SKILLS / "sessionvoice" / "SKILL.md"

#: The programs an install check may name, and the main() each one runs.
PROGRAMS = {
    "ears": ("ears.cli", "main"),
    "mouth": ("mouth.__main__", "main"),
    "talk": ("talk.cli", "main"),
    "python -m mouth.kokoro_stamps": ("mouth.kokoro_stamps", "main"),
}
#: The home dirs a skill may name: the kit's own, never a seat's.
KIT_HOMES = {"sessionkit", "sessionvoice", "voicemode", "ears"}
HOME_PATH = re.compile(r"~/\.([A-Za-z][\w-]*(?:\.[\w-]+)*)")   # a sentence's full stop is not in it
USER_PATH = re.compile(r"/(?:Users|home)/[A-Za-z]")


def _section(text: str, heading: str) -> str:
    """The body under ``## heading``, up to the next ``## ``."""
    m = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert m, f"{INDEX.relative_to(ROOT)}: no '## {heading}' section"
    return m.group(1)


def _rows(section: str) -> list[list[str]]:
    """A Markdown table's body rows, each a list of its cells (the head and rule left out)."""
    rows = [ln for ln in section.splitlines() if ln.startswith("|")]
    return [[c.strip() for c in ln.strip("|").split("|")] for ln in rows[2:]]


def _index() -> str:
    return INDEX.read_text()


def _install_checks() -> list[tuple[str, str]]:
    """(part, command) for each row of the install check that names a command."""
    out = []
    for part, check in _rows(_section(_index(), "Is it installed? One list")):
        if check.startswith("the same"):
            continue
        cmd = re.match(r"`([^`]+)`", check)
        assert cmd, f"install check row {part!r} names no command: {check!r}"
        out.append((part, cmd.group(1)))
    return out


def _help(cmd: str) -> str:
    """``CMD --help`` (its flags kept, to be looked for), answered by the parser in-process.
    Fails on any exit but 0."""
    prog = next((p for p in sorted(PROGRAMS, key=len, reverse=True)
                 if cmd == p or cmd.startswith(p + " ")), None)
    assert prog, f"{cmd!r}: not one of the CLIs the check may name ({sorted(PROGRAMS)})"
    words = cmd[len(prog):].split()
    module, attr = PROGRAMS[prog]
    main = getattr(__import__(module, fromlist=[attr]), attr)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            pytest.raises(SystemExit) as done:
        main([w for w in words if not w.startswith("-")] + ["--help"])
    assert done.value.code in (0, None), f"{cmd!r}: the parser refused it: {err.getvalue()[-400:]}"
    return out.getvalue()


# ---- the index names every skill ----------------------------------------------------------

def test_every_skill_is_named_in_the_index_table():
    table = _section(_index(), "Which skill or doc")
    named = set(re.findall(r"skill `([\w-]+)`", table))
    shipped = {p.parent.name for p in SKILLS.glob("*/SKILL.md")}
    assert shipped - named == set(), f"skills not in the index's table: {sorted(shipped - named)}"
    assert named - shipped == set(), f"the index names skills that do not exist: {sorted(named - shipped)}"


def test_the_index_is_a_skill_by_its_own_name():
    head = _index().split("---", 2)[1]
    assert re.search(r"^name: sessionvoice$", head, re.M)
    assert re.search(r"^description: ", head, re.M)


# ---- its paths exist ----------------------------------------------------------------------

def test_every_doc_the_index_names_exists():
    text = _index()
    links = re.findall(r"\]\(([^)#\s]+)", text) + re.findall(r"^\[[^\]]+\]:\s*(\S+)", text, re.M)
    prose = re.findall(r"\b(docs/[\w.-]+\.md)\b", text)
    assert links, "the index links no doc"
    missing = [t for t in links if not (INDEX.parent / t).exists()]
    missing += [t for t in prose if not (ROOT / t).exists()]
    assert not missing, f"the index names docs that do not exist: {missing}"


def test_every_command_the_index_names_exists():
    for cmd in re.findall(r"command `/([\w-]+)`", _index()):
        assert (ROOT / "commands" / f"{cmd}.md").is_file(), f"/{cmd}: no commands/{cmd}.md"


# ---- the install check's commands are real ------------------------------------------------

def test_the_install_check_covers_each_part():
    parts = {p for p, _ in _install_checks()}
    for want in ("ears, capture", "speech server", "mouth", "flow extra", "separator", "Talk"):
        assert want in parts, f"the install check has no row for {want!r}"


@pytest.mark.parametrize("part,cmd", _install_checks(), ids=[p for p, _ in _install_checks()])
def test_each_install_check_is_a_real_verb(part, cmd):
    shown = _help(cmd)
    for flag in re.findall(r"(?<!\S)(--[\w-]+)", cmd):
        assert flag in shown, f"{cmd!r}: {flag} is not in its parser's help"


def test_a_verb_the_parser_lacks_fails_the_check():
    with pytest.raises(AssertionError, match="refused"):
        _help("mouth no-such-verb")


def test_a_flag_the_parser_lacks_is_not_in_its_help():
    assert "--no-such-flag" not in _help("mouth split")


# ---- no private path, and tables fit ------------------------------------------------------

@pytest.mark.parametrize("path", sorted(SKILLS.glob("*/SKILL.md")), ids=lambda p: p.parent.name)
def test_no_skill_names_a_home_path_but_the_kits(path):
    text = path.read_text()
    homes = {m for m in HOME_PATH.findall(text) if m not in KIT_HOMES}
    users = USER_PATH.findall(text)
    assert not homes and not users, (
        f"{path.relative_to(ROOT)} names a home path that is not the kit's: "
        f"{sorted('~/.' + h for h in homes) + users}")


def test_the_home_path_check_catches_a_seats_dir():
    assert HOME_PATH.findall("see ~/.seatbox/skills/x") == ["seatbox"]
    assert HOME_PATH.findall("the old ~/.voicemode.") == ["voicemode"]
    assert "seatbox" not in KIT_HOMES
    assert USER_PATH.findall("at /Users/someone/notes")


def test_the_index_tables_fit_76_columns():
    wide = [ln for ln in _index().splitlines() if ln.startswith("|") and len(ln) > 76]
    assert not wide, f"table rows over 76 columns: {wide}"
