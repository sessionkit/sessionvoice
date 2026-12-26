# Corollary discharge: how the ears know the mouth's words

When the mouth speaks, the microphone can hear it. Three parts of
sessionvoice must then tell the mouth's own words from a person's. None of
them does it by sound. The mouth writes down what it is saying as it says
it, and each part compares the words that were heard with that copy.

Brains do the same. A copy of the command to speak goes to the hearing
areas, which then expect the sound and respond to it less. The copy is an
*efference copy*. The signal it becomes on the hearing side is the
*corollary discharge*. So yes, that is what this is called. The
neuroscience is at the end, as background.

- **For whom:** anyone asking why the mouth did not cut itself off, why a
  heard line was named as an agent's, or why barge-in is off on speakers.
- **Measured at:** `2144e11` (origin/master). The counts are one day on one
  Mac, a day when 584 of the mouth's 618 lines went to AirPods.

## The copy: the mouth writes down what it says

The mouth and the ears are separate processes. They share one file, the
heard log (`heard_YYYY-MM-DD.jsonl`, [logs.md][logs]).

- When a line starts, the mouth writes a `saying` row: the line's `utt`,
  the agent that sent it, its text and the time (`player._saying`).
- When it ends, the mouth writes a `said` row: the time, and how much of
  the text was played if the line was cut (`player._said`).
- The ears write what the microphone heard to the same file: a `partial`
  row each time the recogniser has more words, then the turn.

So for any heard words there is a record of which line was playing at that
moment, and of its words. That record is the copy. The three readers below
all take it from this file. Nothing is taken out of the audio.

## Three readers compare what was heard with the copy

### 1. Who said it: the speaker side-car

`speakers/speaker-sidecar2.py` names the speaker of each heard line by
voice. An agent's voice is nobody it has enrolled, so by voice alone the
mouth's lines came out as `other`. `mouth_name` names them from the copy:

- **Window:** the heard words overlap a mouth line, from 0.5 s before it
  started to 1.5 s after it ended (`--mouth-tail`).
- **Test, during the line:** at least half the heard words are words of
  that line.
- **Test, after the line:** the heard words must hold the line's *last*
  words, in order, and those must be at least half of what was heard. So
  a person's "Anything." after a line ending "... say anything" stays
  theirs.
- **Result:** the side-car's row for those words, in the speakers file
  (`speakers_YYYY-MM-DD.jsonl`), carries `mouth_utt`: which line. If the
  voice was `other`, the row is named as the line's agent, with
  `speaker_by: "mouth"` (named from the copy, not by voice). A voice the
  side-car knows, talking over the line, keeps its name.

### 2. Whose turn it is: the capture

`src/ears/listen/speakers.py` ends a turn where the speaker changes. While
the mouth holds the turn, one partial in a known person's voice takes it
over. But the voice matcher sometimes scores the line's last word as that
person. So the partial is first checked against the line's text with
`is_echo` (below), and an echo does not take the turn (`guard_flags`,
`_holders`).

### 3. Whether words may cut the line: barge-in

`src/mouth/hold.py` cuts a playing line when the user says 2 words of
their own ([barge-in.md][barge]). While the line plays it polls the heard
log and weighs each new partial against the copy (`barge`):

- **Window in the text:** only the stretch of the line the microphone
  could be hearing now, from 8 s behind the playhead to 3 s ahead of it
  (`near`, `BACK_S`, `AHEAD_S`). Against a whole long line, every common
  word would match.
- **Window in time:** only partials said after the line's first frame, and
  written within 4 s of their audio (`BARGE_FRESH_S`).
- **Echo, the whole partial** (`is_echo`). One word: it is in that
  stretch. More words: at least 70% of the partial is one run of the
  line's words, in order (`ECHO_RUN`). Or, when the partial has 4 or more
  content words, 85% of them are the line's, with one letter's difference
  allowed in a word of 4 letters or more (`ECHO_BAG`, `BAG_MIN`). An echo
  is skipped whole.
- **Own words, one by one.** In a partial that is not an echo, a word that
  is in the line does not count toward the 2. Nor does filler.

Each weighing is one `barge` record in the mouth's log (`ears-mouth.log`).
This one is from 23:11:59 on 26 Nov, shortened:

    {"kind": "barge", "text": "would be", "skip": "echo",
     "dropped": {"echo": ["would", "be"]}, "count": 0, "need": 2,
     "verdict": "wait"}

