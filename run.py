from shared.cudaRuntime import prepareCudaRuntime

# This is needed before the imports, in case cuda needs to be initialized.
if __name__ == "__main__":
    prepareCudaRuntime()

import argparse
from pathlib import Path
import uvicorn
from lectureAnalyzer import LectureAnalyzer
from prediction.predictor import AttentionPredictor
from api.results_api import results
from api.main import app

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("audioPath", type=Path)
    args = parser.parse_args()
    lectureID = args.audioPath.stem

    analyzer = LectureAnalyzer(args.audioPath, lectureID, mode="default")
    features = analyzer.extractFeatures()

    predictor = AttentionPredictor()
    predictor.loadModel("prediction/model.joblib")
    predictions = predictor.predict(features)

    results.startLecture(lectureID, analyzer.windowTimes)
    results.setAudio(args.audioPath)
    results.useAggregator(analyzer.aggregator)
    results.addTranscript(analyzer.transcript)
    results.addPredictions(predictions)
    results.endLecture()

    uvicorn.run(app, host="127.0.0.1", port=8000)