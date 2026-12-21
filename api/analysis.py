"""
Runs the real analysis pipeline on one recorded lecture file and puts the results
into ResultsAPI. Used by run.py (file on the command line) and by /api/analyze.
Same steps run.py used before: LectureAnalyzer -> AttentionPredictor -> ResultsAPI.
"""

import threading
from pathlib import Path

import soundfile

from api.results_api import results

MODEL_PATH = "prediction/model.joblib"

# how far the current analysis is; the upload page asks for this through /api/status
status = {"state": "idle", "error": None}     # state: idle, running, done or failed
totalSeconds = 0
currentAnalyzer = None


def analyzeLecture(audioPath, lectureID=None):
    """Analyze one audio file and put everything into ResultsAPI. Returns when finished."""
    global totalSeconds, currentAnalyzer
    # Imported here so the website can start quickly; the models load only when needed.
    from lectureAnalyzer import LectureAnalyzer
    from prediction.predictor import AttentionPredictor

    audioPath = Path(audioPath)
    lectureID = lectureID or audioPath.stem

    # how long the lecture is, in seconds (read from the file's header, so it is instant)
    totalSeconds = soundfile.info(str(audioPath)).duration

    analyzer = LectureAnalyzer(audioPath, lectureID)
    currentAnalyzer = analyzer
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


def startInBackground(audioPath, lectureID=None):
    """Start the analysis in a separate thread, so the server can answer /api/status meanwhile."""
    global currentAnalyzer
    if status["state"] == "running":
        return False                  # only one lecture at a time
    status["state"] = "running"
    status["error"] = None
    currentAnalyzer = None

    def work():
        try:
            analyzeLecture(audioPath, lectureID)
            status["state"] = "done"
        except Exception as error:
            print(f"Analysis failed: {error}", flush=True)
            status["state"] = "failed"
            status["error"] = str(error)

    threading.Thread(target=work, daemon=True).start()
    return True


def getStatus():
    """How far the analysis is: the seconds of audio processed so far, as a percentage."""
    windowTimes = getattr(currentAnalyzer, "windowTimes", [])   # one entry per finished window
    if status["state"] == "done":
        percent = 100
    elif len(windowTimes) == 0 or totalSeconds == 0:
        percent = 0                   # still loading the models
    else:
        doneSeconds = windowTimes[-1]["endSec"]                   # where the last finished window ends
        percent = min(99, round(doneSeconds * 100 / totalSeconds))   # 100 only when really finished
    return {"state": status["state"], "percent": percent, "error": status["error"]}
