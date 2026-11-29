
# Used by LectureAnalyzer; trained with: python -m training.run.
from pathlib import Path
import pandas as pd
import joblib
import numpy as np
from shared.contracts import AttentionPrediction

class AttentionPredictor:
    """Attention levels for lecture windows, using a trained k-means model."""

    def __init__(self):
        self.featureColumns: list[str] = []          # columns the model was trained on, in this order
        self.scaler = None                           # the StandardScaler fitted during training
        self.model = None                            # the trained KMeans
        self.levelByCluster: dict[int, float] = {}   # cluster number -> attention level

    def loadModel(self, modelPath: str | Path) -> None:
        """Load everything training/train.py saved."""
        modelData = joblib.load(modelPath)
        self.featureColumns = modelData["featureColumns"]
        self.scaler = modelData["scaler"]
        self.model = modelData["kmeans"]
        self.levelByCluster = modelData["levelByCluster"]

    def predict(self, features: pd.DataFrame) -> list[AttentionPrediction]:
        """One AttentionPrediction per window. Windows with missing features get NaN."""
        if self.model is None:
            raise RuntimeError("Model not loaded. Call loadModel() first.")

        missingFeatures = [col for col in self.featureColumns if col not in features.columns]
        if missingFeatures:
            raise ValueError(f"Missing required features: {missingFeatures}")

        featureValues = features[self.featureColumns]           # only the model's columns, in training order
        usableFeatures = featureValues.notna().all(axis=1)      # True for windows with no missing features

        levels = pd.Series(np.nan, index=features.index)        # NaN = no data, by default
        if usableFeatures.any():
            clusterLabels = self.model.predict(self.scaler.transform(featureValues[usableFeatures]))
            levels[usableFeatures] = [self.levelByCluster[int(label)] for label in clusterLabels]

        return [
            AttentionPrediction(
                lectureID=str(lectureID),
                windowIndex=int(windowIndex),
                attentionLevel=float(attentionLevel),
            )
            for lectureID, windowIndex, attentionLevel in zip(features["lectureID"], features["windowIndex"], levels)
        ]