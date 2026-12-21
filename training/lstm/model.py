"""
The LSTM attention model: preprocessing, network, loss, metrics, saving and inference.

For every window the model predicts five probabilities, one per rating level
(0, 0.25, 0.5, 0.75, 1): the expected distribution of the students' answers.
It is causal: the prediction for a window only uses that window and the ones before it.

Used by train.py; inference on a new lecture:
    model, preprocessor, info = loadCheckpoint("training/lstm/output/20s/model.pt")
    predictions = predictLecture(model, preprocessor, windows, info["ratingLevels"])
"""

import math
import tomllib
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn

from prediction.predictor import perMinuteRates

CONFIG_PATH = Path(__file__).with_name("config.toml")


def loadConfig(path: str | Path = CONFIG_PATH) -> dict:
    with Path(path).open("rb") as file:
        return tomllib.load(file)


# ---------- preprocessing ----------

def featureTable(windows: pd.DataFrame, featureColumns: list[str], perMinute: list[str]) -> pd.DataFrame:
    """
    The raw feature values in the configured order, with counts per minute.
    None, NaN and +-infinity all become NaN (missing). Valid zeros stay zero.
    """
    windows = windows.copy()
    if "elapsedLectureTime" not in windows.columns and "startSec" in windows.columns:
        windows["elapsedLectureTime"] = windows["startSec"]
    if "windowLength" not in windows.columns and {"startSec", "endSec"} <= set(windows.columns):
        windows["windowLength"] = windows["endSec"] - windows["startSec"]
    missing = [c for c in featureColumns if c not in windows.columns]
    if missing:
        raise ValueError(f"Missing feature columns: {missing}")
    numeric = windows[featureColumns + ["windowLength"]].apply(pd.to_numeric, errors="coerce")
    numeric = numeric.replace([np.inf, -np.inf], np.nan)
    numeric = perMinuteRates(numeric, [c for c in perMinute if c in featureColumns])
    return numeric[featureColumns].replace([np.inf, -np.inf], np.nan)


class Preprocessor:
    """
    Fitted on the training lectures only. For every feature: fill missing values with the training
    median, standardize with the training mean and standard deviation, and (optionally) append a 0/1
    missingness indicator that is not standardized. Input size = features x 2 (or x 1 without indicators).
    """

    def __init__(self, featureColumns: list[str], perMinute: list[str], missingIndicators: bool = True):
        self.featureColumns = list(featureColumns)
        self.perMinute = list(perMinute)
        self.missingIndicators = missingIndicators
        self.medians: dict[str, float] = {}
        self.means: dict[str, float] = {}
        self.stds: dict[str, float] = {}

    @property
    def inputSize(self) -> int:
        return len(self.featureColumns) * (2 if self.missingIndicators else 1)

    def fit(self, windows: pd.DataFrame) -> "Preprocessor":
        values = featureTable(windows, self.featureColumns, self.perMinute)
        for column in self.featureColumns:
            observed = values[column].dropna()
            if observed.empty:
                warnings.warn(f"{column} is missing in every training window: it is filled with 0 "
                              "and only its missingness indicator carries information.")
                self.medians[column], self.means[column], self.stds[column] = 0.0, 0.0, 1.0
                continue
            filled = values[column].fillna(observed.median())
            std = float(filled.std(ddof=0))
            self.medians[column] = float(observed.median())
            self.means[column] = float(filled.mean())
            self.stds[column] = std if std > 0 and math.isfinite(std) else 1.0   # constant feature: no scaling
        return self

    def transform(self, windows: pd.DataFrame) -> np.ndarray:
        """One row per window: standardized features, then missingness indicators."""
        if not self.medians:
            raise RuntimeError("Call fit() before transform().")
        values = featureTable(windows, self.featureColumns, self.perMinute)
        isMissing = values.isna()
        scaled = [(values[c].fillna(self.medians[c]) - self.means[c]) / self.stds[c] for c in self.featureColumns]
        parts = [np.column_stack(scaled)]
        if self.missingIndicators:
            parts.append(isMissing.to_numpy(dtype=float))
        return np.hstack(parts).astype(np.float32)

    def toDict(self) -> dict:
        return {"featureColumns": self.featureColumns, "perMinute": self.perMinute,
                "missingIndicators": self.missingIndicators,
                "medians": self.medians, "means": self.means, "stds": self.stds}

    @classmethod
    def fromDict(cls, data: dict) -> "Preprocessor":
        preprocessor = cls(data["featureColumns"], data["perMinute"], data["missingIndicators"])
        preprocessor.medians, preprocessor.means, preprocessor.stds = data["medians"], data["means"], data["stds"]
        return preprocessor


