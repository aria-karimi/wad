"""
A fake 10-minute lecture fed into FeatureAggregator, the way the real
pipeline would do it: feature windows arrive one by one, some late,
some updated later, and topic boundary lists arrive more than once.

Also provides fakeLectureTable(), a fake data producer for training.

Run from the repo root:
    python -m aggregation.try_aggregation
"""

import random

import numpy as np
import pandas as pd

from aggregation.aggregation import FeatureAggregator
from shared.contracts import FeatureWindow, TopicBoundary

LECTURE_ID = "fake_lecture"
DURATION_SEC = 600      # 10 minutes
WINDOW_SEC = 10.0
N_WINDOWS = int(DURATION_SEC / WINDOW_SEC)   # 60 windows: 0..59

rng = np.random.default_rng(seed=42)   # same fake data every run
random.seed(42)

# A "boring" stretch: windows 28-37 (280-380 s) are monotone and dense
BORING_WINDOWS = range(28, 38)

# Windows 15 and 16: the lecturer writes on the board, nothing is said
SILENT_WINDOWS = (15, 16)


# ---------- fake features ----------

def acousticFeatures(windowIndex):
    """Like Oğuz's AcousticAnalyzer, with his real feature names."""
    boring = windowIndex in BORING_WINDOWS
    return FeatureWindow(LECTURE_ID, windowIndex, {
        "pauseCount": float(rng.poisson(1 if boring else 3)),                         # pauses in the window
        "pitchVariation": round(float(rng.normal(12 if boring else 35, 3)), 2),       # Hz
        "loudnessVariation": round(float(rng.normal(2 if boring else 5, 0.5)), 2),    # dB
    })


def linguisticFeatures(windowIndex, transcriptReady):
    """
    Like Aria's LinguisticAnalyzer, with his real feature names.
    If the transcript isn't ready yet, the first answer has wrong zeros;
    Aria asks again later and the correct values replace them.
    """
    silent = windowIndex in SILENT_WINDOWS
    if silent or not transcriptReady:
        return FeatureWindow(LECTURE_ID, windowIndex, {
            "speakingPace": 0.0,
            "averageSentenceLength": None,
            "questionCount": 0,
            "lexicalNovelty": None,
            "lexicalDensity": None,
            "fillerTokenCount": 0,
            "nonSpeechFraction": round(float(rng.uniform(0.8, 1.0)), 3) if silent else None,
        })
    boring = windowIndex in BORING_WINDOWS
    return FeatureWindow(LECTURE_ID, windowIndex, {
        "speakingPace": round(float(rng.normal(150, 15)), 1),                         # words per minute
        "averageSentenceLength": round(float(rng.normal(24 if boring else 14, 2)), 1),
        "questionCount": int(rng.poisson(0.1 if boring else 0.5)),
        "lexicalNovelty": None if windowIndex == 0 else round(float(rng.uniform(0.2, 0.6)), 3),
        "lexicalDensity": round(float(rng.normal(0.65 if boring else 0.5, 0.04)), 3),
        "fillerTokenCount": int(rng.poisson(1)),
        "nonSpeechFraction": round(float(rng.uniform(0.05, 0.15 if boring else 0.3)), 3),
    })


def semanticFeatures(windowIndex):
    """Like Aria's SemanticAnalyzer. Window 0 and silent windows have nothing to compare."""
    if windowIndex == 0 or windowIndex in SILENT_WINDOWS:
        return FeatureWindow(LECTURE_ID, windowIndex, {"semanticShift": None})
    return FeatureWindow(LECTURE_ID, windowIndex, {
        "semanticShift": round(float(rng.uniform(0.1, 0.5)), 3),
    })


def topicBoundaries(foundSoFar):
    """Like Aria's TopicSegmenter: always sends the full list found so far."""
    allBoundaries = [
        TopicBoundary(windowIndex=20, lectureID=LECTURE_ID, timeSec=200.0),
        TopicBoundary(windowIndex=42, lectureID=LECTURE_ID, timeSec=425.0),
    ]
    return allBoundaries[:foundSoFar]


# ---------- fake data producer for training ----------

