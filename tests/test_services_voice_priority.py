"""The voice jobs run with an app's priority, so a burst on the slow cores cannot starve them.

launchd caps a job with no ProcessType at the utility priority (20), every thread, and a
thread cannot ask its way past that cap: a Standard job whose thread asked for user-initiated
still ran at 20, an Interactive one at 37 (measured). That day a lid-open's
wake work filled the six slow cores while the four fast ones sat idle; the live recogniser
fell up to 51 s behind and the mouth's lines played with device gaps. So the keeper (its
captures and their recogniser are its children) and the mouth are Interactive, and nothing
else changes: the other jobs keep launchd's default.
"""
from pathlib import Path

from ears import services

REPO = Path(__file__).resolve().parents[1]


def test_the_keeper_and_the_mouth_are_interactive():
    assert services.VOICE_JOBS == ("keeper", "mouth")
    for job in services.VOICE_JOBS:
        assert services.spec(job)["ProcessType"] == "Interactive", job


def test_every_other_job_keeps_launchds_default():
    # every job install serves, so a new one is guarded the day it is added
    # (talk made Interactive failed nothing when this named four jobs)
    others = [j for j in services.jobs(services.ALL) if j not in services.VOICE_JOBS]
    assert {"stt", "speech", "mail", "speakers", "talk"} <= set(others)
    built = []
    for job in others:
        try:
            d = services.spec(job)
        except services.NoKeeper:   # a job whose files this host lacks writes no plist at all
            continue
        built.append(job)
        assert "ProcessType" not in d, job
    assert built, "no job built here: nothing was checked"


def test_the_keepers_hand_template_says_the_same():
    text = (REPO / "launchd/dev.sessionkit.voice.ears-keeper.plist.in").read_text()
    assert "<key>ProcessType</key><string>Interactive</string>" in text