# ---------- network ----------

class AttentionLSTM(nn.Module):
    """Input features -> unidirectional LSTM -> linear layer -> five logits, for every window."""

    def __init__(self, inputSize: int, hiddenSize: int, numLayers: int, dropout: float,
                 bidirectional: bool, numClasses: int):
        super().__init__()
        if bidirectional:
            raise ValueError("bidirectional must be false: the model may not look at future windows.")
        self.settings = {"inputSize": inputSize, "hiddenSize": hiddenSize, "numLayers": numLayers,
                         "dropout": dropout, "bidirectional": bidirectional, "numClasses": numClasses}
        self.lstm = nn.LSTM(inputSize, hiddenSize, numLayers, batch_first=True,
                            dropout=dropout if numLayers > 1 else 0.0)
        self.output = nn.Linear(hiddenSize, numClasses)

    def forward(self, x: torch.Tensor, state=None):
        """
        x: (lectures, windows, inputSize). state=None starts from zero hidden and cell states,
        which is how every lecture starts. Returns logits (lectures, windows, classes) and the
        final state, so a live lecture can be fed one window at a time.
        """
        hidden, state = self.lstm(x, state)
        return self.output(hidden), state


def newModel(inputSize: int, modelConfig: dict) -> AttentionLSTM:
    return AttentionLSTM(inputSize, modelConfig["hiddenSize"], modelConfig["numLayers"], modelConfig["dropout"],
                         modelConfig["bidirectional"], modelConfig["numClasses"])


def chooseDevice(setting: str) -> torch.device:
    if setting == "auto":
        return torch.device("cuda" if torch.cuda.is_available() else "cpu")
    return torch.device(setting)


# ---------- loss and metrics ----------

def weightedCrossEntropySum(logits: torch.Tensor, counts: torch.Tensor) -> torch.Tensor:
    """
    The numerator of the training objective: -sum_t n[t] * sum_c q[t,c] * log p[t,c].
    Since n[t] * q[t,c] is the number of ratings of class c in window t, this is
    -sum(counts * log p). Windows without ratings add exactly zero.
    """
    logProbabilities = torch.log_softmax(logits, dim=-1)
    terms = torch.where(counts > 0, counts * logProbabilities, torch.zeros_like(logProbabilities))
    return -terms.sum()


def crossEntropy(probabilities: np.ndarray, counts: np.ndarray) -> float:
    """Annotation-count-weighted cross-entropy of predicted probabilities (same definition as training)."""
    total = counts.sum()
    if total == 0:
        return float("nan")
    logs = np.log(np.clip(probabilities, 1e-12, None))
    return float(-(counts * logs).sum() / total)


def meanAbsoluteError(probabilities: np.ndarray, counts: np.ndarray, levels: list[float]) -> float:
    """|actual mean rating - predicted mean rating|, averaged over labeled windows (each window counts once)."""
    labeled = counts.sum(axis=1) > 0
    if not labeled.any():
        return float("nan")
    levels = np.asarray(levels)
    actual = (counts[labeled] @ levels) / counts[labeled].sum(axis=1)
    predicted = probabilities[labeled] @ levels
    return float(np.mean(np.abs(actual - predicted)))


