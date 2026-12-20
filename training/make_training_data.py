"""
Turn the recorded sessions into feature tables for training.

For every finished prompted session in dataCollection/recordings/<sessionId>/:
    1. make_prompt_times writes audio.txt (the prompt-to-prompt window lengths)
    2. LectureAnalyzer cuts audio.wav at those windows and computes their features
    3. the features are saved to training/training_data/<sessionId>.csv

Feature extraction runs Whisper, so it is slow. Sessions that already have a CSV are skipped.

Run from the repo root:
    python -m training.make_training_data
"""

import json
from pathlib import Path

from lectureAnalyzer import LectureAnalyzer
from training.make_prompt_times import RECORDINGS, writePromptTimes

OUTPUT_FOLDER = Path(__file__).parent / "training_data"


def main():
    OUTPUT_FOLDER.mkdir(exist_ok=True)
    for sessionFile in sorted(RECORDINGS.glob("*/session.json")):
        folder = sessionFile.parent
        sessionId = folder.name
        session = json.loads(sessionFile.read_text())
        if session.get("mode") != "prompted" or session.get("state") != "finished":
            print(f"Skipping {sessionId} (not a finished prompted session)")
            continue

        if not (folder / "audio.wav").exists():
            print(f"Skipping {sessionId}, no audio.wav")
            continue

        outputPath = OUTPUT_FOLDER / f"{sessionId}.csv"
        if outputPath.exists():
            print(f"Skipping {sessionId}, already done")
            continue

        # 1. prompt windows -> audio.txt next to audio.wav
        boundaries = writePromptTimes(folder)
        print(f"{sessionId}: {len(boundaries)} prompt windows written to audio.txt")

        # 2. features of each prompt window
        analyzer = LectureAnalyzer(folder / "audio.wav", sessionId, "promtedTimes")
        features = analyzer.extractFeatures()

        # 3. save
        features.to_csv(outputPath, index=False)
        print(f"Saved {outputPath} ({len(features)} windows)")


if __name__ == "__main__":
    main()