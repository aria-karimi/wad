"""
Write the prompt-to-prompt windows of a session for AudioInput.

For a session folder <recordingsDir>/<sessionId>/ this writes audio.txt next to audio.wav,
in the format AudioInput's "promtedTimes" mode reads: one window
LENGTH per line, in seconds. Prompts at 10.23, 18.47 and 27.33 s give
    10.230000     (window 0:     0 -> 10.23)
    8.240000      (window 1: 10.23 -> 18.47)
    8.860000      (window 2: 18.47 -> 27.33)
AudioInput turns the audio after the last prompt into one extra final window.

Only prompts at least minWindowSec (training/config.toml) after the previous boundary (or after 0)
become boundaries, so every window is at least that long. The prompts in between are not written,
but their answers still count for the window they fall in (see labels.py).

Run from the repo root:
    python -m training.make_prompt_times                       # every session in recordingsDir
    python -m training.make_prompt_times <sessionId>...        # only these
    python -m training.make_prompt_times --recordings D:/data --min-window 8
"""

import argparse
from pathlib import Path

from training.sessions import (MIN_WINDOW_SEC, RECORDINGS, SessionError, audioEndSec, findAudio,
                               isFinishedPrompted, promptAnswers, readSession, sessionFolders)


def promptTimes(folder: Path) -> list[float]:
    """The time (s) of every prompt that has at least one valid answer, sorted."""
    answers = promptAnswers(folder, audioEndSec(folder, readSession(folder)))
    return sorted(answers["promptSec"].unique().tolist())


def windowBoundaries(times: list[float], minWindowSec: float = MIN_WINDOW_SEC) -> list[float]:
    """Keep only prompts at least minWindowSec after the previous kept one (starting from 0)."""
    boundaries = []
    previous = 0.0
    for t in times:
        if t - previous >= minWindowSec:
            boundaries.append(t)
            previous = t
    return boundaries


def timesFile(folder: Path) -> Path:
    """The TXT AudioInput looks for: audio.wav -> audio.txt."""
    return findAudio(folder).with_suffix(".txt")


def writePromptTimes(folder: Path, minWindowSec: float = MIN_WINDOW_SEC) -> list[float]:
    """
    Write the TXT for one session.
    Returns the window boundaries as prompt times (s), so the label step uses the same windows.
    """
    boundaries = windowBoundaries(promptTimes(folder), minWindowSec)
    if not boundaries:
        raise SessionError("no valid prompts, so no windows")
    # length of each window = this boundary - the previous one (the first starts at 0)
    durations = [end - start for start, end in zip([0.0] + boundaries[:-1], boundaries)]
    timesFile(folder).write_text("".join(f"{d:.6f}\n" for d in durations))
    return boundaries


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sessionIds", nargs="*", help="sessions to process (default: all)")
    parser.add_argument("--recordings", type=Path, default=RECORDINGS, help="folder with the session folders")
    parser.add_argument("--min-window", type=float, default=MIN_WINDOW_SEC, help="shortest window in seconds")
    args = parser.parse_args()

    for folder in sessionFolders(args.recordings, args.sessionIds):
        try:
            if not isFinishedPrompted(readSession(folder)):
                print(f"{folder.name}: skipped (not a finished prompted session)")
                continue
            boundaries = writePromptTimes(folder, args.min_window)
            print(f"{folder.name}: {len(boundaries)} window lengths written to {timesFile(folder)}")
        except SessionError as error:
            print(f"{folder.name}: skipped ({error})")


if __name__ == "__main__":
    main()
