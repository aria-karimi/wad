"""
Choose the training data, train the model, and test it on a lecture it has never seen.

Run from the repo root:
    python -m training.run
"""

from pathlib import Path

import pandas as pd

from aggregation.try_aggregation import fakeLectureTable
from prediction.predictor import AttentionPredictor
from training.kmeans.train import trainModel

TRAINING_FOLDER = Path(__file__).parent                                 # wad/training
MODEL_PATH = TRAINING_FOLDER.parent / "prediction" / "model.joblib"     # where the pipeline loads it
TRAINING_DATA = TRAINING_FOLDER / "training_data"                       # real lectures' feature tables
TEST_DATA = TRAINING_FOLDER / "test_data"
RESULT_PATH = TRAINING_FOLDER / "test_predictions.csv"


def fakeTrainingTables(n: int) -> list[pd.DataFrame]:
    """Feature tables from the fake lecture producer."""
    return [fakeLectureTable() for _ in range(n)]


def realLectureTables(folder: Path) -> list[pd.DataFrame]:
    """Feature tables saved as CSV by make_training_data.py."""
    return [pd.read_csv(path) for path in sorted(folder.glob("*.csv"))]


if __name__ == "__main__":
    # ---- 1. train ----
    # trainingData = fakeTrainingTables(5)
    trainingData = realLectureTables(TRAINING_DATA)          # with real lectures
    trainModel(trainingData, MODEL_PATH)

    # ---- 2. test on a lecture the model has never seen ----
    testTable = fakeLectureTable()
     # testTable = realLectureTables(TEST_DATA)[0]              # with a real lecture

    predictor = AttentionPredictor()
    predictor.loadModel(MODEL_PATH)
    predictions = predictor.predict(testTable)

    # ---- 3. look at the result: features + predicted level, per window ----
    names = {0.0: "low", 0.5: "medium", 1.0: "high"}

    result = testTable.copy()
    result["attentionLevel"] = [p.attentionLevel for p in predictions]
    result["attention"] = [names.get(p.attentionLevel, "no data") for p in predictions]

    pd.set_option("display.max_columns", None)
    pd.set_option("display.width", 250)
    print(f"\n{len(result)} windows: {result['attention'].value_counts().to_dict()}\n")
    print(result.to_string(index=False))

    result.to_csv(RESULT_PATH, index=False)
    print(f"\nSaved {RESULT_PATH}")