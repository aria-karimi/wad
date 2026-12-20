"""
Predict attention levels for lecture windows with a trained model.

Used by the pipeline (api/analysis.py loads prediction/model.joblib). The model file says
which kind of model it is, so the demo can use either one without code changes:
    "random_forest": trained with  python -m training.random_forest.train --use
    "kmeans":        trained with  python -m training.kmeans.train   (older files have no type: k-means)
"""

from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from shared.contracts import AttentionPrediction


def perMinuteRates(features: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    """
    Turn counts into counts per minute, so windows of different lengths are comparable
    (training windows are 5-89 s, prediction windows 10 s). Needs the windowLength column.
    Used by both training and prediction, so both prepare the features the same way.
    """
    features = features.copy()
    minutes = features["windowLength"].where(features["windowLength"] > 0) / 60   # 0 s -> NaN, not infinity
    for column in columns:
        features[column] = features[column] / minutes
    return features


class AttentionPredictor:
    """Attention levels for lecture windows, using a trained Random Forest or k-means model."""

    def __init__(self):
        self.modelType: str | None = None             # "random_forest" or "kmeans"
        self.featureColumns: list[str] = []          # columns the model was trained on, in this order
        self.model = None
        # Random Forest
        self.perMinute: list[str] = []               # count columns turned into per-minute rates
        self.levels: list[float] = []                # class number -> attention level
        # k-means
        self.scaler = None                           # the StandardScaler fitted during training
        self.levelByCluster: dict[int, float] = {}   # cluster number -> attention level

    def loadModel(self, modelPath: str | Path) -> None:
        """Load everything the training saved."""
        modelData = joblib.load(modelPath)
        self.modelType = modelData.get("type", "kmeans")   # files saved before types existed are k-means
        self.featureColumns = modelData["featureColumns"]
        if self.modelType == "random_forest":
            self.model = modelData["model"]
            self.perMinute = modelData["perMinute"]
            self.levels = modelData["levels"]
        elif self.modelType == "kmeans":
            self.model = modelData["kmeans"]
            self.scaler = modelData["scaler"]
            self.levelByCluster = modelData["levelByCluster"]
        else:
            raise ValueError(f"Unknown model type in {modelPath}: {self.modelType!r}")

    def predict(self, features: pd.DataFrame) -> list[AttentionPrediction]:
        """One AttentionPrediction per window. Windows the model can't predict get NaN."""
        if self.model is None:
            raise RuntimeError("Model not loaded. Call loadModel() first.")

        needed = self.featureColumns + (["windowLength"] if self.perMinute else [])
        missingFeatures = [col for col in needed if col not in features.columns]
        if missingFeatures:
            raise ValueError(f"Missing required features: {missingFeatures}")

        if self.modelType == "random_forest":
            levels = self._predictRandomForest(features)
        else:
            levels = self._predictKmeans(features)

        return [
            AttentionPrediction(
                lectureID=str(lectureID),
                windowIndex=int(windowIndex),
                attentionLevel=float(attentionLevel),
            )
            for lectureID, windowIndex, attentionLevel in zip(features["lectureID"], features["windowIndex"], levels)
        ]

    def _predictRandomForest(self, features: pd.DataFrame) -> pd.Series:
        # The Random Forest handles missing values itself, so every window gets a prediction.
        featureValues = perMinuteRates(features, self.perMinute)[self.featureColumns]
        classes = self.model.predict(featureValues)
        return pd.Series([self.levels[int(c)] for c in classes], index=features.index)

    def _predictKmeans(self, features: pd.DataFrame) -> pd.Series:
        featureValues = features[self.featureColumns]           # only the model's columns, in training order
        usableFeatures = featureValues.notna().all(axis=1)      # True for windows with no missing features
        levels = pd.Series(np.nan, index=features.index)        # NaN = no data, by default
        if usableFeatures.any():
            clusterLabels = self.model.predict(self.scaler.transform(featureValues[usableFeatures]))
            levels[usableFeatures] = [self.levelByCluster[int(label)] for label in clusterLabels]
        return levels