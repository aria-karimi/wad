"""
Train the Random Forest attention model on the prompt-window training data.

    1. Load the feature CSVs that make_training_data made (one per lecture) and keep
       the windows that have a label.
    2. Prepare the features: leave out windowLength, and turn counts into per-minute rates
       (training windows are 5-89 s long, but the demo predicts 10 s windows).
    3. Leave-one-lecture-out test: train on all lectures but one, test on that one,
       once for every lecture. This shows how well it works on a lecture it has never seen.
       Two baselines to compare with:
         - most common: always guess the most common rating of the training lectures
         - time only:   the same Random Forest, but it only knows elapsedLectureTime
       If the model doesn't beat "time only", the other features add nothing beyond time.
    4. Train the final model on all lectures and save it to training/random_forest/model.joblib.
       With --use it is also copied to prediction/model.joblib, the model the demo uses.

The model predicts one of 5 levels: 0, 0.25, 0.5, 0.75 or 1.

Run from the repo root:
    python -m training.random_forest.train            # test + save, the demo model stays as it is
    python -m training.random_forest.train --use      # test + save + make it the demo model
    python -m training.random_forest.train --data training/training_data/prompted
    python -m training.random_forest.train --hold-out <sessionId> --use
        # train without that lecture, so it can be tried in the GUI as an unseen lecture
"""

import argparse
import shutil
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, confusion_matrix, f1_score

from prediction.predictor import perMinuteRates
from training.sessions import OUTPUT_DIR, REPO_ROOT

MODEL_PATH = Path(__file__).with_name("model.joblib")
EVALUATION_PATH = Path(__file__).with_name("leave_one_out_predictions.csv")
DEMO_MODEL_PATH = REPO_ROOT / "prediction" / "model.joblib"

LEVELS = [0.0, 0.25, 0.5, 0.75, 1.0]        # class number 0..4 -> attention level
NOT_FEATURES = ["lectureID", "windowIndex", "label", "labelSource",
                "windowLength"]             # windowLength is always 10 s in the demo, so it can't help
PER_MINUTE = ["pauseCount", "questionCount", "fillerTokenCount"]   # counts grow with window length
TIME_ONLY = ["elapsedLectureTime"]          # the features of the "time only" baseline


def newModel() -> RandomForestClassifier:
    return RandomForestClassifier(
        n_estimators=1000,
        min_samples_leaf=3,          # no rules built on 1-2 windows: less overfitting on small data
        class_weight="balanced",     # rare levels (0, 1) count as much as common ones (0.5, 0.75)
        random_state=0,              # same result every run
        n_jobs=-1,
    )


def loadTrainingData(folder: Path) -> pd.DataFrame:
    """All lectures in one table, only the windows that have a label."""
    paths = sorted(folder.glob("*.csv"))
    if not paths:
        raise SystemExit(f"No CSVs in {folder}. Run: python -m training.make_training_data")
    table = pd.concat([pd.read_csv(path) for path in paths], ignore_index=True)
    if "label" not in table.columns:
        raise SystemExit(f"The CSVs in {folder} have no label column (made before labels.py existed?). "
                         "Make them again with --overwrite.")
    table = table.dropna(subset=["label"]).reset_index(drop=True)
    table["classNumber"] = (table["label"] * 4).round().astype(int)    # 0.25 -> 1, 0.75 -> 3 ...
    return table


