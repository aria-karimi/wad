"""
Runs the real analysis pipeline on one recorded lecture file and puts the results
into ResultsAPI. Used by run.py (file on the command line) and by /api/analyze.
Same steps run.py used before: LectureAnalyzer -> AttentionPredictor -> ResultsAPI.
"""

from pathlib import Path

from api.results_api import results

MODEL_PATH = "prediction/model.joblib"


def analyzeLecture(audioPath, lectureID=None):
    """Analyze one audio file and put everything into ResultsAPI. Returns when finished."""
    # Imported here so the website can start quickly; the models load only when needed.
    from lectureAnalyzer import LectureAnalyzer
    from prediction.predictor import AttentionPredictor

    audioPath = Path(audioPath)
    lectureID = lectureID or audioPath.stem

    analyzer = LectureAnalyzer(audioPath, lectureID)
    features = analyzer.extractFeatures()

    predictor = AttentionPredictor()
    predictor.loadModel(MODEL_PATH)
    predictions = predictor.predict(features)

    results.startLecture(lectureID, analyzer.windowTimes)
    results.setAudio(audioPath)
    results.useAggregator(analyzer.aggregator)
    results.addTranscript(analyzer.transcript)
    results.addPredictions(predictions)
    results.endLecture()