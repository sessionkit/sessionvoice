---
name: ears
description: >-
  The kit's way to talk: speak with `mouth say` and listen with the ears
  (`ears-arm`), the default over VoiceMode's converse, which is used only
  when the user asks for converse by name. Use when the user asks the agent
  to talk, speak, listen or use voice; when an agent should answer to its
  name in the room, keep a listener armed across turns, or know which wake
  rules to drop in a shop, on a call, or while the user thinks aloud; and to
  speak one line at a time on the user's device.
tokens: 134/3715/7711  # seed/body/extras
---

# ears

> **The ears are the room.** One capture on this machine hears everything
> the user says and writes it to the heard log,
> `<root>/logs/conversations/heard_<date>.jsonl`, where `<root>` is voice's
> state root (`ears home state-dir` prints it): `$SESSIONVOICE_HOME`, else
> `~/.sessionkit/voice/state`, or the old `~/.sessionvoice` or `~/.voicemode` on
> a host that already keeps the log there. On a fresh host that also runs VoiceMode's
> `converse`, set `SESSIONVOICE_HOME=~/.voicemode` (or `VOICEMODE_BASE_DIR`), so
> that both write one log. Every agent in the room reads the same log;
> nobody owns it. Converse is someone dialling in; the ears are being there.

Several agents in one seat? See the sessionkit skill's card, "Several agents in one seat".

## Talking with the kit: mouth and ears by default

**With the kit, an agent talks through the kit's own mouth and ears: it
speaks with `mouth say` and listens by arming the ears with `ears-arm`. That
is the default whenever the user asks it to talk, speak, listen or use voice,
even on a host that also has VoiceMode's `converse` tool. It uses `converse`
only when the user asks for converse by name.**

## Power moves

`ears-arm` and `ears-count` are on PATH by bare name, through the plugin's
`bin/`; `scripts/ears-arm` and `scripts/ears-count` still work. The rest run
from `scripts/`.

- `ears-arm <seat> [talk|alone|room] [names-regex] [--dry-run]`:
  arm the ONE waiter for your seat, in the right mode. Run it with the Bash
  tool's `run_in_background: true`, never a trailing `&`. It execs
  the plugin's own `bin/heard-first`, found from where `ears-arm` sits, so
  a plugin installed mid-session arms before a restart (by
  `scripts/ears-arm`: the bare names wait for the restart); when it fires, read its output, then run it AGAIN (re-arm
  on every fire). The mode defaults to `talk`; the names regex defaults to
  your seat name. `--dry-run` prints the command and arms nothing.
- `ears-count <seat>`: how many waiters are up for your seat, by
  the `cut:<seat>` rule, so one armed by hand with another state file counts
  too. Run it BEFORE arming; two waiters means two wakes per line. One,
  always.
- `scripts/ears-mid-turn [S]`: fires once the user has talked S seconds
  (default 8) in one turn, with the partials so far, so you can start on a
  long ask before it ends. Arm it only while you are in conversation;
  re-arm only on its own fire.
- `scripts/ears-mouth-tail [--back N] [--heartbeats]`: one live view of
  what the ears heard and what the mouth said, for debugging.
- `mouth record start|stop|status`: tape what the mouth plays (never ffmpeg
  avfoundation); the `mouth-record` skill atom in the sessionvoice store says how.
- `mouth say --device <the user's device> --voice <yours> --hold turn-end --expires 300 "..."`:
  speak one line. Pass `--voice <yours>`, or set it once (docs/mouth.md,
  "Your voice") and leave it off. `--interest high` for a question (the
  reply wakes you sooner). `mouth amend <utt> "..."` rewrites it while
  queued;
  `mouth status` shows what is playing; `mouth devices` lists the device
  names `--device` takes. The `said` record in the heard log says `cut` and
  why.
- `mouth duck off --for 30m` (or `on`): music stops dipping under speech
  for a while (karaoke), then the setting applies again. `mouth duck`
  shows the state and time left; `mouth duck reset` ends it now. A
  per-call `mouth play --duck`/`--no-duck` still beats it.
