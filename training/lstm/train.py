"""
Train and evaluate the LSTM attention model on fixed-duration windows.

    1. Load windows.csv and reports.csv from a dataset prepared by analysis/prepare.py
       (python -m analysis.extract, then python -m analysis.prepare, or the Colab notebook),
       check it, and count each window's eligible ratings per level (0, 0.25, 0.5, 0.75, 1).
       Unlabeled windows stay in the sequences; they just add nothing to the loss.
    2. Leave-one-lecture-out test: every lecture is held out once. Preprocessing and models are
       fitted on the other lectures only. Three models are compared on the held-out lecture:
         - constant distribution: the training lectures' overall rating distribution, every window
         - time-only LSTM: the same LSTM, but its only input is elapsedLectureTime
         - full WAD LSTM: all configured features plus missingness indicators
       Metrics (lower is better): weighted cross-entropy, MAE of the mean rating, RPS.
    3. Train a final full model on all lectures and save it as a PyTorch checkpoint.
       This does NOT change prediction/model.joblib or the running application.

Settings are in training/lstm/config.toml. Outputs go to training/lstm/output/<duration>s/.

Run from the repo root:
    python -m training.lstm.train
    python -m training.lstm.train --data outputs/analysis/20s/prepared
    python -m training.lstm.train --config my_config.toml --data outputs/analysis/10s/prepared
"""

import argparse
import random
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from training.lstm.model import (CONFIG_PATH, Preprocessor, chooseDevice, crossEntropy, loadConfig,
                                 meanAbsoluteError, newModel, predictProbabilities, rankedProbabilityScore,
                                 saveCheckpoint, weightedCrossEntropySum, expectedAttention, attentionStd)
from training.sessions import repoPath

MODELS = ["Constant distribution", "Time-only LSTM", "Full WAD LSTM"]


# ---------- 1. data ----------

def checkWindows(windows: pd.DataFrame, dataConfig: dict) -> None:
    """Chronological, consecutive, no overlap, and every window (except a shorter last one) has the configured length."""
    duration, tolerance = dataConfig["windowDurationSec"], dataConfig["durationToleranceSec"]
    if dataConfig["windowOverlapSec"] != 0:
        raise SystemExit("Only windowOverlapSec = 0 is supported.")
    for lectureID, lecture in windows.groupby("lectureID", sort=False):
        if not np.array_equal(lecture["windowIndex"], np.arange(len(lecture))):
            raise SystemExit(f"{lectureID}: window indices are not 0, 1, 2, ... in order.")
        starts, ends = lecture["startSec"].to_numpy(), lecture["endSec"].to_numpy()
        if not (np.isfinite(starts).all() and np.isfinite(ends).all()) or (ends <= starts).any():
            raise SystemExit(f"{lectureID}: invalid window start or end times.")
        if abs(starts[0]) > tolerance or (np.abs(starts[1:] - ends[:-1]) > tolerance).any():
            raise SystemExit(f"{lectureID}: windows are not chronological and back to back (gap or overlap).")
        lengths = ends - starts
        wrong = np.abs(lengths[:-1] - duration) > tolerance
        if wrong.any() or lengths[-1] > duration + tolerance:
            bad = int(np.argmax(wrong)) if wrong.any() else len(lengths) - 1
            raise SystemExit(f"{lectureID}: window {bad} is {lengths[bad]:.2f} s long, but windowDurationSec is "
                             f"{duration:g}. Use a dataset prepared for {duration:g} s windows, or change the config.")


