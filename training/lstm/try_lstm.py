"""
Focused tests for the LSTM model, on small made-up data (no prepared dataset needed, a few seconds).

Run from the repo root:
    python -m training.lstm.try_lstm
"""

import math
import tempfile
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from training.lstm.model import (Preprocessor, attentionStd, crossEntropy, expectedAttention, loadCheckpoint,
                                 loadConfig, meanAbsoluteError, newModel, predictLecture, predictProbabilities,
                                 rankedProbabilityScore, saveCheckpoint, weightedCrossEntropySum)
from training.lstm.train import checkWindows, constantDistribution, loadDataset, ratingCounts, trainModel

LEVELS = [0.0, 0.25, 0.5, 0.75, 1.0]
CONFIG = loadConfig()
results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(bool(ok))
    print(f"  {'OK   ' if ok else 'WRONG'} {name}" + (f"  ({detail})" if detail else ""))


def fakeWindows(lectureID: str, count: int, duration: float = 20.0, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    starts = np.arange(count) * duration
    table = pd.DataFrame({"lectureID": lectureID, "windowIndex": range(count),
                          "startSec": starts, "endSec": starts + duration, "windowLength": duration})
    for column in CONFIG["data"]["featureColumns"]:
        if column != "elapsedLectureTime":
            table[column] = rng.normal(size=count)
    return table


def fakeReports(rows: list) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["lectureID", "windowIndex", "value", "eligible"])


def targets() -> None:
    print("=== targets ===")
    windows = pd.concat([fakeWindows("A", 3), fakeWindows("B", 2)], ignore_index=True)
    reports = fakeReports([
        ("A", 1, 0.25, True), ("A", 1, 0.5, True), ("A", 1, 0.5, True), ("A", 1, 0.75, True), ("A", 1, 1.0, True),
        ("A", 1, 0.0, False),       # not eligible -> ignored
        ("A", None, 0.0, True),     # no window -> ignored
        ("B", 1, 0.0, True),        # same windowIndex, other lecture -> stays in lecture B
    ])
    counts = ratingCounts(windows, reports, LEVELS)
    check("rating counts of window A1 = [0, 1, 2, 1, 1]", counts[1].tolist() == [0, 1, 2, 1, 1], str(counts[1]))
    check("its distribution = [0, 0.2, 0.4, 0.2, 0.2] and ratingCount 5",
          np.allclose(counts[1] / counts[1].sum(), [0, 0.2, 0.4, 0.2, 0.2]) and counts[1].sum() == 5)
    check("unlabeled windows have ratingCount 0", counts[[0, 2, 3]].sum() == 0)
    check("lectures are not mixed (B1 has only its own rating)", counts[4].tolist() == [1, 0, 0, 0, 0])


def masking() -> None:
    print("\n=== loss: masking and weighting ===")
    logits = torch.tensor([[0.0, 0, 0, 0, 0], [-math.inf, 0, 0, 0, 0]], requires_grad=True)
    counts = torch.tensor([[0.0, 0, 1, 0, 0], [0, 0, 0, 0, 0]])     # second window unlabeled
    loss = weightedCrossEntropySum(logits, counts)
    loss.backward()
    check("unlabeled window adds nothing, even with -inf logits", math.isclose(loss.item(), math.log(5), rel_tol=1e-6),
          f"{loss.item():.4f}")
    check("no NaN gradients, zero gradient for the unlabeled window",
          not torch.isnan(logits.grad).any() and logits.grad[1].abs().sum() == 0)

    logits = torch.randn(2, 5)
    one = weightedCrossEntropySum(logits[:1], torch.tensor([[0.0, 0, 1, 0, 0]]))
    five = weightedCrossEntropySum(logits[:1], torch.tensor([[0.0, 0, 5, 0, 0]]))
    check("5 ratings weigh 5x as much as 1 rating", math.isclose(five.item(), 5 * one.item(), rel_tol=1e-6))
    mixed = weightedCrossEntropySum(logits, torch.tensor([[0.0, 0, 5, 0, 0], [0, 1, 0, 0, 0]]))
    expected = -(5 * torch.log_softmax(logits[0], -1)[2] + torch.log_softmax(logits[1], -1)[1])
    check("loss = -sum_t n[t] * sum_c q[t,c] log p[t,c]", math.isclose(mixed.item(), expected.item(), rel_tol=1e-6))


