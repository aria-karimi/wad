from shared.cudaRuntime import prepareCudaRuntime

# This is needed before the imports, in case cuda needs to be initialized.
if __name__ == "__main__":
    prepareCudaRuntime()

import argparse
from pathlib import Path
import uvicorn
from api.analysis import analyzeLecture
from api.main import app

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    # optional: without a file, the website starts at the home screen and lectures are uploaded there
    parser.add_argument("audioPath", type=Path, nargs="?")
    args = parser.parse_args()

<<<<<<< HEAD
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
=======
    if args.audioPath is not None:
        analyzeLecture(args.audioPath)
        print("Results: http://127.0.0.1:8000/recorded/recorded.html", flush=True)
>>>>>>> origin/dev

    uvicorn.run(app, host="127.0.0.1", port=8000)