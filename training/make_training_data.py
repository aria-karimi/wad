"""
Run real lecture recordings through the pipeline and save their feature tables.

Run from the repo root:
    python -m prediction.make_training_data
"""

from pathlib import Path

#from lecture_analyzer import LectureAnalyzer   # CORRECT WHEN ADDED

TRAINING_FOLDER = Path(__file__).parent
AUDIO_FOLDER = TRAINING_FOLDER / "training_lecture_audios"
OUTPUT_FOLDER = TRAINING_FOLDER / "training_data"


def main():
    OUTPUT_FOLDER.mkdir(exist_ok=True)
    for audioPath in sorted(AUDIO_FOLDER.glob("*.wav")):
        lectureID = audioPath.stem                       # file name without .wav
        outputPath = OUTPUT_FOLDER / f"{lectureID}.csv"
        if outputPath.exists():                          # transcription is slow: don't redo finished lectures
            print(f"Skipping {lectureID}, already done")
            continue

        analyzer = LectureAnalyzer(audioPath, lectureID)
        features = analyzer.extractFeatures()           # no model needed
        features.to_csv(outputPath, index=False)
        print(f"Saved {outputPath} ({len(features)} windows)")


if __name__ == "__main__":
    main()