After a cut, the same test decides whether the user's turn answered the
question or only repeated it (`answered`). There the copy is the part that
was played, plus 0.5 s (`CUT_ECHO_AHEAD_S`).

## How often, on one day

| Reader           | Weighed            | Matched the copy            |
| ---------------- | ------------------ | --------------------------- |
| Speaker side-car | 26,796 heard lines | 123, of which 45 renamed    |
| Barge-in         | 410 records        | 24 echo, 4 with own words   |

The matches are few because nearly every line went to AirPods, and there
the microphone seldom hears the mouth.

## Where the likeness holds, and where it ends

It holds in four ways:

- The part that speaks makes the copy, and the copy reaches the part that
  listens.
- The copy is used to expect one's own sound and set it aside. It does not
  make the listener deaf: a person talking over the line is still heard.
- It is timed. Only what could be heard now is expected: the stretch near
  the playhead, and 1.5 s after the line ends.
- Without the copy, one's own speech is taken for someone else's. A mouth
  line with no `saying` row is named by voice alone, and an agent's voice
  is usually `other`.

It ends in four ways:

- **Words, not sound.** A brain turns down its response to the sound
  itself. Sessionvoice compares text, after the recogniser has run. Nothing
  is subtracted from the audio: there is no echo canceller that takes the
  mouth's output as its reference.
- **So it fails on loudspeakers.** There the microphone hears the line
  garbled, the words no longer match, and a line would cut itself.
  Barge-in is on for headphones and calls only (`BARGE_DEVICES`).
- **After the fact.** The side-car names a partial about 0.4 s after it is
  written (the median, measured in `hold.py`). A brain's signal is there
  before the sound.
- **Yes or no.** A brain's damping is graded: the less a sound matches
  what was expected, the less it is damped. Ours is a set of thresholds.

## Background: the neuroscience

This section is background. It describes brains, not this code.

In 1950 Sperry, and separately von Holst and Mittelstaedt, proposed that a
moving animal sends its senses a copy of its own motor command, so that they
can tell the changes it causes from changes in the world. Sperry called the
signal a corollary discharge; the others called it an efference copy. The
two names are often used as one. When they are told apart, the efference
copy is the copy of the command, and corollary discharge is the wider name
for any such signal from the motor side to a sensory one ([Crapse and
Sommer, 2008][crapse]). A singing cricket shows it in a single cell: an
interneuron fires with each chirp and inhibits the hearing pathway, which
keeps the cricket's hearing from being dulled by its own song ([Poulet and
Hedwig, 2002][cricket02], [2006][cricket06]). In people, the hearing cortex
responds less to one's own speech while speaking than to a recording of it,
and the damping fades when the sound is altered so that it no longer matches
what was expected ([Ventura and others, 2009][ventura], describing Houde and
others, 2002). Inner speech seems to send the copy too: silently saying a
sound damps the response to that same sound, heard at that moment, and not
to a different one ([Whitford and others, 2017][whitford]). A long-held
hypothesis, going back to Feinberg in 1978, is that the voices heard in
schizophrenia are inner speech whose copy fails, so that it is not marked as
one's own. The damping while talking is weaker in patients ([Ford and
others, 2001][ford01]), but its size has not been shown to follow the
hallucinations, so the link is not settled ([Ford and others,
2014][ford14]).

## Go deeper

- [barge-in.md][barge]: the dip, the cut and the replay, and the knobs.
- [logs.md][logs]: the heard log, the `saying`, `said` and `partial` rows,
  and the speakers file.
- [ears.md][ears]: the capture and the speaker side-car.

[barge]: barge-in.md
[logs]: logs.md
[ears]: ears.md
[crapse]: https://doi.org/10.1038/nrn2457
[cricket02]: https://doi.org/10.1038/nature00919
[cricket06]: https://doi.org/10.1126/science.1120847
[ventura]: https://doi.org/10.1186/1471-2202-10-58
[whitford]: https://elifesciences.org/articles/28197
[ford01]: https://ajp.psychiatryonline.org/doi/10.1176/appi.ajp.158.12.2069
[ford14]: https://pmc.ncbi.nlm.nih.gov/articles/PMC4059422