def ratingCounts(windows: pd.DataFrame, reports: pd.DataFrame, levels: list[float]) -> np.ndarray:
    """(windows, levels) counts of eligible ratings, joined on lectureID and windowIndex."""
    rated = reports[reports["eligible"].astype(bool) & reports["windowIndex"].notna()].copy()
    rated["windowIndex"] = rated["windowIndex"].astype(int)
    rated["level"] = rated["value"].map({level: index for index, level in enumerate(levels)})
    if rated["level"].isna().any():
        raise SystemExit(f"Eligible reports with ratings outside {levels}.")
    known = rated.merge(windows[["lectureID", "windowIndex"]], on=["lectureID", "windowIndex"], how="left",
                        indicator=True)
    if (known["_merge"] != "both").any():
        raise SystemExit("Some eligible reports point to a window that is not in windows.csv.")
    table = rated.groupby(["lectureID", "windowIndex", "level"]).size().unstack("level", fill_value=0)
    table = table.reindex(columns=range(len(levels)), fill_value=0)
    keys = pd.MultiIndex.from_frame(windows[["lectureID", "windowIndex"]])
    return table.reindex(keys, fill_value=0).to_numpy(dtype=np.float32)


def loadDataset(folder: Path, dataConfig: dict) -> dict[str, tuple[pd.DataFrame, np.ndarray]]:
    """{lectureID: (windows in order, rating counts per level)} after checking the prepared dataset."""
    for name in ("windows.csv", "reports.csv"):
        if not (folder / name).exists():
            raise SystemExit(f"No {name} in {folder}. Prepare a dataset with analysis/prepare.py "
                             f"for {dataConfig['windowDurationSec']:g} s windows.")
    windows = pd.read_csv(folder / "windows.csv", dtype={"lectureID": str})
    reports = pd.read_csv(folder / "reports.csv", dtype={"lectureID": str})
    windows = windows.sort_values(["lectureID", "windowIndex"], kind="stable").reset_index(drop=True)
    checkWindows(windows, dataConfig)

    levels = dataConfig["ratingLevels"]
    counts = ratingCounts(windows, reports, levels)
    if "ratingCount" in windows.columns and not np.array_equal(counts.sum(axis=1), windows["ratingCount"]):
        raise SystemExit("The ratings counted from reports.csv don't match ratingCount in windows.csv.")
    if (folder / "summary.csv").exists():
        summary = pd.read_csv(folder / "summary.csv", dtype={"lectureID": str}).set_index("lectureID")
        perLecture = pd.Series(counts.sum(axis=1), index=windows["lectureID"]).groupby(level=0).sum()
        if "totalRatings" in summary.columns and \
                not np.array_equal(perLecture.to_numpy(), summary.loc[perLecture.index, "totalRatings"].to_numpy()):
            raise SystemExit("The ratings counted from reports.csv don't match totalRatings in summary.csv.")

    lectures = {}
    for lectureID in windows["lectureID"].unique():
        rows = (windows["lectureID"] == lectureID).to_numpy()
        lectures[lectureID] = (windows[rows].reset_index(drop=True), counts[rows])
    return lectures


# ---------- 2. training ----------

def setSeed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def trainModel(train: dict, preprocessor: Preprocessor, config: dict, device: torch.device):
    """
    One epoch = zero gradients, run every training lecture as one sequence from a fresh state,
    accumulate (weighted cross-entropy numerator / all training ratings), clip, one optimizer step.
    Returns the model and the training loss of every epoch.
    """
    trainingConfig = config["training"]
    if trainingConfig["optimizer"] != "Adam":
        raise SystemExit("Only optimizer = \"Adam\" is supported.")
    lectures = [(torch.as_tensor(preprocessor.transform(windows), device=device).unsqueeze(0),
                 torch.as_tensor(counts, device=device))
                for windows, counts in train.values()]
    totalRatings = sum(float(counts.sum()) for _, counts in lectures)
    if totalRatings == 0:
        raise SystemExit("The training lectures have no valid ratings at all.")

    setSeed(trainingConfig["seed"])
    model = newModel(preprocessor.inputSize, config["model"]).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=trainingConfig["learningRate"],
                                 weight_decay=trainingConfig["weightDecay"])
    losses = []
    for _ in range(trainingConfig["epochs"]):
        model.train()
        optimizer.zero_grad()
        epochLoss = 0.0
        for inputs, counts in lectures:
            if counts.sum() == 0:
                continue                                   # nothing to learn from this lecture
            logits, _ = model(inputs)                      # fresh hidden and cell state for every lecture
            loss = weightedCrossEntropySum(logits[0], counts) / totalRatings
            loss.backward()                                # gradients add up over the lectures
            epochLoss += loss.item()
        torch.nn.utils.clip_grad_norm_(model.parameters(), trainingConfig["gradientClipNorm"])
        optimizer.step()
        losses.append(epochLoss)
    return model, losses


