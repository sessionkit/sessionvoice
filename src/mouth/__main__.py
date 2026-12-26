"""mouth CLI: say, again, cue, hook, stop, status, duck, barge, flow, gain, timeline, devices, voices, resolve, render, audio, split, serve.  ``python -m mouth --help``"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import FIND_MATCHES, NoAudio, again, amend, cue, play, play_many, retract, say, status, stop

#: The verbs that write a drop notice in their own process, so mark it as the mouth
#: service: the player (``serve``, a CLI say's; ``mail``, the launch
#: agent's) and ``retract``, whose said row for a queued line, and so its notice to
#: the line's sender, is written by the retracting CLI itself (``mouth.retract``).
#: ``again`` writes the said row of a queued resume it replaces, in its
#: own process too (``mouth._replace_resume``); that notice is quiet by rule.
SERVICE_VERBS = ("mail", "serve", "retract", "again")

DEVICES_HELP = """\
The output device names, one per line, exactly as --device takes them, then a
line per live call (call:N). Notes ride after a TAB as '# ...':

  Mac Studio Speakers\t# current output, volume 62%
  External Headphones
  # current input: MacBook Pro Microphone

The current output is marked with its volume ('(muted)' when muted). The last
line names the current input; it starts with '#' and is not a --device name.
All three are asked of CoreAudio live; what is unknown is left out.

With no output device it exits 1 with one line on stderr naming the cause
and the fix (--json still prints its object). With no PortAudio it exits 1
with one line naming how to install it."""


def _can_play(device) -> bool:
    """Before a line gets an id: False, with one line on stderr, when this host can play
    nothing on the device the line would resolve to (no PortAudio, no output device, or
    PortAudio raised at initialize or listing its devices).

    The device is resolved as ``say()`` resolves it (``resolve_device``). ``null`` and
    ``call:<N>`` always pass, and so does a named device that is merely absent while
    other outputs exist: the player still refuses that one (``mouth.canplay``)."""
    from . import canplay, resolve_device

    try:
        canplay.check(resolve_device(device)[0])
    except (canplay.PortAudioMissing, canplay.NoOutputDevice, canplay.AudioDidNotStart) as e:
        print(f"mouth: {e}", file=sys.stderr)
        return False
    return True


def _pick(v: str) -> int:
    """``mouth play --pick N``: a whole number, 1 or more (1 is the first match)."""
    try:
        n = int(v)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"{v!r} is not a match number (1 is the first)")
    return n


def _play_kw(a) -> dict:
    """The play options a ``mouth play`` passes on, whichever way it named its source."""
    return dict(start=a.start, end=a.end, device=a.device, pan=a.channel or a.pan,
                log_dir=a.log_dir, queue=a.queue, volume=a.volume, duck=a.duck,
                duck_level=a.duck_level, instrumental=a.instrumental, stem=a.stem, ticks=a.ticks)


def _play_one(a, source: str, cascaded=None) -> int:
    """Play SOURCE (a path or URL) with every option ``a`` carries; print the utt, or
    with ``--wait`` the said row. Exit 0, 1 (waited and not done) or 2 (refused).
    ``cascaded``: the caller's cascade already read (``--find``), else ``play`` reads it."""
    try:
        r = play(source, wait=a.wait, cascaded=cascaded, **_play_kw(a))
    except (ValueError, TimeoutError) as e:
        print(str(e), file=sys.stderr)
        return 2
    print(json.dumps(r) if a.wait else r["utt"])
    if a.wait and r.get("cut"):
        from . import notice, sound_label

        # the file asked for: its instrumental, when one played, is named by source_file
        asked = r.get("source_file") or r.get("file") or source
        print(notice.cli_line(sound_label(asked, r.get("start"), r.get("end")), r),
              file=sys.stderr)
    return 0 if not a.wait or r.get("reason") == "done" else 1


def _play_find(a) -> int:
    """``mouth play --find WORDS``: ask the host's finders (``mouth.finder``), then play
    by the match mode: ``--pick N``, else ``--matches``, else ``play_find_matches``.

    Exit 0: played (one match, or a run under ``all``, one utt per line). 1: not
    found. 2: refused, or a finder failed, or nothing in a run could be queued. 3:
    ``list``, which prints the numbered matches and plays none, even for one. Every
    refusal comes before anything is queued; nothing plays on a guess.

    ONE ``session settings`` run, before any finder runs, serves the match mode, the
    queue mode and the line (``voices.play_keys``): it is handed to the play."""
    from ears import heard

    from . import find_matches, finder, voices

    if a.source is not None:
        print("mouth play: SOURCE or --find, not both", file=sys.stderr)
        return 2
    cascaded = voices.cascade(heard.caller_session(), voices.play_keys(
        queue=a.queue is None, matches=a.pick is None and a.matches is None))
    try:   # resolved before the finder runs, so a refusal below precedes it
        mode = "pick" if a.pick is not None else find_matches(a.matches, cascaded=cascaded)[0]
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    if a.wait and mode == "all":
        print("mouth play: --wait plays one: use --pick N or --matches first", file=sys.stderr)
        return 2
    if mode != "list" and not a.wait and not _can_play(a.device):   # a list plays nothing
        return 1
    try:
        found = finder.find(a.find, name=a.finder)
    except finder.NotFound as e:
        print(str(e), file=sys.stderr)
        return 1
    except ValueError as e:   # no finder set, a finder failed, no words, an unknown name
        print(str(e), file=sys.stderr)
        return 2
    matches = found.matches
    if mode == "list":
        for i, m in enumerate(matches, 1):
            print(f"{i}  {m.label}")
        return 3
    if mode == "pick":
        if a.pick > len(matches):
            n = len(matches)
            print(f"mouth play: --pick {a.pick}: only {n} match{'' if n == 1 else 'es'}",
                  file=sys.stderr)
            return 2
        return _play_one(a, matches[a.pick - 1].url, cascaded)
    if mode == "first" or len(matches) == 1:
        return _play_one(a, matches[0].url, cascaded)
    labels = {}
    for m in matches:
        labels.setdefault(m.url, m.label)

    def skip(src, e):   # one line, and the run goes on
        why = str(e)
        why = why[len("mouth: "):] if why.startswith("mouth: ") else why
        print(f"mouth play: skipped {labels.get(src, src)}: {why}", file=sys.stderr)

    try:
        rs = play_many([m.url for m in matches], skip=skip, cascaded=cascaded, **_play_kw(a))
    except (ValueError, TimeoutError) as e:
        print(str(e), file=sys.stderr)
        return 2
    for r in rs:
        print(r["utt"])
    return 0


