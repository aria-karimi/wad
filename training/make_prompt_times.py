"""
Write the prompt-to-prompt windows of a session for AudioInput.

For a session folder dataCollection/recordings/<sessionId>/ this writes audio.txt next to
audio.wav, in the format AudioInput's "promtedTimes" mode reads: one window LENGTH per line,
in seconds. Prompts at 10.23, 18.47 and 27.33 s give
    10.230000     (window 0:     0 -> 10.23)
    8.240000      (window 1: 10.23 -> 18.47)
    8.860000      (window 2: 18.47 -> 27.33)

Only prompts at least MIN_WINDOW_SEC after the previous boundary (or after 0) become boundaries,
so every window is at least that long. Prompts in between are not written; their answers
belong to the window they fall in.

Run from the repo root:
    python -m training.make_prompt_times                 # every finished prompted session
    python -m training.make_prompt_times <sessionId>...  # only these
"""

import argparse
import json
from pathlib import Path

import pandas as pd

RECORDINGS = Path("dataCollection/recordings")
MIN_WINDOW_SEC = 5.0        # shortest allowed window
TIMES_FILE = "audio.txt"    # named like the audio file, so audio.wav finds it


def promptTimes(sessionFolder: Path) -> list[float]:
    """The time (s) of every prompt that has at least one valid answer, sorted."""
    session = json.loads((sessionFolder / "session.json").read_text())
    reports = pd.read_csv(sessionFolder / "reports.csv")
    reports = reports.dropna(subset=["promptGroupId", "value", "audioRelativeMs"])

    seconds = reports["audioRelativeMs"] / 1000
    endSec = session["audioEndRelativeMs"] / 1000
    reports = reports[(seconds > 0) & (seconds < endSec)]     # answers outside the recording are ignored

    # Everyone in one prompt group got the same prompt: its time is its earliest appearance.
    return sorted((reports.groupby("promptGroupId")["audioRelativeMs"].min() / 1000).tolist())


def windowBoundaries(times: list[float]) -> list[float]:
    """Keep only prompts at least MIN_WINDOW_SEC after the previous kept one (starting from 0)."""
    boundaries = []
    previous = 0.0
    for t in times:
        if t - previous >= MIN_WINDOW_SEC:
            boundaries.append(t)
            previous = t
    return boundaries


def writePromptTimes(sessionFolder: Path) -> list[float]:
    """
    Write audio.txt for one session.
    Returns the window boundaries as prompt times (s), so the label step
    can assign answers to the same windows.
    """
    boundaries = windowBoundaries(promptTimes(sessionFolder))
    # length of each window = this boundary - the previous one (the first starts at 0)
    durations = [end - start for start, end in zip([0.0] + boundaries[:-1], boundaries)]
    (sessionFolder / TIMES_FILE).write_text("".join(f"{d:.6f}\n" for d in durations))
    return boundaries


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sessionIds", nargs="*", help="sessions to process (default: all)")
    args = parser.parse_args()

    folders = [RECORDINGS / s for s in args.sessionIds] or sorted(p.parent for p in RECORDINGS.glob("*/session.json"))
    for folder in folders:
        session = json.loads((folder / "session.json").read_text())
        if session.get("mode") != "prompted" or session.get("state") != "finished":
            print(f"Skipping {folder.name} (not a finished prompted session)")
            continue
        boundaries = writePromptTimes(folder)
        print(f"{folder.name}: {len(boundaries)} window lengths written to {folder / TIMES_FILE}")


if __name__ == "__main__":
    main()