def rankedProbabilityScore(probabilities: np.ndarray, counts: np.ndarray) -> float:
    """
    RPS averaged over every individual rating: for a rating of class y,
    sum_k (F[k] - [y <= k])^2 / (classes - 1), with F the predicted cumulative probabilities.
    Computed from the counts, without repeating each rating.
    """
    total = counts.sum()
    if total == 0:
        return float("nan")
    classes = probabilities.shape[1]
    cumulative = np.cumsum(probabilities, axis=1)[:, :-1]                    # F[0..classes-2]
    steps = (np.arange(classes)[:, None] <= np.arange(classes - 1)[None, :])  # [y <= k] for every y
    perClass = ((cumulative[:, None, :] - steps[None, :, :]) ** 2).sum(axis=2) / (classes - 1)
    return float((perClass * counts).sum() / total)


def expectedAttention(probabilities: np.ndarray, levels: list[float]) -> np.ndarray:
    """sum_c p[c] * v[c]: the main attention line."""
    return np.asarray(probabilities) @ np.asarray(levels)


def attentionStd(probabilities: np.ndarray, levels: list[float]) -> np.ndarray:
    """
    sqrt(sum_c p[c] * (v[c] - expected)^2): the predicted spread of the students' answers
    (not the model's confidence).
    """
    probabilities, levels = np.asarray(probabilities), np.asarray(levels)
    expected = probabilities @ levels
    return np.sqrt((probabilities * (levels[None, :] - expected[:, None]) ** 2).sum(axis=1))


# ---------- inference and saving ----------

@torch.no_grad()
def predictProbabilities(model: AttentionLSTM, inputs: np.ndarray, device: torch.device | None = None) -> np.ndarray:
    """Softmax probabilities (windows, classes) for one lecture, starting from a fresh state."""
    device = device or next(model.parameters()).device
    model.eval()
    logits, _ = model(torch.as_tensor(inputs, device=device).unsqueeze(0))
    return torch.softmax(logits[0], dim=-1).cpu().numpy()


def predictLecture(model: AttentionLSTM, preprocessor: Preprocessor, windows: pd.DataFrame,
                   levels: list[float]) -> pd.DataFrame:
    """Five probabilities, expected attention and its spread for every window of one lecture."""
    windows = windows.sort_values("windowIndex")
    probabilities = predictProbabilities(model, preprocessor.transform(windows))
    result = windows[["lectureID", "windowIndex"]].reset_index(drop=True).copy()
    for index, level in enumerate(levels):
        result[f"p{level:g}"] = probabilities[:, index]
    result["expectedAttention"] = expectedAttention(probabilities, levels)
    result["attentionStd"] = attentionStd(probabilities, levels)
    return result


def saveCheckpoint(path: str | Path, model: AttentionLSTM, preprocessor: Preprocessor, levels: list[float],
                   windowDurationSec: float, trainedOn: list[str]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "stateDict": model.state_dict(),
        "architecture": model.settings,
        "featureColumns": preprocessor.featureColumns,
        "preprocessing": preprocessor.toDict(),
        "ratingLevels": list(levels),
        "windowDurationSec": float(windowDurationSec),
        "trainedOn": list(trainedOn),
    }, path)


def loadCheckpoint(path: str | Path, device: str = "cpu"):
    """Returns (model, preprocessor, info). info has ratingLevels, windowDurationSec, trainedOn, featureColumns."""
    data = torch.load(path, map_location=device, weights_only=True)
    model = AttentionLSTM(**data["architecture"]).to(device)
    model.load_state_dict(data["stateDict"])
    model.eval()
    preprocessor = Preprocessor.fromDict(data["preprocessing"])
    info = {key: data[key] for key in ("ratingLevels", "windowDurationSec", "trainedOn", "featureColumns")}
    return model, preprocessor, info