- `mouth play FILE --device <the user's device>`: to play music or a
  sound for the user, use `mouth play`, never a separate player. It ducks
  under speech and mixes with the mouth's lines. `--start`/`--end` take a
  section, `--volume N` its level, and `mouth retract <utt>` stops it
  (docs/mouth.md, "Play music or a sound").
  - A song plays its instrumental, without the vocals, by default. When
    one must be made first, `mouth play` prints one stderr line saying so
    and about how long; tell the user, since nothing plays until it is
    made. `--no-instrumental` plays the file now, vocals and all.
  - A line naming `mouth split --install` means no separator is installed
    (about 1 GB): pass it on, and install only if the user asks.
  - `--stem drums,bass` plays a song's stems, once `mouth split FILE` has
    made them.
  - `mouth play --find "No Scrubs TLC"`: play a song by name, when the
    host's `mouth.json` sets `play_finders`. `--matches list` shows the
    matches without playing; `--pick N` plays one (docs/mouth.md, "Find a
    song").
- `SwitchAudioSource -c -t output` (if installed) names the user's output
  device now: a headset, or the built-in speakers. A headset vanishing from
  the list usually means it moved to a phone: a call.

## The modes (which rules to drop, and when)

Every rule wakes you on the FIRST line it matches. Fewer rules, fewer
wakes.

- **`talk`**: the user is talking with you. Rules: turn, your name, `?`,
  cut, reply.
- **`alone`**: the user is thinking aloud, or answering at length. Rules:
  turn, your name, cut.
- **`room`**: other people, a shop, a call, driving alone. Rules: "hey" plus
  your name only (partial and turn), cut. Not the bare name: a mention to
  someone else in the room must not wake you. Speech-to-text hears "hey" as
  hey, hay, or a; the script covers all three. Set your own with
  `EARS_OPENERS`, and `EARS_NAME_FIRST=1` to also wake when your name opens
  the user's turn ("Carol, ..."). The measured traps:
  - `and` as an opener wakes you on a mention: "some stuff for you and
    Carol" is not a call to Carol.
  - `a` wakes a name that is a common noun: "a scout" is not a call to an
    agent named Scout. If your name is a word, arm with
    `EARS_OPENERS='hey|hay'`.
  - **"Hey everyone" wakes every seat, by default**, like @here in a chat.
    The words are `everyone|everybody`; `EARS_EVERYONE='...'` replaces
    them and `EARS_EVERYONE=` turns it off. Your own names and openers are
    extras on top of the standard, not a replacement for it.
  - **The user's reply to your last line wakes you** (`reply:<seat>`, on by
    default in room mode). It only fires when YOUR line was the last one
    spoken, so the answer to your question reaches you with no name in it.
    `EARS_REPLY=0` turns it off.
- **How long you stay woken after an exchange is the pager's, not the
  waiter's**: one setting, `linger` (see the pager skill). The waiter
  keeps no number of its own.
- **Any mode, `EARS_SPEAKERS='alice,bob'`**: only a line the speaker
  side-car names as one of those people wakes you. Use it when a machine's
  own mouth, or someone else, could say your wake words.

- `?` (`partial:\?`) fires on questions as they form. It is right when the
  user is asking you; it is false more than half the time (56%, measured)
  when they are talking to themselves. Drop it the moment you can tell
  they're alone.
- `reply:<seat>` wakes you on the answer to your last line. Drop it during
  a long reply, or every pause wakes you.
- Bare `turn` fires on EVERY turn. In a shop that is every word to the
  shop assistant. `room` mode drops it: only "hey" and your name reach you.
- Say which mode you are in when you change it; users want to know.

### More than one agent in the room

- **When the user talks with more than one agent, `room` is the
  default.** People talk ABOUT an agent as often as TO it: "Carol's written up
  some skills" should not wake Carol.
- **A waiter keeps the rules it was armed with.** After this skill changes,
  kill yours by pid and re-arm, or you are on the old rules.
- **Being mentioned isn't being asked.** If a mention reaches you anyway (a
  ride-along line mid-work), don't answer it.
- **Riding along is a hook, not the waiter.** Every mic line reaches your
  session only if your launch directory's `.claude/settings.local.json`
  runs the heard hook on `PostToolUse` and `PostToolBatch`: with the ears
  package, `ears heard hook || exit 1`, the canonical heard hook (the `ears`
  command must be on the hook's PATH, not just the Bash tool's; see
  `ears heard hook --help`). It takes effect on your next tool call, with no
  restart. It prints `[heard ...]` lines after each tool call. If you also
  get heard mail (`heard+room`), run it as
  `ears heard hook --partials-only || exit 1` (or set
  `EARS_HEARD_PARTIALS_ONLY=1`): finished turns reach you by mail, so the
  hook then carries only the partial preview and the shown events. It has no sieve yet: every agent that has it
  sees every line. Waking stays `ears-arm`, so you can ride along on
  everything and wake only on your name. A debug view's "X's waiter read
  it" means the waiter scanned the line, not that it was delivered; "rode
  to X" is the hook delivering it.