def constantDistribution(train: dict, levels: list[float], floor: float) -> np.ndarray:
    """The training lectures' overall rating distribution, with a tiny floor for unseen levels."""
    counts = sum(counts.sum(axis=0) for _, counts in train.values())
    distribution = counts / counts.sum()
    distribution = np.maximum(distribution, floor)
    return distribution / distribution.sum()


def metrics(probabilities: np.ndarray, counts: np.ndarray, levels: list[float]) -> dict:
    return {"crossEntropy": crossEntropy(probabilities, counts),
            "MAE": meanAbsoluteError(probabilities, counts, levels),
            "RPS": rankedProbabilityScore(probabilities, counts)}


def fitAndPredict(train: dict, test: tuple, config: dict, device: torch.device, missingIndicators: bool,
                  columns: list[str]):
    preprocessor = Preprocessor(columns, config["data"]["perMinuteColumns"], missingIndicators)
    preprocessor.fit(pd.concat([windows for windows, _ in train.values()], ignore_index=True))
    model, losses = trainModel(train, preprocessor, config, device)
    return predictProbabilities(model, preprocessor.transform(test[0]), device), losses, model, preprocessor


def leaveOneLectureOut(lectures: dict, config: dict, device: torch.device):
    levels = config["data"]["ratingLevels"]
    floor = config["evaluation"]["probabilityFloor"]
    predictions, results, losses = [], [], []
    for heldOut in lectures:
        train = {lecture: data for lecture, data in lectures.items() if lecture != heldOut}
        windows, counts = lectures[heldOut]
        constant = np.tile(constantDistribution(train, levels, floor), (len(windows), 1))
        timeOnly, timeLosses, *_ = fitAndPredict(train, lectures[heldOut], config, device, False,
                                                 config["data"]["timeOnlyColumns"])
        full, fullLosses, *_ = fitAndPredict(train, lectures[heldOut], config, device, True,
                                             config["data"]["featureColumns"])

        for name, probabilities, modelLosses in [(MODELS[0], constant, None), (MODELS[1], timeOnly, timeLosses),
                                                 (MODELS[2], full, fullLosses)]:
            results.append({"heldOutLecture": heldOut, "model": name, "labeledWindows": int((counts.sum(1) > 0).sum()),
                            "ratings": int(counts.sum()), **metrics(probabilities, counts, levels)})
            predictions.append(predictionTable(windows, counts, probabilities, levels, name, heldOut))
            if modelLosses:
                losses += [{"fold": heldOut, "model": name, "epoch": epoch + 1, "loss": loss}
                           for epoch, loss in enumerate(modelLosses)]
        scores = {row["model"]: row for row in results[-3:]}
        print(f"  {heldOut:30} " + " | ".join(
            f"{scores[name]['crossEntropy']:.3f} {scores[name]['MAE']:.3f} {scores[name]['RPS']:.3f}" for name in MODELS))
    return pd.concat(predictions, ignore_index=True), pd.DataFrame(results), pd.DataFrame(losses)