def prepareFeatures(table: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """The model's input: per-minute counts, without the columns that aren't features."""
    featureColumns = [c for c in table.columns if c not in NOT_FEATURES + ["classNumber"]]
    return perMinuteRates(table, PER_MINUTE)[featureColumns], featureColumns


def scores(true, predicted) -> tuple[float, float, float]:
    """accuracy, macro F1, and how often the guess is at most one level off (all on class numbers 0..4)."""
    true, predicted = np.asarray(true), np.asarray(predicted)
    return (accuracy_score(true, predicted),
            f1_score(true, predicted, average="macro", labels=range(5), zero_division=0),
            np.mean(np.abs(true - predicted) <= 1))


def leaveOneLectureOut(table: pd.DataFrame, features: pd.DataFrame) -> pd.DataFrame:
    """Every lecture is the test lecture once. Returns the test predictions of all windows."""
    lectures = sorted(table["lectureID"].unique())
    if len(lectures) < 2:
        print("Only one lecture: the leave-one-lecture-out test needs at least 2, skipped.\n")
        return pd.DataFrame()

    print("accuracy / macro F1 per test lecture   (model | most common | time only)")
    allResults = []
    for lecture in lectures:
        isTest = table["lectureID"] == lecture
        train, test = table[~isTest], table[isTest]

        model = newModel().fit(features[~isTest], train["classNumber"])
        predicted = model.predict(features[isTest])
        mostCommon = np.full(len(test), train["classNumber"].mode()[0])
        timeModel = newModel().fit(features.loc[~isTest, TIME_ONLY], train["classNumber"])
        timeOnly = timeModel.predict(features.loc[isTest, TIME_ONLY])

        result = test[["lectureID", "windowIndex", "label"]].copy()
        result["predicted"] = [LEVELS[c] for c in predicted]
        result["mostCommon"] = [LEVELS[c] for c in mostCommon]
        result["timeOnly"] = [LEVELS[c] for c in timeOnly]
        allResults.append(result)
        parts = [scores(test["classNumber"], p)[:2] for p in (predicted, mostCommon, timeOnly)]
        print(f"  {lecture:30} ({len(train)} train / {len(test)} test)   "
              + " | ".join(f"{a:.2f} / {f:.2f}" for a, f in parts))
    return pd.concat(allResults, ignore_index=True)


def printSummary(results: pd.DataFrame) -> None:
    classOf = lambda column: (results[column] * 4).round().astype(int)
    true, predicted = classOf("label"), classOf("predicted")
    print(f"\nAll test windows together ({len(results)}):")
    print(f"  {'':14} {'accuracy':>9} {'macro F1':>9} {'within 1':>9} {'mean error':>11}")
    for name, column in [("model", "predicted"), ("most common", "mostCommon"), ("time only", "timeOnly")]:
        accuracy, macroF1, within = scores(true, classOf(column))
        error = np.mean(np.abs(results["label"] - results[column]))
        print(f"  {name:14} {accuracy:9.2f} {macroF1:9.2f} {within:9.2f} {error:11.3f}")
    print("\nConfusion matrix (rows = real rating, columns = predicted):")
    matrix = confusion_matrix(true, predicted, labels=range(5))
    print(pd.DataFrame(matrix, index=[f"real {l}" for l in LEVELS], columns=[f"pred {l}" for l in LEVELS]).to_string())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=OUTPUT_DIR, help="folder with the feature CSVs")
    parser.add_argument("--use", action="store_true", help="also make this the demo model (prediction/model.joblib)")
    parser.add_argument("--hold-out", nargs="+", default=[], metavar="SESSION_ID",
                        help="lectures to leave out completely (not trained on, not tested on)")
    args = parser.parse_args()

    # 1. data
    table = loadTrainingData(args.data)
    if args.hold_out:
        unknown = set(args.hold_out) - set(table["lectureID"])
        if unknown:
            raise SystemExit(f"Unknown lecture(s) for --hold-out: {', '.join(sorted(unknown))}")
        table = table[~table["lectureID"].isin(args.hold_out)].reset_index(drop=True)
        print(f"Held out (not used at all): {', '.join(args.hold_out)}")
    print(f"{len(table)} labeled windows from {table['lectureID'].nunique()} lectures")
    print("labels:", {LEVELS[k]: int(v) for k, v in table["classNumber"].value_counts().sort_index().items()}, "\n")

    # 2. features
    features, featureColumns = prepareFeatures(table)

    # 3. test on unseen lectures
    results = leaveOneLectureOut(table, features)
    if len(results):
        printSummary(results)
        results.to_csv(EVALUATION_PATH, index=False)
        print(f"\nTest predictions per window saved to {EVALUATION_PATH}")

    # 4. final model on all lectures
    model = newModel().fit(features, table["classNumber"])
    importance = pd.Series(model.feature_importances_, index=featureColumns).sort_values(ascending=False)
    print("\nMost useful features:", ", ".join(f"{name} {value:.2f}" for name, value in importance.head(6).items()))

    joblib.dump({
        "type": "random_forest",
        "model": model,
        "featureColumns": featureColumns,
        "perMinute": PER_MINUTE,
        "levels": LEVELS,
        "trainedOn": sorted(table["lectureID"].unique()),
    }, MODEL_PATH)
    print(f"\nSaved {MODEL_PATH}")
    if args.use:
        shutil.copyfile(MODEL_PATH, DEMO_MODEL_PATH)
        print(f"Copied to {DEMO_MODEL_PATH}: the demo now uses the Random Forest")


if __name__ == "__main__":
    main()