## Speaking: the rules that cost the user nothing

- **Reply in the batch you are in.** When the user's turn wants an answer
  and you have the right words, put `mouth say` in the tool batch you are
  about to run, beside the other calls, not in a batch after them. Every
  batch you finish first is silence the user sits through. A check can
  run in the same batch: if it changes the answer, `mouth amend` the line
  while it is queued, or say the correction next.
- **One line in flight.** Three queued lines cut the user off; one
  repeated. If you must add, `mouth amend` the queued one.
- **Hold to turn end.** A line on a room device waits for the user's turn
  to finish by default (`--hold turn-end` says so explicitly); a line spoken
  over them is a line they never hear. A line that must interrupt uses
  `--now`. `--hold none` plays at once without cutting the line playing.
- **A cut is on you.** The `said` record carries `cut: true` and a reason:
  `barge-in` (the user spoke over you: say it again, shorter),
  `device-lost` (their headset dropped), `device-absent` (you named a
  device that isn't there: `mouth devices`), `open-failed` (the device is
  there but would not open; `detail` says why).
- **Chopping has a number.** A played `said` row carries `device_gaps`,
  `device_gap_s` and `device_gap_max_s`. `device_gaps > 0` means the machine
  was too busy to feed the audio (its callback ran late), not the line or the
  voice. `underruns` is different: synthesis fell behind. Both are 0 on a
  clean line; on `null` and `call:` the `device_gap*` fields are always 0.
- **Speak only when something changed.** No sign-offs, no "still
  listening".
- **Identifiers are unspeakable.** Say what it means; put the id in writing.
- **A list goes in writing**, not speech; people read a list, they can't
  repeat one back.
- **A line that ends your turn: `--over`.** When the say is the last thing
  the turn does, `mouth say --over "..."` lets sessionmail's pager stop the
  turn at it (if the seat's `over` switch is on), so the model is not called
  once more only to stop. The mark is left only once the line is accepted.
  Join anything after it with `&&`, never `;` or a pipe: a chain's exit
  status is its last command's, and a failure it hides ends the turn
  unread. Never flag a say that runs in the background (`&`, or a
  background call): a later denied say could then end the turn unsaid. A
  turn ended this way plays no stop sound.

## Reading the room from the log

- A `device` change from a headset to the built-in microphone mid-sentence:
  the headset went to a phone call. Go to `room` mode; speak on `default`
  only if the user calls you.
- `event` records with no text every 15 s: silence. The user is away or
  listening.
- "Hello?" on the built-in mic after a headset vanishes: they're on the
  phone.
- Self-talk has "what was I gonna say?", "so...", lists said to no one.
  That's `alone`.
- The user says your name: back to `talk`. Restore the rules you dropped.

## Where the state lives

`ears-arm` keeps the waiter's place in `<your home>/heard.state`, so a
re-arm catches up on what landed while it was down (no gaps). Your home is
`$EARS_HOME` if set; else your seat's home in sessiontools, asked of tools
(`session path agent`), if one exists; else `~/.<seat>`; else the old shared
`~/.ears` while a host still has one; else voice's own
`<state root>/seats/<seat>/`, which `ears-arm` makes. A new host makes no
`~/.ears`.

## Not in this skill

- **The capture**: one per machine, run as a service, not by an agent.
  With the sessionvoice plugin, `/ears-setup` walks through it: `ears backends`,
  `ears install`, then `ears services install` (`--only stt,mouth` first;
  `room` is the always-on microphone, so ask the user; `call` only with a
  Delta Chat bot). `ears services status` shows what runs; `ears services
  uninstall` stops it. If the heard log stops growing, check
  `ears services status` first.
- **Converse** (VoiceMode's `converse` tool): not the kit's way to talk. Use
  it only when the user asks for converse by name; otherwise speak with
  `mouth say` and listen with `ears-arm`. It takes the conch and does not
  know about the ears or the mouth.