def preprocessing() -> None:
    print("\n=== missing-feature preprocessing ===")
    columns = CONFIG["data"]["featureColumns"]
    train = fakeWindows("A", 6)
    train.loc[0, "averagePauseDuration"] = None
    train.loc[1, "averagePauseDuration"] = np.inf
    train.loc[2, "pauseCount"] = 0.0                       # a valid zero
    train["semanticShift"] = np.nan                        # missing everywhere
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        preprocessor = Preprocessor(columns, CONFIG["data"]["perMinuteColumns"]).fit(train)
    inputs = preprocessor.transform(train)
    n = len(columns)
    check(f"{n} features -> {2 * n} inputs per window", inputs.shape == (6, 2 * n) and preprocessor.inputSize == 2 * n)
    pause = columns.index("averagePauseDuration")
    check("None and inf become missing (indicator 1)", inputs[0, n + pause] == 1 and inputs[1, n + pause] == 1)
    check("missing values are filled with the training median",
          math.isclose(inputs[0, pause], (preprocessor.medians["averagePauseDuration"]
                                          - preprocessor.means["averagePauseDuration"])
                       / preprocessor.stds["averagePauseDuration"], rel_tol=1e-5))
    count = columns.index("pauseCount")
    check("a valid zero is not missing", inputs[2, n + count] == 0)
    check("standardized features have training mean 0", np.allclose(inputs[:, :n].mean(axis=0), 0, atol=1e-5))
    check("all-missing feature: warning, deterministic fallback, row kept",
          any("semanticShift" in str(w.message) for w in caught)
          and np.isfinite(inputs).all() and inputs[:, n + columns.index("semanticShift")].sum() == 6)
    check("elapsedLectureTime comes from startSec",
          math.isclose(preprocessor.means["elapsedLectureTime"], train["startSec"].mean(), rel_tol=1e-6))
    timeOnly = Preprocessor(["elapsedLectureTime"], [], missingIndicators=False).fit(train)
    check("time-only input: 1 standardized value, no indicator", timeOnly.transform(train).shape == (6, 1))


def stateAndProbabilities() -> None:
    print("\n=== hidden state, causality and probabilities ===")
    torch.manual_seed(0)
    model = newModel(4, CONFIG["model"]).eval()
    a, b = torch.randn(1, 7, 4), torch.randn(1, 5, 4)
    with torch.no_grad():
        alone, _ = model(b)
        _, stateAfterA = model(a)
        carried, _ = model(b, stateAfterA)
        againAlone, _ = model(b)
    check("every lecture starts from a zero state (same output after another lecture)", torch.allclose(alone, againAlone))
    check("(and carrying a state over would change it)", not torch.allclose(alone, carried))

    longer = torch.cat([b, torch.randn(1, 3, 4)], dim=1)
    with torch.no_grad():
        prefix, _ = model(longer)
    check("causal: later windows don't change earlier predictions", torch.allclose(prefix[:, :5], alone, atol=1e-6))

    probabilities = predictProbabilities(model, b[0].numpy())
    check("probabilities are >= 0 and sum to 1", (probabilities >= 0).all() and np.allclose(probabilities.sum(1), 1))
    p = np.array([[0.1, 0.2, 0.4, 0.2, 0.1]])
    check("expected attention 0.5, std sqrt(0.075)",
          np.isclose(expectedAttention(p, LEVELS), 0.5).all() and np.isclose(attentionStd(p, LEVELS), math.sqrt(0.075)).all())


def evaluationMetrics() -> None:
    print("\n=== evaluation metrics ===")
    uniform = np.full((2, 5), 0.2)
    counts = np.array([[1, 0, 0, 0, 0], [0, 0, 0, 0, 0]], dtype=float)
    check("cross-entropy of a uniform prediction = log 5", math.isclose(crossEntropy(uniform, counts), math.log(5)))
    check("RPS: uniform prediction, rating 0 -> 0.3", math.isclose(rankedProbabilityScore(uniform, counts), 0.3))
    sure = np.array([[0, 0, 1.0, 0, 0]])
    check("RPS: certain and right -> 0", math.isclose(rankedProbabilityScore(sure, np.array([[0, 0, 3.0, 0, 0]])), 0, abs_tol=1e-12))
    check("RPS: certain 0.5, rating 1 -> 0.5",
          math.isclose(rankedProbabilityScore(sure, np.array([[0, 0, 0, 0, 1.0]])), 0.5))
    counts = np.array([[0, 1, 2, 1, 1], [0, 0, 0, 0, 0], [2, 0, 0, 0, 0]], dtype=float)
    probabilities = np.full((3, 5), 0.2)                      # predicted mean 0.5 everywhere
    check("MAE over labeled windows only, each window once: (|0.6 - 0.5| + |0 - 0.5|) / 2",
          math.isclose(meanAbsoluteError(probabilities, counts, LEVELS), (0.1 + 0.5) / 2))
    train = {"A": (None, np.array([[0, 2, 2, 0, 0]], dtype=float))}
    constant = constantDistribution(train, LEVELS, 1e-6)
    check("constant baseline: floor for unseen levels, sums to 1",
          np.isclose(constant.sum(), 1) and constant[0] > 0 and np.isclose(constant[1], 0.5, atol=1e-5))