def predictionTable(windows, counts, probabilities, levels, modelName, heldOut) -> pd.DataFrame:
    table = windows[["lectureID", "windowIndex", "startSec", "endSec"]].copy()
    table.insert(0, "model", modelName)
    table.insert(0, "heldOutLecture", heldOut)
    for index, level in enumerate(levels):
        table[f"count{level:g}"] = counts[:, index].astype(int)
    table["ratingCount"] = counts.sum(axis=1).astype(int)
    for index, level in enumerate(levels):
        table[f"p{level:g}"] = probabilities[:, index]
    table["expectedAttention"] = expectedAttention(probabilities, levels)
    table["attentionStd"] = attentionStd(probabilities, levels)
    return table


# ---------- 3. main ----------

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH, help="settings file (default: training/lstm/config.toml)")
    parser.add_argument("--data", type=Path, help="prepared dataset folder (default: preparedDir in the config)")
    args = parser.parse_args()

    config = loadConfig(args.config)
    dataConfig = config["data"]
    for setting, required in [("batchSize", "lecture"), ("gradientAccumulation", "allLectures"),
                              ("sequenceLength", "lecture")]:
        if config["training"][setting] != required:
            raise SystemExit(f"Only {setting} = \"{required}\" is supported.")
    duration = dataConfig["windowDurationSec"]
    dataFolder = repoPath(args.data or dataConfig["preparedDir"].format(windowDurationSec=duration))
    outputFolder = repoPath(config["evaluation"]["outputDir"].format(windowDurationSec=duration))
    device = chooseDevice(config["training"]["device"])
    levels = dataConfig["ratingLevels"]

    lectures = loadDataset(dataFolder, dataConfig)
    allCounts = np.vstack([counts for _, counts in lectures.values()])
    print(f"{len(lectures)} lectures, {len(allCounts)} windows of {duration:g} s "
          f"({int((allCounts.sum(1) > 0).sum())} with ratings, {int(allCounts.sum())} ratings), device {device}")
    print("ratings per level:", {level: int(n) for level, n in zip(levels, allCounts.sum(axis=0))}, "\n")

    # 2. leave-one-lecture-out
    if len(lectures) < 2:
        raise SystemExit("The leave-one-lecture-out test needs at least 2 lectures.")
    print("cross-entropy MAE RPS per held-out lecture   (" + " | ".join(MODELS) + ")")
    predictions, results, losses = leaveOneLectureOut(lectures, config, device)
    summary = (results.groupby("model", sort=False)[["crossEntropy", "MAE", "RPS"]].mean()
               .reindex(MODELS).reset_index())   # every lecture counts equally
    print("\nMean over held-out lectures (each lecture counts equally, lower is better):")
    print(f"  {'Model':24} {'Cross-Entropy':>13} {'MAE':>7} {'RPS':>7}")
    for row in summary.itertuples():
        print(f"  {row.model:24} {row.crossEntropy:13.3f} {row.MAE:7.3f} {row.RPS:7.3f}")

    # 3. final model on all lectures
    final, finalLosses, model, preprocessor = fitAndPredict(lectures, next(iter(lectures.values())), config, device,
                                                            True, dataConfig["featureColumns"])
    losses = pd.concat([losses, pd.DataFrame({"fold": "final (all lectures)", "model": MODELS[2],
                                              "epoch": range(1, len(finalLosses) + 1), "loss": finalLosses})])

    outputFolder.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(outputFolder / "leave_one_out_predictions.csv", index=False)
    results.to_csv(outputFolder / "lecture_results.csv", index=False)
    summary.rename(columns={"model": "Model", "crossEntropy": "Cross-Entropy"}).to_csv(
        outputFolder / "comparison.csv", index=False)
    losses.to_csv(outputFolder / "training_losses.csv", index=False)
    saveCheckpoint(outputFolder / "model.pt", model.cpu(), preprocessor, levels, duration, list(lectures))
    print(f"\nSaved results and the final model (trained on all {len(lectures)} lectures) in {outputFolder}")
    print("prediction/model.joblib was not changed.")


if __name__ == "__main__":
    main()
