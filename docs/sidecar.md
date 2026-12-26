# The audio sidecar: a song's stems and instrumental, in the folder beside it

A played file's separated parts live in a hidden folder next to it, its
sidecar: `.<file>.d/`, a dot, then the file's full name with its extension.
`mouth split FILE` writes one layout there, four stems, the instrumental and
a `split.json` manifest. `mouth play` reads it, and so does `mouth play
--stem`. The mouth also reads, and never moves or writes, three older layouts
that other tools leave on disk. This page is the contract for any tool that
reads or writes these folders. How the mouth plays them is in
[mouth.md](mouth.md#play-music-or-a-sound).

A file played by URL is the exception: its sidecar is never beside it
([A URL source's sidecar](#a-url-sources-sidecar)).

## What `mouth split` writes

For a played file `<dir>/<name>`, where `<name>` keeps its extension and
`<dir>` is the real folder (links resolved first):

```text
<dir>/.<name>.d/                 e.g. .01-song.m4a.d/
  stems/vocals.flac
  stems/drums.flac
  stems/bass.flac
  stems/other.flac
  mixes/instrumental.flac        drums + bass + other
  split.json                     the manifest: what made them, from which bytes
```

- **FLAC, 16-bit, 44.1 kHz, stereo.** The instrumental is the sum of the
  `drums`, `bass` and `other` stems. If any of the five would clip, all five
  are scaled down by one common gain, so the stems still sum to the
  instrumental; the manifest records it as `peak_scaled_db`.
- **All at once.** A split writes into `.<name>.d/.split-<pid>/`, then
  renames `stems/`, `mixes/` and `split.json` into place. An older set is
  moved aside to `.old-<pid>/` first and removed after. A reader never sees
  half a set, and a split that fails leaves none. A later split removes any
  `.split-*` or `.old-*` folder left behind.
- **Someone else's folder is left alone.** A `.<name>.d/` that holds
  `stems/` or `mixes/` with no `split.json` was filled by hand or by another
  tool. `mouth split` refuses it (exit 2) unless `--force` is given.
- **Other files are kept.** Only `stems/`, `mixes/` and `split.json` are
  replaced; anything else in the folder is never touched.

## The manifest, `split.json`

One JSON object. A reader ignores keys it does not know.

| Key | What it holds |
| --- | --- |
| `version` | `1`, the layout this page describes. |
| `separator` | `demucs`. |
| `model` | `htdemucs` ([models.md](models.md#htdemucs)). |
| `signature` | The model file's signature, `955717e8`. |
| `versions` | The separator's package versions, such as `demucs` and `torch`. |
| `device` | Where it ran: `cpu`. |
| `split_s` | Seconds the split took. |
| `made_t` | When it was made, Unix seconds. |
| `source` | The bytes it was made from: `name`, `size`, `mtime_ns`, `duration_s`; for a URL source also `sha256`. |
| `outputs` | Each output's path inside the folder: `vocals`, `drums`, `bass`, `other`, `instrumental`. |
| `levels_db` | RMS levels in dB, measured before any scaling: `mix`, `vocals`, `instrumental`. |
| `peak_scaled_db` | The common gain applied to keep the outputs from clipping, or `null`. |
| `verdict` | `music`, or `speech` when the instrumental is 20 dB or more below the mix. |

- **Staleness.** When the source's size and `mtime_ns` match `source`, the
  outputs are current. When they differ, the source's duration is probed
  (`ffmpeg -i`). Within 1 s of `duration_s` the outputs are still current, so
  a re-tag never forces a new split. Anything else is stale: another length,
  no duration, or a manifest that cannot be read. A stale folder is skipped
  whole, and the read goes on to the next layout.
- **The verdict.** A file judged `speech` (a podcast, a voice memo) plays as
  it is by default, from then on; `mouth play --instrumental` still plays its
  instrumental.

## A URL source's sidecar

A file played by `file://` or `http(s)://` URL belongs to someone else: a
kept copy in another tool's store, or a download in the mouth's own play
cache. The mouth writes nothing beside it. Its sidecar is in the mouth's own
folder, keyed by the sha256 of the file's bytes, in the same layout:

```text
<mouth dir>/url-sidecars/
  <sha256>/                      stems/, mixes/, split.json, as above
  .paths/                        which real paths were played by URL, and their sha256
```

- **Which files.** `mouth play URL` records the file's real path before
  anything reads its sidecar. From then on that path uses
  `url-sidecars/<sha256>/` for every reader and writer: the instrumental,
  `--stem`, autosplit's split and `mouth split FILE`, however the file is
  named. A file never played by URL keeps `.<name>.d/` beside it.
- **Keyed by the bytes.** Two files with the same bytes share one folder.
  The file is read once to hash it; a later play costs one `stat` while its
  size, mtime and inode are unchanged.
- **Staleness.** The manifest's `source.sha256` is the folder's key, so the
  outputs are current with no duration probe. A file that changed since it
  was hashed finds nothing, with no duration fallback: it plays as it is, or
  waits for its split. The next play hashes it again and uses the folder for
  its new bytes; a split of it writes there and leaves the old folder as it
  was.
- **Kept.** A folder outlives its file (a swept or expired download, a
  deleted copy), so the same song played again finds its stems at once.
  Nothing removes these folders.

## What the mouth reads

Four layouts, first hit wins. They are read, never moved or written.

1. `.<name>.d/`, the layout above.
2. `<name>.d/`, the same folder with no dot.
3. `<base>.d/`, where `<base>` is the name without its extension.
4. Raw separator outputs inside any of those folders, in the same order:
   `htdemucs*/<base>/<part>.*` (Demucs's own output tree), then, for the
   instrumental only, `mlx-roformer/no_vocals.*`.

- **An instrumental** is `mixes/instrumental`, then `mixes/karaoke`, then
  `stems/instrumental`, in each of folders 1 to 3; then `no_vocals` in step 4.
- **A stem** is `stems/<NAME>` in each of folders 1 to 3, then `<NAME>` in
  step 4. The names are `vocals`, `drums`, `bass` and `other`.
- **Extensions, best first:** `flac`, `wav`, `aiff`, `aif`, `m4a`, `mp3`,
  `ogg`, `opus`. A folder that holds both `instrumental.wav` and
  `instrumental.flac` gives the FLAC.
- **Only folder 1 is judged stale,** because only it carries a manifest. A
  `.<name>.d/` with no `split.json` is read as it stands.
- **Two sidecars can sit side by side:** `song.flac.d/` from another tool and
  `.song.flac.d/` from the mouth. The mouth reads both, the dot folder first.
- **A mailed play stays inside the sounds directory.** For a play mailed from
  outside, an instrumental or stem is used only if its real path, links
  resolved, is inside the sounds directory, as its source file must be.

## The beat map, `beats.json`

`mouth beats FILE` writes it in the folder `mouth split` writes, beside
`split.json`, and a made split writes it too. One JSON object; a reader
ignores keys it does not know.

| Key | What it holds |
| --- | --- |
| `version` | `1`. |
| `made_t` | When it was made, Unix seconds. |
| `grid` | `line` or `beats`; absent is `line`. |
| `source_stat` | Beat This! maps: the song's `size` and `mtime_ns`. |
| `stem` | Drum-stem maps: the stem, inside the folder. |
| `stem_stat` | Drum-stem maps: that stem's `size` and `mtime_ns`. |
| `beat_s`, `bpm` | The beat's length in seconds, and the tempo. |
| `beats_per_bar`, `bar_s` | Beats in a bar, and the bar in seconds. |
| `bar1_s` | Where bar 1 starts: the first bar at or after 0 s. |
| `one` | The downbeat the bars count from: `t`, `bar`, `by`. |
| `fit` | How it was fitted; its keys depend on `fit.by`. |
| `beat` | Who named the beat: `by`, `first_s`, `snare`. |
| `beat_times` | Beat This! maps: every beat it found, seconds. |
| `downbeat_times` | Beat This! maps: every downbeat it found. |
| `bar_times` | `beats` grids: where each bar starts. |
| `beat_this` | Beat This! maps: its `versions` and `run_s`. |

- **Two kinds of grid.** A `line` grid: beat `k` falls at `bar1_s + k *
  beat_s`, bar `k` at `bar1_s + k * bar_s`. A `beats` grid, for a song whose
  tempo drifts or changes: bar `k` starts at `bar_times[k]` (bar 1 being the
  first at or after 0 s), the beats are `beat_times`, and before the first
  and after the last the bars go on at the length of the nearest four.
  `beat_s`, `bpm` and `bar_s` are then medians, for show: a reader that
  places anything reads the lists. A reader that knows only the line reads a
  `beats` grid wrongly, so it must check `grid`.
- **Beat This!** (`fit.by` `beat_this`): CPJKU's beat and downbeat tracker
  ran on the song itself, the whole mix. `beat_times` and `downbeat_times`
  are what it found, on its 20 ms frames. A `line` is a least-squares line
  through the beats, dropping any more than 40 ms off it, held to the same
  limits as the kicks' (`beats_used`, `scatter_ms`, `drift_ms`); the one is
  the beat most downbeats fall on (`one_votes`, their share of
  `one_voters`), and a line holds only when that share is 60 % or more. With
  fewer than five downbeats on it, the one is a guess (`beat.one` is
  `guess`, `one.by` is `guess`). A `beats`
  grid holds when 95 % of the beat intervals are within 12 % of their
  neighbours' median (`regular`) and 75 % of the bars are one length
  (`bars_at_length`); `fit.line` says why no line held.
- **A line from the kicks** (`fit.by` absent). Beat `k` falls at `bar1_s + k * beat_s`. The
  tempo is the one the drum stem's kick times pile up at when folded at the
  beat, and the line is fitted by least squares through the kicks at the
  fullest place in the beat, so the tempo holds for the whole song. The
  kicks need not be on every beat: `kicks_used` counts those on the line.
  A song whose tempo drifts or changes is refused, not stored: `drift_ms`
  is the most the line is off the kicks in any 16 beats. Between `span_s`
  the kicks were heard; outside it the grid is the same line carried on.
- **`beat.by`** is `snare` when the stem's snare band vouched for the line:
  its onsets, folded at two beats, sit in one place on the line's eighths
  for the whole song. The beat is then where the snare says, which is half
  a beat off the line (`snare.shift` is `half`) when most kicks are on the
  "and". It is `kicks` when no snare vouched; the line then keeps at least
  80 % of the kicks. `snare` holds what was measured: `onsets`, `share`,
  `share_3`, `off_ms`, `moves_ms`, and `why` when it did not vouch.
- **`one.by`** is `beat_this`, `guess` or `named` (`mouth beats --one
  SECONDS`, with `named_s` the moment given). The guess is the first kick on
  a beat (`beat.first_s`); a beat the snare falls on is passed over, since
  the snare is on 2 and 4. A named one on a `beats` grid moves every bar by
  the same number of beats.
- **Current:** a Beat This! map while the song's size and mtime equal
  `source_stat`, whatever the split; a drum-stem map while the split's
  outputs are current and the drum stem's size and mtime equal `stem_stat`.
  A new split makes a new stem, so a drum-stem map, and a `named` one with
  it, must be made again. A stale map is ignored, never moved or removed.

## Where a split's state is kept

Not in the sidecar. `<mouth dir>/splits/` holds one status file per source
(`running`, then `done` or `failed`), the host's split speed for the next
estimate, the split log and the lock that lets one split run at a time.
`mouth status` lists the running splits. They are the mouth's own records,
not part of this contract.
