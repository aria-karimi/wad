"""
Give each prompt window one attention label from reports.csv.

The windows are the ones make_prompt_times writes: window i ends at boundary i, and the
audio after the last boundary is AudioInput's extra final window (index len(boundaries)).

Which window an answer belongs to:
  - Every answer of a prompt uses the prompt's time (the earliest moment anyone saw it),
    so all answers of one prompt land in the same window.
  - A prompt rates the time before it, so a prompt exactly on a boundary belongs to the
    window that ends there.
  - Prompts that were too close (< minWindowSec) to become boundaries still count:
    their answers go to the window they fall in.
  - The extra final window only gets a label if prompts fall inside it; otherwise its label
    stays empty and training leaves it out, like every other unlabeled window.

Optional per-person normalization (normalize="mean" or "minmax"):
  Some people always rate high, others low, some use the whole scale, others only a small
  part of it. Each person's rating x is rescaled with their own numbers in the session,
  then cut to 0-1 and rounded to the nearest level. 0.5 then means "this person's usual
  attention", higher means more than usual.
    "mean":    0.5 + (x - average)
               average 0.4: 0.75 -> 0.85 -> 0.75
    "minmax":  0.5 + (x - average) / (max - min)
               min 0.25, max 0.75, average 0.6: 0.25 -> -0.2 -> 0, 0.6 -> 0.5, 0.75 -> 0.8 -> 0.75
               People who always gave the same rating (max = min) are left out.

Rule for each window:
  1. Majority: the most common answer, if at least 2 people gave it and no other
     answer is equally common.
  2. Otherwise Ece's / Aria's answers (the session's observerIds): if all their answers
     in the window are the same value, use it (also when only one of them answered).
  3. Otherwise (they disagree, or neither answered) the window gets no label.

Run from the repo root (prints the label counts, no Whisper needed):
    python -m training.labels [sessionId...] [--recordings PATH] [--min-window SEC]
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from training.sessions import (MIN_WINDOW_SEC, RECORDINGS, SessionError, audioEndSec, isFinishedPrompted,
                               promptAnswers, readSession, sessionFolders)


def normalizePerPerson(answers: pd.DataFrame, method: str) -> pd.Series:
    """
    Each rating rescaled with the person's own average ("mean"), or average, min and max ("minmax"),
    cut to 0-1 and rounded to the nearest level. With "minmax", people who always gave the same
    rating get NaN (they are left out).
    """
    byPerson = answers.groupby("participantId")["value"]
    difference = answers["value"] - byPerson.transform("mean")
    if method == "mean":
        scaled = 0.5 + difference
    elif method == "minmax":
        spread = (byPerson.transform("max") - byPerson.transform("min")).replace(0, np.nan)
        scaled = 0.5 + difference / spread
    else:
        raise ValueError(f"normalize must be None, 'mean' or 'minmax', not {method!r}")
    return np.floor(scaled.clip(0, 1) * 4 + 0.5) / 4     # nearest of 0, 0.25, 0.5, 0.75, 1 (halves round up)


def chooseLabel(values: list, observerValues: list):
    """Returns (label, how); how is 'majority', 'observer' or 'none'."""
    counts = pd.Series(values, dtype=float).value_counts()
    if len(counts) > 0 and counts.iloc[0] >= 2 and (len(counts) == 1 or counts.iloc[1] < counts.iloc[0]):
        return float(counts.index[0]), "majority"
    if len(set(observerValues)) == 1:
        return float(observerValues[0]), "observer"
    return np.nan, "none"


def windowLabels(folder: Path, boundaries: list[float], normalize: str | None = None) -> pd.DataFrame:
    """One row per window, including the extra final one: windowIndex, label, labelSource."""
    session = readSession(folder)
    observers = set(session.get("observerIds") or [])
    answers = promptAnswers(folder, audioEndSec(folder, session))
    if normalize:
        answers["value"] = normalizePerPerson(answers, normalize)
        answers = answers.dropna(subset=["value"])     # "minmax": people who always gave the same rating

    # window of each answer: the first boundary at or after its prompt
    answers["windowIndex"] = np.searchsorted(boundaries, answers["promptSec"].values, side="left")

    rows = []
    for index in range(len(boundaries) + 1):
        inWindow = answers[answers["windowIndex"] == index]
        fromObservers = inWindow[inWindow["participantId"].isin(observers)]
        label, how = chooseLabel(list(inWindow["value"]), list(fromObservers["value"]))
        rows.append({"windowIndex": index, "label": label, "labelSource": how})
    return pd.DataFrame(rows)


def main():
    from training.make_prompt_times import promptTimes, windowBoundaries

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sessionIds", nargs="*")
    parser.add_argument("--recordings", type=Path, default=RECORDINGS)
    parser.add_argument("--min-window", type=float, default=MIN_WINDOW_SEC)
    args = parser.parse_args()

    for folder in sessionFolders(args.recordings, args.sessionIds):
        try:
            if not isFinishedPrompted(readSession(folder)):
                continue
            boundaries = windowBoundaries(promptTimes(folder), args.min_window)
            labels = windowLabels(folder, boundaries)
        except SessionError as error:
            print(f"{folder.name}: skipped ({error})")
            continue
        print(f"{folder.name}: {len(labels)} windows | {labels['labelSource'].value_counts().to_dict()}")
        print("  labels:", labels["label"].value_counts().sort_index().to_dict())


if __name__ == "__main__":
    main()