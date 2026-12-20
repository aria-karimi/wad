"""
Random Forest trained on per-person normalized ratings, to compare with training/random_forest.

Same features, same model, same leave-one-lecture-out test as training/random_forest/train.py.
Only the labels differ: before choosing each window's label, every person's rating x becomes
    0.5 + (x - their average)
rounded to the nearest level (see normalizePerPerson in labels.py). So the model predicts
attention RELATIVE to each person's usual: 0.5 = usual, 0.75/1 = more, 0.25/0 = less.
training/random_forest_minmax uses the same code with min-max scaling.

The features come from the CSVs make_training_data already made, so Whisper is not run again.
The labels are recomputed from reports.csv, with the same windows (minWindowSec in training/config.toml
must be the one the CSVs were made with; this is checked).

Run from the repo root:
    python -m training.random_forest_normalized.train            # test + save
    python -m training.random_forest_normalized.train --use      # test + save + make it the demo model
"""

import argparse
import shutil
from pathlib import Path

import joblib
import pandas as pd

from training.labels import windowLabels
from training.make_prompt_times import promptTimes, windowBoundaries
from training.random_forest.train import (DEMO_MODEL_PATH, LEVELS, PER_MINUTE, leaveOneLectureOut, newModel,
                                          prepareFeatures, printSummary)
from training.sessions import MIN_WINDOW_SEC, OUTPUT_DIR, RECORDINGS

METHOD = "mean"
DESCRIPTION = "per-person normalized: 0.5 + (x - average), 0.5 = the person's usual attention"


def loadNormalizedData(dataFolder: Path, recordings: Path, minWindowSec: float, method: str) -> pd.DataFrame:
    """The feature CSVs, with their labels replaced by labels from per-person normalized ratings."""
    paths = sorted(dataFolder.glob("*.csv"))
    if not paths:
        raise SystemExit(f"No CSVs in {dataFolder}. Run: python -m training.make_training_data")
    tables = []
    for path in paths:
        features = pd.read_csv(path).drop(columns=["label", "labelSource"], errors="ignore")
        sessionFolder = recordings / path.stem
        boundaries = windowBoundaries(promptTimes(sessionFolder), minWindowSec)
        if len(features) not in (len(boundaries), len(boundaries) + 1):
            raise SystemExit(f"{path.name} has {len(features)} windows, but minWindowSec {minWindowSec} gives "
                             f"{len(boundaries) + 1}. Use the --min-window the CSVs were made with.")
        labels = windowLabels(sessionFolder, boundaries, normalize=method)
        tables.append(features.merge(labels, on="windowIndex", how="left"))
    table = pd.concat(tables, ignore_index=True).dropna(subset=["label"]).reset_index(drop=True)
    table["classNumber"] = (table["label"] * 4).round().astype(int)
    return table


def main(method: str = METHOD, description: str = DESCRIPTION, folder: Path = Path(__file__).parent):
    modelPath, evaluationPath = folder / "model.joblib", folder / "leave_one_out_predictions.csv"
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=OUTPUT_DIR, help="folder with the feature CSVs")
    parser.add_argument("--recordings", type=Path, default=RECORDINGS, help="folder with the session folders")
    parser.add_argument("--min-window", type=float, default=MIN_WINDOW_SEC, help="the one the CSVs were made with")
    parser.add_argument("--use", action="store_true", help="also make this the demo model (prediction/model.joblib)")
    args = parser.parse_args()

    table = loadNormalizedData(args.data, args.recordings, args.min_window, method)
    print(f"{len(table)} labeled windows from {table['lectureID'].nunique()} lectures ({description})")
    print("labels:", {LEVELS[k]: int(v) for k, v in table["classNumber"].value_counts().sort_index().items()}, "\n")

    features, featureColumns = prepareFeatures(table)
    results = leaveOneLectureOut(table, features)
    if len(results):
        printSummary(results)
        results.to_csv(evaluationPath, index=False)
        print(f"\nTest predictions per window saved to {evaluationPath}")

    model = newModel().fit(features, table["classNumber"])
    importance = pd.Series(model.feature_importances_, index=featureColumns).sort_values(ascending=False)
    print("\nMost useful features:", ", ".join(f"{name} {value:.2f}" for name, value in importance.head(6).items()))

    joblib.dump({
        "type": "random_forest",
        "labels": description,
        "model": model,
        "featureColumns": featureColumns,
        "perMinute": PER_MINUTE,
        "levels": LEVELS,
        "trainedOn": sorted(table["lectureID"].unique()),
    }, modelPath)
    print(f"\nSaved {modelPath}")
    if args.use:
        shutil.copyfile(modelPath, DEMO_MODEL_PATH)
        print(f"Copied to {DEMO_MODEL_PATH}: the demo now uses this model")


if __name__ == "__main__":
    main()