def fakeLectureTable() -> pd.DataFrame:
    """Run one fake lecture through the aggregator and return its feature table (no printing)."""
    aggregator = FeatureAggregator(LECTURE_ID)
    for windowIndex in range(N_WINDOWS):
        aggregator.addFeatures(acousticFeatures(windowIndex))
        aggregator.addFeatures(linguisticFeatures(windowIndex, transcriptReady=True))
        aggregator.addFeatures(semanticFeatures(windowIndex))
    return aggregator.getFeatures()


# ---------- run it like LectureAnalyzer would ----------

def main():
    pd.set_option("display.max_columns", None)
    pd.set_option("display.width", 250)

    aggregator = FeatureAggregator(LECTURE_ID)
    waitingForTranscript = []   # windows whose linguistic features must be requested again

    for windowIndex in range(N_WINDOWS):
        # Oğuz: acoustic features right away
        aggregator.addFeatures(acousticFeatures(windowIndex))

        # Aria: the transcript lags behind, so the first answer is often too early
        ready = random.random() < 0.5
        aggregator.addFeatures(linguisticFeatures(windowIndex, transcriptReady=ready))
        if not ready and windowIndex not in SILENT_WINDOWS:
            waitingForTranscript.append(windowIndex)

        # Aria re-requests older windows once their transcript has caught up
        if len(waitingForTranscript) > 3:
            aggregator.addFeatures(linguisticFeatures(waitingForTranscript.pop(0), transcriptReady=True))

        # Aria: semantic features
        aggregator.addFeatures(semanticFeatures(windowIndex))

        # Aria's topic segmenter sends its updated list now and then
        if windowIndex == 30:
            aggregator.addBoundaries(topicBoundaries(foundSoFar=1))

    # ---- halfway look: some windows still have the early, wrong values ----
    partial = aggregator.getFeatures()
    stillWaiting = partial["speakingPace"].eq(0).sum() - len(SILENT_WINDOWS)
    print(f"Before the final re-requests: {stillWaiting} talking windows still have speakingPace = 0")
    print(f"Topic boundaries so far: {[b.timeSec for b in aggregator.topicBoundaries]}")

    # ---- end of lecture: Aria finishes everything ----
    for windowIndex in waitingForTranscript:
        aggregator.addFeatures(linguisticFeatures(windowIndex, transcriptReady=True))
    aggregator.addBoundaries(topicBoundaries(foundSoFar=2))   # full list replaces the old one

    # ---- None must not overwrite an existing value ----
    before = aggregator.getFeatures().loc[3, "lexicalDensity"]
    aggregator.addFeatures(FeatureWindow(LECTURE_ID, 3, {"lexicalDensity": None}))
    after = aggregator.getFeatures().loc[3, "lexicalDensity"]
    print(f"Window 3 lexicalDensity before/after sending None: {before} / {after}")


    df = aggregator.getFeatures()
    print(f"Final topic boundaries: {[b.timeSec for b in aggregator.topicBoundaries]}")
    print(f"\n{len(df)} windows, {len(df.columns)} columns: {list(df.columns)}\n")
    print(df.head(6).to_string(index=False))
    print("...")
    print(df.iloc[13:19].to_string(index=False))   # around the silent windows (15, 16)
    print("...")
    print(df.iloc[26:40].to_string(index=False))   # the boring stretch (28-37)

    df.to_csv("fake_lecture_features.csv", index=False)
    print("\nSaved fake_lecture_features.csv")


# ---------- the update scenarios, one step at a time ----------

def show(title, aggregator):
    """Print what is stored and the resulting table."""
    print(f"\n--- {title} ---")
    print("stored:", aggregator.merged)
    print(aggregator.getFeatures().to_string(index=False))


def showScenarios():
    aggregator = FeatureAggregator("L1")

    aggregator.addFeatures(FeatureWindow("L1", 0, {"speakingPace": 120.0, "lexicalDensity": 0.5}))
    show("Scenario 1: new window 0", aggregator)

    aggregator.addFeatures(FeatureWindow("L1", 0, {"speakingPace": 135.0}))
    show("Scenario 2: speakingPace updated 120 -> 135", aggregator)

    aggregator.addFeatures(FeatureWindow("L1", 0, {"pauseCount": 2.0}))
    show("Scenario 3: new feature pauseCount added", aggregator)

    aggregator.addFeatures(FeatureWindow("L1", 0, {"lexicalDensity": None}))
    show("None: lexicalDensity stays 0.5", aggregator)


if __name__ == "__main__":
    main()
    #showScenarios()     # use this instead of main() to see the update scenarios