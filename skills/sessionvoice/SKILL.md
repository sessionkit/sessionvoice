---
name: sessionvoice
description: >-
  The index of the kit's voice: load it first for any voice ask (talk,
  speak, listen, play music, flow, record) and it names the skill or doc
  for the job, and how to check each part is installed. The kit talks
  with `mouth say` and listens with the ears, the default over
  VoiceMode's converse, which is used only when the user asks for it by
  name.
tokens: 101/914/0  # seed/body/extras - run `skill tokens` after edits
---

# sessionvoice

> **One package, four parts.** The **ears** hear the room and write every
> turn to one heard log. The **mouth** speaks one line at a time and plays
> music, all through one queue. **Flow** puts a line's stressed syllable
> on the beat of the music under it. **Talk** is the live view in a
> browser, for a person; an agent never drives it.

**The kit talks through its own mouth and ears.** Speak with `mouth say`,
listen with `ears-arm`. Use VoiceMode's `converse` only when the user asks
for converse by name.

## Which skill or doc

| You want to                     | Load or read                          |
| ------------------------------- | ------------------------------------- |
| listen, answer to your name     | skill `ears`                          |
| speak a line, amend, retract    | skill `ears` (Speaking)               |
| play music, find a song, split  | [mouth.md](../../docs/mouth.md)       |
| pick a device, a voice          | [mouth.md](../../docs/mouth.md)       |
| know how barge-in cuts a line   | [barge-in.md](../../docs/barge-in.md) |
| speak lines on the beat (flow)  | [mouth.md](../../docs/mouth.md)       |
| set up the capture services     | command `/ears-setup`                 |
| open the live view              | [talk.md](../../docs/talk.md)         |
| what each extra installs        | [dependencies.md][deps]               |
| what this index is              | skill `sessionvoice` (this one)       |

[deps]: ../../docs/dependencies.md

In docs/mouth.md, flow is in "Flow on" and the "Flow needs the `flow`
extra" note under "Play music or a sound".

## Is it installed? One list

Each part, and the command that shows it is there. None of them changes
anything.

| Part          | Check                                     |
| ------------- | ----------------------------------------- |
| ears, capture | `ears services status`                    |
| speech server | `ears backends`                           |
| mouth         | `mouth status`                            |
| flow extra    | `python -m mouth.kokoro_stamps` (exit 0)  |
| spaCy model   | the same; it names `en_core_web_sm`       |
| separator     | `mouth split --install --dry-run`         |
| Talk          | `talk --help`                             |

- **Flow is opt-in.** A kit install asks for `sessionvoice[capture]`
  only, so flow is not there unless it is asked for, and a reinstall
  drops it again. To add it: `pip install 'sessionvoice[flow]'` (or the
  `flow` extra in whatever installed sessionvoice), then spaCy's small
  English model, which is not
  on PyPI: `python -m spacy download en_core_web_sm`. Then
  `python -m mouth.kokoro_stamps` prints `"available": true` and exits 0.
- **The separator** (for `mouth split` and instrumentals) is built on
  demand: `mouth split --install` builds it (about 1 GB), and `--dry-run`
  says what it would build and fetch.
- **No capture?** `/ears-setup` walks through `ears backends`,
  `ears install` and `ears services install`. The room microphone is
  always on, so ask the user first.

## Not in this skill

- How to arm, listen and speak: skill `ears`.
- Each part's contract: the docs in `docs/` (start at
  [architecture.md](../../docs/architecture.md)).
