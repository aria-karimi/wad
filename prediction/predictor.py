#Predicts Attention with trained kmeans model
# python -m prediction.run <-- to run
from pathlib import Path
import pandas as pd
import joblib
import numpy as np
from shared.contracts import AttentionPrediction

class AttentionPredictor:
    
    # attention levels for lecture windows using a trained KMeans model.


    def __init__(self):
        self.featureColumns: list[str] = [] #coloumn names to train the model
        self.scaler = None #scaler to scale the features
        self.model=None #trained kmeans model
        self.levelByCluster: dict[int, float] = {} #mapping of cluster to attention level

    def loadModel(self, modelPath: str | Path) -> None:
        #load everthing from train.py
        modelData = joblib.load(modelPath)
        self.featureColumns = modelData["featureColumns"]
        self.scaler = modelData["scaler"]
        self.model = modelData["kmeans"]
        self.levelByCluster = modelData["levelByCluster"]


    
    def predict(self, features: pd.DataFrame) -> list[AttentionPrediction]:
       
            # Predicts attention levels for the given feature table. window by window
            # Windows with missing features get NaN.
        if self.model is None:
            raise RuntimeError("Model not loaded. Call loadModel() first.")

        missingFeatures = [col for col in self.featureColumns if col not in features.columns]
        if missingFeatures:
            raise ValueError(f"Missing required features: {missingFeatures}")

        featureValues = features[self.featureColumns]
        usableFeatures = featureValues.notna().all(axis=1)  # Drop rows with any NaN values
        
        levels = pd.Series(np.nan, index=features.index)  # NaN = no data, by default
        if usableFeatures.any():
            clusterLabels = self.model.predict(self.scaler.transform(featureValues[usableFeatures]))
            levels[usableFeatures] = [self.levelByCluster[label] for label in clusterLabels]

        return [
            AttentionPrediction(
                lectureID=str(lectureID),
                windowIndex=int(windowIndex),
                attentionLevel=float(attentionLevel),
            )
            for lectureID, windowIndex, attentionLevel in zip(features["lectureID"], features["windowIndex"], levels)
        ]