def validation() -> None:
    print("\n=== dataset checks ===")
    data = CONFIG["data"]
    good = fakeWindows("A", 4)
    good.loc[3, "endSec"] = good.loc[3, "startSec"] + 7      # shorter final window is fine
    for name, change, message in [
        ("shorter final window is accepted", lambda w: w, None),
        ("a gap between windows is caught", lambda w: w.assign(startSec=w.startSec + [0, 0, 1, 0]), "back to back"),
        ("10 s windows in a 20 s run are caught", lambda w: fakeWindows("A", 4, duration=10), "windowDurationSec"),
        ("missing window index is caught", lambda w: w.drop(index=1), "window indices"),
    ]:
        try:
            checkWindows(change(good.copy()), data)
            check(name, message is None)
        except SystemExit as error:
            check(name, message is not None and message in str(error), str(error)[:60])

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        windows = good.assign(ratingCount=[0, 2, 0, 0])
        windows.to_csv(folder / "windows.csv", index=False)
        fakeReports([("A", 1, 0.5, True), ("A", 1, 0.75, True)]).to_csv(folder / "reports.csv", index=False)
        check("counts that match ratingCount load fine", loadDataset(folder, data)["A"][1].sum() == 2)
        windows.assign(ratingCount=[0, 3, 0, 0]).to_csv(folder / "windows.csv", index=False)
        try:
            loadDataset(folder, data)
            check("counts that don't match ratingCount are caught", False)
        except SystemExit as error:
            check("counts that don't match ratingCount are caught", "don't match" in str(error))


def trainingAndSaving() -> None:
    print("\n=== training and saving ===")
    config = {**CONFIG, "training": {**CONFIG["training"], "epochs": 30}}
    lectures = {}
    for index, lecture in enumerate(["A", "B"]):
        windows = fakeWindows(lecture, 12, seed=index)
        counts = np.zeros((12, 5), dtype=np.float32)
        counts[::2, 3] = 2                                # every second window labeled
        lectures[lecture] = (windows, counts)
    lectures["C"] = (fakeWindows("C", 5, seed=9), np.zeros((5, 5), dtype=np.float32))   # no ratings: skipped
    preprocessor = Preprocessor(CONFIG["data"]["featureColumns"], CONFIG["data"]["perMinuteColumns"])
    preprocessor.fit(pd.concat([w for w, _ in lectures.values()]))
    model, losses = trainModel(lectures, preprocessor, config, torch.device("cpu"))
    check("training loss goes down", losses[-1] < losses[0], f"{losses[0]:.3f} -> {losses[-1]:.3f}")
    again, lossesAgain = trainModel(lectures, preprocessor, config, torch.device("cpu"))
    check("same seed -> same training", np.allclose(losses, lossesAgain))
    try:
        trainModel({"C": lectures["C"]}, preprocessor, config, torch.device("cpu"))
        check("no ratings at all -> clear error", False)
    except SystemExit as error:
        check("no ratings at all -> clear error", "no valid ratings" in str(error))

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "model.pt"
        saveCheckpoint(path, model, preprocessor, LEVELS, 20.0, ["A", "B", "C"])
        loaded, loadedPreprocessor, info = loadCheckpoint(path)
        before = predictLecture(model, preprocessor, lectures["A"][0], LEVELS)
        after = predictLecture(loaded, loadedPreprocessor, lectures["A"][0], LEVELS)
        check("reloaded model gives the same predictions", np.allclose(before.filter(like="p").values,
                                                                       after.filter(like="p").values))
        check("checkpoint keeps levels, window duration, lectures and feature order",
              info["ratingLevels"] == LEVELS and info["windowDurationSec"] == 20.0
              and info["trainedOn"] == ["A", "B", "C"] and info["featureColumns"] == CONFIG["data"]["featureColumns"])


if __name__ == "__main__":
    targets()
    masking()
    preprocessing()
    stateAndProbabilities()
    evaluationMetrics()
    validation()
    trainingAndSaving()
    print("\nAll good." if all(results) else "\nSomething is WRONG, see above.")