def _tape_note(device) -> None:
    """R12: while `mouth record` tapes, say on stderr whether this line lands on the tape."""
    from . import record as _rec
    from . import resolve_device
    try:
        note = _rec.tape_note(resolve_device(device)[0])
    except Exception:  # noqa: BLE001 - the note never fails a line
        note = None
    if note:
        print(note, file=sys.stderr)


def main(argv=None) -> int:
    from ears.home import STRANDED_HELP, warn_stranded
    warn_stranded("mouth")   # a 0.1.0 settings file not moved yet: one line each, once per process
    ap = argparse.ArgumentParser(prog="mouth", description="speak back: say returns at once",
                                 epilog=STRANDED_HELP)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("say", help="queue TEXT ('-' reads stdin); prints the utterance id; "
                       "300 characters at most, unless --long",
                       description="Queue TEXT ('-' reads stdin) and print the utterance id. A line "
                       "over 300 characters (else the say_max_chars setting; 0 or off: no cap) is "
                       "refused, unspoken, with exit 2: split it, or mail it, or pass --long.")
    s.add_argument("text", nargs="+")
    s.add_argument("--long", action="store_true",
                   help="speak a line over the cap (300 characters, else the say_max_chars "
                        "setting; 0 or off: no cap)")
    s.add_argument("--voice", help="a clone (alice, bob) or a kokoro voice (af_sky); else the "
                   "caller's session/seat/agent settings, $MOUTH_VOICE, the settings file's voice, af_sky (`mouth voices`)")
    s.add_argument("--speed", type=float)
    s.add_argument("--backend", choices=["auto", "kokoro", "clone", "apple", "silence"])
    s.add_argument("--device", help="exact output device name, 'null', 'default', or call:<N> (a live "
                   "Delta Chat call, `mouth devices`); else $MOUTH_DEVICE, else `output` in the "
                   "settings file, else the system default output")
    side = s.add_mutually_exclusive_group()
    side.add_argument("--pan", type=float, help="-1 left ear only .. 1 right ear only; $MOUTH_PAN")
    side.add_argument("--channel", choices=["left", "right", "both"], help="--pan -1 / 1 / none")
    s.add_argument("--log-dir", type=Path, help="write saying/said here, not the real heard log")
    s.add_argument("--volume", metavar="N", help="this line's level, 0-100 (100: full); "
                   "else mouth.volume in the settings cascade")
    snorm = s.add_mutually_exclusive_group()
    snorm.add_argument("--normalize", dest="normalize", action="store_const", const=True,
                       help="level the voice to mouth.normalize_lufs by its own gain "
                            "(the default: mouth.normalize)")
    snorm.add_argument("--no-normalize", dest="normalize", action="store_const", const=False,
                       help="play the voice at its own loudness")
    s.add_argument("--lead", metavar="S", help="buffer S seconds of this line's audio before it "
                   "plays (0: play as it streams); else mouth.lead_s in the settings "
                   "cascade, else 3 for a clone voice and 0 for any other")
    sbarge = s.add_mutually_exclusive_group()
    sbarge.add_argument("--barge-words", metavar="N|off",
                        help="how many of the user's words cut this line (off: none; speech still "
                             "ducks it and \"stop\" still cuts it); else the barge_words setting, "
                             "$MOUTH_BARGE_WORDS, 2 (`mouth status` names the layer)")
    sbarge.add_argument("--no-barge", dest="barge_words", action="store_const", const="off",
                        help="--barge-words off: the user's words never cut this line, a stop ask still does")
    s.add_argument("--wait", action="store_true", help="block until said; print it")
    s.add_argument("--over", action="store_true",
                   help="this line ends your turn: once it is accepted, leave the mark "
                        "(<session dir>/turn/over) that lets the pager stop the turn here, if "
                        "its over switch is on. Join what follows with &&, never a pipe: a "
                        "chain's exit is its last command's, so a hidden failure would end the "
                        "turn unread")
    s.add_argument("--hold", choices=["turn-end", "none"],
                   help="turn-end: wait for the end of the user's turn (the ears' heard log), "
                        "then speak (the default on a room device: room_hold); none: play at "
                        "once, as --now does without cutting the line playing, and never held "
                        "for a downbeat of the music (flow)")
    s.add_argument("--interest", choices=["high", "normal", "low", "zero"],
                   help="how much you want the user's reply: high (wake on their partials), normal (their "
                        "turn), low, zero (speak and leave); read by heard-first reply:AGENT")
    s.add_argument("--expires", type=float, metavar="S",
                   help="drop the line, unspoken, if it has not started S seconds from now")
    s.add_argument("--in-reply-to", metavar="ID",
                   help="the Message-ID of the heard turn this line answers (<id> or bare): the "
                        "mail threads under it; root and Call-ID come from the heard box "
                        "($MOUTH_HEARD_BOX, else the heard box sessionmail names: `message path heard`, "
                        "a store's nested box before the flat one)")
    pri = s.add_mutually_exclusive_group()
    pri.add_argument("--next", dest="priority", action="store_const", const="next",
                     help="the front of the queue (priority 0)")
    pri.add_argument("--now", dest="priority", action="store_const", const="now",
                     help="interrupt the line playing now, then speak")
    pri.add_argument("--priority", dest="priority", metavar="N",
                     help="a place in the playlist: lower plays sooner; next is 0, none is 50")
    s.add_argument("--at", metavar="SPOT",
                   help="land the line's stress on a spot of the song playing on its device "
                        "(it needs a beat map): BAR, BAR.BEAT (bar 1 is the map's first), or "
                        "+N, the downbeat N bars after now's bar (+1: the next bar's one). "
                        "The line keeps its place in the queue: it never jumps ahead, so "
                        "lines queued before it go first, and an --at far ahead holds every line "
                        "queued behind it until its bar. A numbered spot already past is "
                        "refused (exit 2, naming where the song is); one missed by the time "
                        "the line is ready, or that cannot land (the music ended), is not spoken, "
                        "and its said row says missed_at. "
                        "No music, or no beat map: refused, exit 2")
    s.add_argument("--alert", action="store_true",
                   help="the host's own line, not yours: for a part of sessionvoice to say that "
                        "its mail is failing. No seat is named on it or told of it, and it is "
                        "never mailed about. Interest zero, the front of the queue unless "
                        "--priority, and no length cap")

    pl = sub.add_parser("play", help="queue a sound file or URL, or a section of it, "
                         "or find a song by name (--find)")
    pl.add_argument("source", nargs="?",
                    help="a file path, or a file://, http:// or https:// URL: "
                    "file:// plays the file in place; http(s) is fetched to the play cache "
                    "first (mouth.play_cache), unless mouth.play_remote is off. "
                    "Give SOURCE or --find, not both")
    pl.add_argument("--find", metavar="WORDS",
                    help="find a song by WORDS (\"walk of life\") instead of naming SOURCE: "
                    "asks the finders set in play_finders in the host's mouth.json, in order, "
                    "and plays what the first one finds; with none set it is refused. "
                    "Exit 1: not found; 2: refused or a finder failed; 3: --matches list")
    pl.add_argument("--finder", metavar="NAME", help="with --find: ask this finder only")
    pmatch = pl.add_mutually_exclusive_group()
    pmatch.add_argument("--matches", choices=list(FIND_MATCHES),
                        help="with --find: first plays the first match, list prints them "
                        "numbered and plays none (exit 3), all plays every one in order "
                        "(the default: mouth.play_find_matches, else first)")
    pmatch.add_argument("--pick", metavar="N", type=_pick,
                        help="with --find: play the Nth match (1 is the first), whatever "
                        "mouth.play_find_matches says; see them first with --matches list")
    pl.add_argument("--start", type=float, help="seconds into the file")
    pl.add_argument("--end", type=float, help="seconds into the file")
    pl.add_argument("--device")
    pside = pl.add_mutually_exclusive_group()
    pside.add_argument("--pan", type=float)
    pside.add_argument("--channel", choices=["left", "right", "both"])
    pl.add_argument("--log-dir", type=Path)
    pl.add_argument("--volume", metavar="N", help="this file's level, 0-100 (100: full); "
                    "else mouth.play_volume, then mouth.volume, in the settings cascade")
    pduck = pl.add_mutually_exclusive_group()
    pduck.add_argument("--duck", dest="duck", action="store_const", const=True,
                       help="dip this file under speech, even under a `mouth duck off` override "
                       "(the default: mouth.music_duck)")
    pduck.add_argument("--no-duck", dest="duck", action="store_const", const=False,
                       help="never dip this file (beats the setting and any override); "
                       "it still mixes, and speech never cuts it")
    pl.add_argument("--duck-level", metavar="N",
                    help="its level while ducked, 0-100 of its own (else mouth.music_duck_level, 20)")
    pinst = pl.add_mutually_exclusive_group()
    pinst.add_argument("--instrumental", dest="instrumental", action="store_const", const=True,
                       help="play the file's instrumental, without its vocals "
                       "(the default: mouth.music_instrumental, on)")
    pinst.add_argument("--no-instrumental", dest="instrumental", action="store_const", const=False,
                       help="play the file as it is, vocals and all (beats the setting)")
    pinst.add_argument("--stem", metavar="NAME[,NAME]",
                       help="play one stem from the file's sidecar, or a comma list mixed: "
                       "vocals, drums, bass, other (made by `mouth split FILE`)")
    ptick = pl.add_mutually_exclusive_group()
    ptick.add_argument("--ticks", dest="ticks", action="store_const", const="beats",
                       help="tick on the song's beat map as it plays, to check the map by ear: "
                       "every beat, the bar's one higher; needs the map (`mouth beats FILE`)")
    ptick.add_argument("--ticks-ones", dest="ticks", action="store_const", const="ones",
                       help="as --ticks, the bar's ones only")
    pl.add_argument("--wait", action="store_true",
                    help="block until it has played; print the result as JSON "
                    "(one play only: refused with --matches all)")
    ppri = pl.add_mutually_exclusive_group()
    ppri.add_argument("--now", dest="queue", action="store_const", const="now",
                      help="stop the song playing on this device (that device only; "
                      "speech is never cut) and play this at once")
    ppri.add_argument("--next", dest="queue", action="store_const", const="next",
                      help="the front of the queue: plays when the song on its device ends")
    ppri.add_argument("--last", dest="queue", action="store_const", const="last",
                      help="the end of the queue (the default: mouth.play_queue, else last)")

    m = sub.add_parser("amend", help="rewrite a queued line in place (before it is spoken)")
    m.add_argument("utt")
    m.add_argument("text", nargs="+")
    r = sub.add_parser("retract", help="drop a queued line, or cut it if it is playing")
    r.add_argument("utt")
    ag = sub.add_parser("again", help="replay a kept line (its WAV, else its text) as a new line "
                        "held for the end of the user's turn; replaces a resume of it. Exit 3: "
                        "nothing to replay")
    ag.add_argument("utt", help="the line to replay: its utt, as the saying/said rows name it")
    ag.add_argument("--seq", type=int, help="the heard seq of the turn that asked for it")
    ag.add_argument("--heard", metavar="TEXT", help="what the user said to ask for it")
    ag.add_argument("--volume", metavar="N", help="the level the line played at, 0-100 "
                    "(its said row's volume); else the host's")
    ag.add_argument("--text", help="the line's text, said again if its audio and note are gone")
    ag.add_argument("--voice", help="the voice for --text")
    ag.add_argument("--agent", help="the line's agent, for --text (its note names it otherwise)")
    ag.add_argument("--session", help="the line's session, for --text (likewise)")
    ag.add_argument("--device", help="as `mouth say --device`; else a new line's device")

    cu = sub.add_parser("cue", help="queue a short sound as a LINE, after the lines queued before "
                        "it (not a bed, as play makes): a shipped cue (clip-write, clip-read) or "
                        "a WAV path; prints the utterance id")
    cu.add_argument("sound", help="clip-write, clip-read, or a path to a WAV")
    cu.add_argument("--device", help="as `mouth say --device`")
    cu.add_argument("--volume", metavar="N", help="its level, 0-100; else a line's")
    cu.add_argument("--wait", action="store_true", help="block until it has played; print JSON")
    hk = sub.add_parser("hook", help="a Claude Code hook command: `clipboard` reads PostToolUse "
                        "JSON on stdin and cues clip-write after a Bash pbcopy, clip-read after "
                        "a pbpaste; silent, exit 0, whatever happens")
    hk.add_argument("which", choices=["clipboard"])

    t = sub.add_parser("stop", help="cut what is playing, and flush the queue")
    t.add_argument("--reason", default="stop", help="stop (default) or barge-in")
    t.add_argument("--current", action="store_true", help="cut only what is playing; keep the queue")

    sub.add_parser("status", help="player, queue, what is playing")
    from . import duckswitch as _duckswitch

    dk = sub.add_parser("duck", help="ducking now: off or on for a while, reset, or no argument "
                        "for the state (JSON)",
                        description="Turn the music's dip under speech off or on for a while, on this\n"
                        "host, above the music_duck setting; it expires back to the setting.\n"
                        "No argument prints the state: effective, by, and the override's remaining_s.",
                        epilog="precedence: " + _duckswitch.PRECEDENCE + "\n\n" + "exit: 2 usage, 3 no barge permission\n\n"
                        "off means no dip: the music plays on at its own level, lines mix over\n"
                        "it, and speech never cuts it (mouth stop still does). It gates the\n"
                        "DJ (mpv) dip too. --for takes 90s, 30m, 1h or seconds; default 1h.",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    dk.add_argument("state", nargs="?", choices=["off", "on", "reset"],
                    help="off: no dip; on: dip even if the setting is off; reset: the setting again now")
    dk.add_argument("--for", dest="for_", metavar="T",
                    help="how long off/on lasts: 90s, 30m, 1h or seconds (default 1h)")
    _scope_args(dk)
    from . import flowswitch as _flowswitch

    fl = sub.add_parser("flow", help="flow on for a while: barge-in, the ducks and the turn-end hold "
                        "over music, off together; off; or no argument for the state (JSON)",
                        description="One timed switch for a session of lines over music, on this host.\n"
                        "While it is on: the user's words never cut a line on a word count (a\n"
                        "spoken stop ask still does), a line does not dip under the user's voice,\n"
                        "the music does not dip under a line, and a line held for the end of the\n"
                        "user's turn does not wait when mapped music plays on its device.\n"
                        "mouth stop, retract, amend and --now are untouched. Off, or its time\n"
                        "running out, puts back exactly what was there: the mouth barge and\n"
                        "mouth duck overrides are never written.",
                        epilog="precedence: " + _flowswitch.PRECEDENCE + "\n\n" + "exit: 2 usage, 3 no barge permission\n\n"
                        "--for takes 90s, 30m, 2h or seconds; default 2h.",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    fl.add_argument("state", nargs="?", choices=["on", "off"],
                    help="on: flow on (--for T, default 2h); off: flow off now")
    fl.add_argument("--for", dest="for_", metavar="T",
                    help="how long flow lasts: 90s, 30m, 2h or seconds (default 2h)")
    _scope_args(fl)
    from . import bargeswitch as _bargeswitch

    bg = sub.add_parser("barge", help="barge-in for a while: N words or off, the duck, its cap, more "
                        "ignored words; reset; or no argument for the policy (JSON)",
                        description="The model's timed override of barge-in, on this host: how many of the user's\n"
                        "words cut a line, its duck, and words that never count. Above the user's\n"
                        "barge_* settings; it expires back to them. Each set replaces the override:\n"
                        "name every value you want. No argument prints the policy now, each value\n"
                        "with its from/by, and the override with its remaining_s.",
                        epilog="precedence: " + _bargeswitch.PRECEDENCE + "\n\n" + "exit: 2 usage, 3 no barge permission\n\n"
                        "off: no cut on a word count; speech still ducks the line and a stop\n"
                        "ask (\"stop\", \"wait\") still cuts it. A line's own --barge-words sets N\n"
                        "only, so this override's duck and ignore words still apply to it.\n"
                        "--ignore only ADDS to the ignored words: a backchannel never counts.\n"
                        "--for takes 90s, 30m, 1h or seconds; default 1h. No forever: a standing\n"
                        "change is the user's setting.\n\n"
                        "  mouth barge 3 --for 40m             the rest of this call\n"
                        "  mouth barge --ignore shell --for 1h  a phantom word, tonight",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    bg.add_argument("words", nargs="?", metavar="N|off|reset",
                    help="N: words that cut a line (1 or more); off: none do; reset: the settings again now")
    bg.add_argument("--duck", metavar="L|off", help="the line's level while ducked, 0-100; off: no dip")
    bg.add_argument("--duck-max", dest="duck_max", metavar="S",
                    help="the longest a line stays ducked under unbroken voice, seconds")
    bg.add_argument("--ignore", metavar="W,..", help="more words that never count (added, never removed)")
    bg.add_argument("--for", dest="for_", metavar="T",
                    help="how long it lasts: 90s, 30m, 1h or seconds (default 1h)")
    bg.add_argument("--route", choices=("headphones", "speaker"),
                    help="with --call and nothing to set: the policy this route would get (writes nothing); "
                    "with --device --standing: write devices.<name>.routes.<route>")
    _scope_args(bg)
    gn = sub.add_parser("gain", help="a voice's own gain (JSON): no value shows it, a number in dB "
                        "sets a hand gain, reset goes back to the measured gain",
                        description="A voice's per-voice gain, in the settings.json beside the voice\n"
                        "(normalize). No value shows it and writes nothing: the file's\n"
                        "gain_db, measured_lufs, measured_at and gain_from, and the level a line\n"
                        "of the voice gets now. A number sets a hand gain (gain_from: hand),\n"
                        "-24 to 24 dB, which is never measured over. reset goes back to the\n"
                        "measured gain: from the kept measured_lufs, or a fresh measure on the\n"
                        "voice's next line.",
                        epilog="  mouth gain af_sky          show\n"
                        "  mouth gain af_sky 3.5      set a hand gain of +3.5 dB\n"
                        "  mouth gain af_sky -6       set -6 dB\n"
                        "  mouth gain af_sky reset    back to measured",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    gn.add_argument("voice", help="the voice, as --voice takes it (af_sky, alice, group/voice)")
    gn.add_argument("value", nargs="?", metavar="DB|reset",
                    help="DB: a hand gain, -24 to 24; reset: the measured gain again")
    from . import timeline as _timeline

    tl = sub.add_parser("timeline", help=_timeline.TIMELINE_HELP, description=_timeline.TIMELINE_HELP)
    _timeline.add_arguments(tl)
    ml = sub.add_parser("mail", help="the player, resident on the queue maildir (mail to mouth@<host> lands there)")
    ml.add_argument("--box", type=Path, help="the maildir (default: the mouth's own box, `message path mouth`)")
    ml.add_argument("--once", action="store_true", help="speak what is in new/, then exit")
    dv = sub.add_parser("devices", help="output device names, exactly as --device takes them; "
                        "the current output is marked, with its volume, and the current input named",
                        description=DEVICES_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    dv.add_argument("--json", action="store_true",
                    help="one JSON object: outputs, calls, current_output, current_input, "
                    "output_volume (0-1), output_muted; unknown is null")
    sub.add_parser("voices", help="JSON: the default voice, where it came from, and every voice")
    rv = sub.add_parser("resolve", help="JSON: what a --voice expression speaks with (a clone's "
                        "reference clip, or kokoro); exit 2, with the reason, if it does not resolve")
    rv.add_argument("voice", help="a name (alice, af_sky), group/voice, voice[N] or group/voice/clip.wav")
    rv.add_argument("--backend", default="auto", choices=["auto", "kokoro", "clone"])
    rn = sub.add_parser("render", help="synthesise TEXT to a WAV file without playing it; "
                        "JSON out (play it later with `mouth play FILE`)")
    rn.add_argument("text", nargs="+")
    rn.add_argument("--voice", required=True, help="as for say, e.g. group/voice/clip.wav")
    rn.add_argument("--out", required=True, type=Path, help="the WAV to write")
    rn.add_argument("--speed", type=float)
    rn.add_argument("--backend", default="auto", choices=["auto", "kokoro", "clone"])
    rn.add_argument("--if-missing", action="store_true", help="make nothing if --out exists")
    au = sub.add_parser("audio", help="JSON lines: the lines the mouth kept (a WAV each), newest first")
    au.add_argument("--voice", help="only this voice's lines")
    au.add_argument("--last", type=int, help="at most this many")
    sp = sub.add_parser("split", help="make a song's stems and instrumental in its sidecar; "
                        "--install builds the separator they are made with")
    sp.add_argument("files", nargs="*", metavar="FILE")
    sp.add_argument("--install", action="store_true",
                    help="build the separator: its venv (about 1 GB, with uv) and its model "
                         "(about 84 MB), each checked against its pinned sha256")
    sp.add_argument("--dry-run", action="store_true",
                    help="with --install: say what it would build and fetch, and do nothing")
    sp.add_argument("--force", action="store_true",
                    help="split FILE again even if its outputs are current")
    bt = sub.add_parser("beats", help="a song's beat map, found by Beat This! in the song (else "
                        "fitted from its drum stem) and kept in its sidecar (a split makes it "
                        "too); --check renders ticks to hear it by")
    bt.add_argument("file", metavar="FILE")
    bt.add_argument("--one", type=float, metavar="SECONDS",
                    help="a moment on a bar's first beat: the map is made again with the one "
                         "there (else Beat This!'s downbeats, or the first kick)")
    how = bt.add_mutually_exclusive_group()
    how.add_argument("--kicks", dest="by", action="store_const", const="kicks",
                     help="make the map from the drum stem's kicks, not Beat This!")
    how.add_argument("--beat-this", dest="by", action="store_const", const="beat_this",
                     help="make the map with Beat This!, replacing one from the drum stem")
    bt.add_argument("--check", metavar="OUT.wav",
                    help="render a stretch of the song with a tick on each downbeat to this "
                         "WAV; nothing plays")
    bt.add_argument("--at", type=float, metavar="SECONDS",
                    help="with --check: where the stretch starts (default: the first beat of the fit)")
    bt.add_argument("--for", dest="for_s", type=float, default=16.0, metavar="SECONDS",
                    help="with --check: how long the stretch is (default 16)")
    mp = sub.add_parser("map", help="a song's map: its tempo, bars and length, now (the song "
                        "playing on this device, when no FILE), and its levels")
    mp.add_argument("file", metavar="FILE", nargs="?",
                    help="that song, with no now (else the song playing)")
    mp.add_argument("--json", action="store_true", help="the map as one JSON object")
    from . import record as _record
    rc = sub.add_parser("record", help=_record.RECORD_HELP, description=_record.RECORD_HELP)
    rc.add_argument("action", choices=["start", "stop", "status", "alarm-test"], nargs="?", default="status")
    rc.add_argument("--ears", help="start: the headphones to tape (default: where a plain line plays)")
    rc.add_argument("--mic", action="store_true", help="start: tape the microphone too (off by default)")
    rc.add_argument("--brief", action="store_true", help="status: one line while a take is live, else nothing (exit 1)")
    v = sub.add_parser("serve", help="run the player in the foreground (say starts one for you)")
    v.add_argument("--idle", type=float, help="exit after this long with nothing queued (default 600 s)")

    a = ap.parse_args(argv)
    if a.cmd in ("serve", "mail"):   # another user's mouth: no player here
        from . import remote

        try:
            addr = remote.mail_to()
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        if addr:
            print(f"mouth: this user's mouth is {addr} (mail_to): no player here", file=sys.stderr)
            return 2
    if a.cmd in SERVICE_VERBS:
        # the mouth service's own verbs, and only these, may use the default `message`
        # for a drop notice. A library import never is.
        from . import notice

        notice.mark_service(f"mouth {a.cmd}")
    if a.cmd == "say":
        text = sys.stdin.read() if a.text == ["-"] else " ".join(a.text)
        pan = a.channel or a.pan
        from . import remote

        try:
            mailed = remote.mail_to()   # the owner's host plays it: nothing to ask of this one
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        extra = None
        if a.at is not None:   # the song's spot, judged now: past, no music, no map: exit 2
            from . import mouth_dir
            from . import songmap

            try:
                extra = {"at": songmap.at_for(mouth_dir(), a.device, a.at)}
            except ValueError as e:
                print(str(e), file=sys.stderr)
                return 2
        # a waiter hears the player's own refusal
        if not a.wait and not mailed and not _can_play(a.device):
            return 1
        try:
            r = say(text.strip(), voice=a.voice, speed=a.speed, backend=a.backend, device=a.device,
                    pan=pan, log_dir=a.log_dir, wait=a.wait, priority=a.priority,
                    hold=a.hold, expires_s=a.expires, interest=a.interest,
                    in_reply_to=a.in_reply_to, volume=a.volume, normalize=a.normalize,
                    lead_s=a.lead, barge_words=a.barge_words, cap=not a.long, alert=a.alert,
                    extra=extra)
        except (ValueError, TimeoutError) as e:
            print(str(e), file=sys.stderr)
            return 2
        print(json.dumps(r) if a.wait else r["utt"])
        _tape_note(a.device)
        if a.wait and r.get("cut"):  # the waiter is the drop's notice
            from . import notice

            print(notice.cli_line(text.strip(), r), file=sys.stderr)
        if a.wait and r.get("reason") != "done":
            return 1
        if a.over:   # only an accepted say leaves the mark; it never changes the exit
            from . import over

            over.write(r["utt"])
        return 0
    if a.cmd == "play":
        if a.find is not None:
            return _play_find(a)
        if a.source is None:
            print("mouth play: name a SOURCE, or --find WORDS", file=sys.stderr)
            return 2
        if a.finder is not None or a.matches is not None or a.pick is not None:
            print("mouth play: --finder, --matches and --pick go with --find", file=sys.stderr)
            return 2
        if not a.wait and not _can_play(a.device):
            return 1
        code = _play_one(a, a.source)
        if code == 0:
            _tape_note(a.device)
        return code
    if a.cmd in ("amend", "retract"):
        try:
            r = amend(a.utt, " ".join(a.text)) if a.cmd == "amend" else retract(a.utt)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        print(json.dumps(r))
        return 0
    if a.cmd == "again":
        if not _can_play(a.device):
            return 1
        try:
            r = again(a.utt, seq=a.seq, heard_text=a.heard, volume=a.volume, text=a.text,
                      voice=a.voice, agent=a.agent, session=a.session, device=a.device)
        except NoAudio as e:
            print(str(e), file=sys.stderr)
            return 3
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        print(json.dumps({k: r.get(k) for k in ("utt", "again_of", "again_from", "again_why",
                                                 "replaced") if r.get(k) is not None}))
        return 0
    if a.cmd == "cue":
        if not a.wait and not _can_play(a.device):
            return 1
        try:
            r = cue(a.sound, device=a.device, volume=a.volume, wait=a.wait)
        except (ValueError, TimeoutError) as e:
            print(str(e), file=sys.stderr)
            return 2
        print(json.dumps(r) if a.wait else r["utt"])
        return 0
    if a.cmd == "hook":
        from . import cues as _cue

        _cue.hook(sys.stdin.read())
        return 0
    if a.cmd == "stop":
        print(json.dumps(stop(a.reason, flush=not a.current)))
        return 0
    if a.cmd == "mail":
        from .inbox import watch

        if a.once:
            return watch(a.box, once=True)
        import signal

        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # so 'disabled' is logged
        return watch(a.box)
    if a.cmd == "status":
        print(json.dumps(status()))
        return 0
    if a.cmd == "record":
        return _record.run(a)
    if a.cmd == "map":
        from . import songmap

        return songmap.main(a.file, as_json=a.json)
    if a.cmd == "duck":
        return _duck(a)
    if a.cmd == "barge":
        return _barge(a)
    if a.cmd == "flow":
        return _flow_cmd(a)
    if a.cmd == "gain":
        return _gain(a)
    if a.cmd == "timeline":
        return _timeline.run(a)
    if a.cmd == "devices":
        from . import canplay
        from .devices import devices, devices_text

        try:
            d = devices()
        except (canplay.PortAudioMissing, canplay.AudioDidNotStart) as e:
            print(f"mouth: {e}", file=sys.stderr)
            return 1
        out = json.dumps(d, ensure_ascii=False) if a.json else devices_text(d)
        if out:
            print(out)
        if not d["outputs"]:   # nothing PortAudio can play on: a state, never an empty success
            print(f"mouth: {canplay.no_output_line()}", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "voices":
        from ears import heard

        from .voices import voices

        print(json.dumps(voices(sid=heard.caller_session())))
        return 0
    if a.cmd == "resolve":
        from .backends import resolve as _resolve

        try:
            be, voice = _resolve(a.backend, a.voice)
        except ValueError as e:
            print(f"mouth resolve: {e}", file=sys.stderr)
            return 2
        extra = getattr(be, "extra_body", {}) or {}
        print(json.dumps({"voice": a.voice, "backend": be.name, "sends": voice,
                          "ref_audio": extra.get("ref_audio"), "ref_text": extra.get("ref_text")},
                         ensure_ascii=False))
        return 0
    if a.cmd == "render":
        from .audio import render

        text = sys.stdin.read() if a.text == ["-"] else " ".join(a.text)
        try:
            info = render(a.voice, text, a.out, backend=a.backend, speed=a.speed,
                          if_missing=a.if_missing)
        except ValueError as e:
            print(f"mouth render: {e}", file=sys.stderr)
            return 2
        print(json.dumps(info, ensure_ascii=False))
        return 0
    if a.cmd == "audio":
        from .audio import kept

        for meta in kept(voice=a.voice, last=a.last):
            print(json.dumps(meta, ensure_ascii=False))
        return 0
    if a.cmd == "split":
        if a.dry_run and not a.install:
            print("mouth split: --dry-run goes with --install", file=sys.stderr)
            return 2
        if a.install:
            if a.files or a.force:
                print("mouth split --install takes no FILE and no --force", file=sys.stderr)
                return 2
            from . import separator

            return separator.install(dry_run=a.dry_run)
        if not a.files:
            print("mouth split: name a FILE to split, or --install", file=sys.stderr)
            return 2
        from . import split as _split

        return _split.main(a.files, force=a.force)
    if a.cmd == "beats":
        if (a.at is not None or a.for_s != 16.0) and not a.check:
            print("mouth beats: --at and --for go with --check", file=sys.stderr)
            return 2
        from . import beats as _beats

        return _beats.main(a.file, one_s=a.one, check_out=a.check, at_s=a.at, seconds=a.for_s,
                           by=a.by)
    if a.cmd == "serve":
        import signal

        from .player import serve

        # A TERM (a restart between utterances) must run serve's cleanup:
        # release the lock and remove player.pid, not leave a stale one.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        return serve(idle_exit_s=a.idle)
    return 1


def _scope_args(p) -> None:
    """``--device NAME | --call call:N`` and ``--json`` for ``mouth barge|duck|flow``."""
    g = p.add_mutually_exclusive_group()
    g.add_argument("--device", metavar="NAME", help="set or read this output's scope, not the host's")
    g.add_argument("--call", metavar="call:N", help="set or read this call's scope (`call` alone: the only live call); "
                   "lasts until the call ends unless --for")
    p.add_argument("--standing", action="store_true",
                   help="with --device: write the value into mouth.json (devices.<name>), no --for; "
                   "off/reset unset it")
    p.add_argument("--json", action="store_true", help="print JSON (it always does)")


def _scope_of_args(a, verb: str, writes: bool = True):
    """``(scope, key, who, live_calls)`` for a verb's ``--device``/``--call``, or an
    exit code (2) once the reason is printed. A write, and a read of the bare word
    ``call``, run ``find_call`` (the only live call); a read of ``call:N`` does not,
    so an ended call can still be read and reset. Any other word is refused by
    ``scopes.scope_of``, on a write as on a read: ``find_call`` reads every word
    with no colon as the bare form, so ``--call banana`` once set the live call."""
    import re

    from . import output, scopes

    device = a.device
    if device is not None:
        names = output.output_names(rescan=False)
        hit = next((n for n in names if n.lower() == device.lower()), None)
        if hit is None:
            print(f"mouth {verb}: no output named {device}; outputs: {', '.join(names)}", file=sys.stderr)
            return 2
        device = hit
    call = a.call
    bare = call is not None and str(call).strip().lower() == "call"
    named = call is not None and re.fullmatch(r"call:\d+", str(call).strip(), re.IGNORECASE) is not None
    if (bare or named) and (writes or bare):
        try:
            n, _ = output.find_call(call)
        except output.DeviceAbsent as e:
            print(str(e), file=sys.stderr)
            return 2
        call = f"call:{n}"      # find_call's id: call:03 is call:3, bare call the live one (write or read)
    elif named:
        call = f"call:{int(call.split(':', 1)[1])}"   # a read of an ended call: same digits
    try:
        scope, key = scopes.scope_of(device, call)
    except ValueError as e:
        print(f"mouth {verb}: {e}", file=sys.stderr)
        return 2
    live = None     # the probe runs only for --call: up to 1 s on a slow bot
    if call is not None:
        try:
            live = {f"call:{c}" for c, _, _ in output.open_calls()}
        except Exception:  # noqa: BLE001 - a readout never needs the calls to answer
            live = None
    return scope, key, key, live


def _standing(a, verb: str):
    """The names ``--standing`` needs, or an exit code (2) once the reason is printed:
    ``(device)``. Only with ``--device``, never ``--for`` or ``--ignore``."""
    from . import output

    if a.device is None or a.call is not None:
        print(f"mouth {verb}: --standing goes with --device", file=sys.stderr)
        return 2
    if a.for_ is not None or getattr(a, "ignore", None) is not None:
        print(f"mouth {verb}: --standing takes no --for or --ignore", file=sys.stderr)
        return 2
    names = output.output_names(rescan=False)
    return next((n for n in names if n.lower() == a.device.lower()), a.device)


def _standing_write(verb: str, fn, *args) -> int:
    from . import standing
    from .paths import mouth_dir

    try:
        fn(*args, d=mouth_dir())
    except standing.WriteRefused as e:
        print(str(e), file=sys.stderr)
        return 2
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    return 0


def _permitted(verb: str, writes: bool) -> int:
    """0, or 3 once the refusal is printed: a seat without ``barge_permit`` writes nothing."""
    if not writes:
        return 0
    from . import permit

    try:
        permit.check(verb)
    except permit.Refused as e:
        print(str(e), file=sys.stderr)
        return 3
    return 0


def _duck(a) -> int:
    """``mouth duck [off|on [--for T] | reset]``: write, then
    print the readout, so one call confirms the state and when it ends."""
    from ears import heard

    from . import duck_state, duckswitch
    from .paths import mouth_dir

    if a.for_ is not None and a.state not in ("off", "on"):
        print("mouth duck: --for goes with off or on", file=sys.stderr)
        return 2
    if _permitted("duck", a.state in ("off", "on", "reset") or a.for_ is not None or a.standing):
        return 3
    d = mouth_dir()
    if a.standing:
        from . import standing

        dev = _standing(a, "duck")
        if isinstance(dev, int):
            return dev
        if a.state not in ("on", "off"):
            print("mouth duck: --standing goes with on or off", file=sys.stderr)
            return 2
        rc = _standing_write("duck", standing.set_value, dev, "music_duck", a.state == "on")
        if rc == 0:
            print(json.dumps(standing.device_values(dev, d=d)))
        return rc
    sc = _scope_of_args(a, "duck", writes=a.state in ("off", "on") or a.for_ is not None)
    if isinstance(sc, int):
        return sc
    scope, key, who, live = sc
    if a.state in ("off", "on"):
        try:
            for_s = duckswitch.parse_for(a.for_) if a.for_ is not None else None
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        duckswitch.set(d, on=a.state == "on", for_s=for_s, scope=scope, key=key,
                       by=heard.caller_session() or heard.caller_agent())
    elif a.state == "reset":
        duckswitch.reset(d, scope=scope, key=key)
    print(json.dumps(duck_state(d, device=who, live_calls=live)))
    return 0


def _flow_cmd(a) -> int:
    """``mouth flow [on [--for T] | off]``: write, then print the state."""
    from ears import heard

    from . import flow_state, flowswitch
    from .paths import mouth_dir

    if a.for_ is not None and a.state != "on":
        print("mouth flow: --for goes with on", file=sys.stderr)
        return 2
    if _permitted("flow", a.state is not None or a.for_ is not None or a.standing):
        return 3
    d = mouth_dir()
    if a.standing:
        from . import standing

        dev = _standing(a, "flow")
        if isinstance(dev, int):
            return dev
        if a.state == "on":
            rc = _standing_write("flow", standing.set_value, dev, "flow", True)
        elif a.state == "off":
            rc = _standing_write("flow", standing.unset_values, dev, ("flow",))
        else:
            print("mouth flow: --standing goes with on or off", file=sys.stderr)
            return 2
        if rc == 0:
            print(json.dumps(standing.device_values(dev, d=d)))
        return rc
    sc = _scope_of_args(a, "flow", writes=a.state == "on" or a.for_ is not None)
    if isinstance(sc, int):
        return sc
    scope, key, who, live = sc
    if a.state == "on":
        try:
            for_s = flowswitch.parse_for(a.for_) if a.for_ is not None else None
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        flowswitch.set(d, for_s=for_s, scope=scope, key=key,
                       by=heard.caller_session() or heard.caller_agent())
    elif a.state == "off":
        flowswitch.reset(d, scope=scope, key=key)
    print(json.dumps(flow_state(d, device=who, live_calls=live)))
    return 0


def _barge(a) -> int:
    """``mouth barge [N|off] [--duck L|off] [--duck-max S] [--ignore W,..] [--for T] |
    reset``: write, then print the policy, so one call
    confirms what a line gets now and when the override ends."""
    from ears import heard

    from . import barge_state, bargeswitch
    from .paths import mouth_dir

    sets = {"duck_level": a.duck, "duck_max_s": a.duck_max, "ignore": a.ignore}
    words = a.words
    if _permitted("barge", words is not None or a.for_ is not None or a.standing
                  or any(v is not None for v in sets.values())):
        return 3
    d = mouth_dir()
    route = a.route
    if route and not a.standing:
        if a.call is None or words is not None or a.for_ is not None or any(v is not None for v in sets.values()):
            print("mouth barge: --route alone goes with --call (a what-if), or with --standing", file=sys.stderr)
            return 2
    if route and a.standing and words == "reset":
        print("mouth barge: --route with --standing sets values; reset takes none", file=sys.stderr)
        return 2
    if a.standing:
        from . import standing

        dev = _standing(a, "barge")
        if isinstance(dev, int):
            return dev
        if words == "reset":
            if a.duck is not None or a.duck_max is not None:
                print("mouth barge: reset takes nothing else", file=sys.stderr)
                return 2
            rc = _standing_write("barge", standing.unset_values, dev, standing.BARGE_KEYS)
        else:
            todo = [(k, v) for k, v in (("barge_words", words), ("barge_duck_level", a.duck),
                                        ("barge_duck_max_s", a.duck_max)) if v is not None]
            if not todo:
                print("mouth barge: --standing goes with N, off, --duck, --duck-max or reset", file=sys.stderr)
                return 2
            for k, v in todo:    # check every value before the first write
                try:
                    standing._check(k, v)
                except ValueError as e:
                    print(str(e), file=sys.stderr)
                    return 2
            rc = 0
            for k, v in todo:
                rc = (_standing_write("barge", standing.set_route_value, dev, route, k, v) if route
                      else _standing_write("barge", standing.set_value, dev, k, v))
                if rc:
                    break
        if rc == 0:
            print(json.dumps(standing.device_values(dev, d=d)))
        return rc
    sc = _scope_of_args(a, "barge", writes=(words not in (None, "reset")
                                              or any(v is not None for v in sets.values())
                                              or a.for_ is not None))
    if isinstance(sc, int):
        return sc
    scope, key, who, live = sc
    if words == "reset":
        if any(v is not None for v in (*sets.values(), a.for_)):
            print("mouth barge: reset takes nothing else", file=sys.stderr)
            return 2
        bargeswitch.reset(d, scope=scope, key=key)
    elif words is not None or any(v is not None for v in sets.values()):
        try:
            for_s = bargeswitch.parse_for(a.for_) if a.for_ is not None else None
            bargeswitch.set(d, words=words, for_s=for_s, scope=scope, key=key,
                            by=heard.caller_session() or heard.caller_agent(), **sets)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
    elif a.for_ is not None:
        print("mouth barge: --for goes with N, off, --duck, --duck-max or --ignore", file=sys.stderr)
        return 2
    print(json.dumps(barge_state(d, device=who, live_calls=live, route=route)))
    return 0


def _gain(a) -> int:
    """``mouth gain VOICE [DB|reset]``: write, then print
    the readout, so one call confirms what the voice's next line gets."""
    from ears import heard

    from . import level, voices
    from .paths import mouth_dir

    d = mouth_dir()
    cascaded = voices.cascade(heard.caller_session(), voices.LINE_KEYS)   # as say() reads it
    try:
        if a.value == "reset":
            level.reset_gain(a.voice, voices.lufs_setting(cascaded=cascaded, d=d)[0], d)
        elif a.value is not None:
            level.set_gain(a.voice, level.parse_gain(a.value), d)
        print(json.dumps(level.gain_state(a.voice, d, cascaded)))
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
