"""
Runs the analysis pipeline on a LIVE lecture from the microphone and puts the results
into ResultsAPI while the lecture goes on. Used by the /api/live/... endpoints in main.py.

Same steps as a recorded lecture (api/analysis.py), but window by window:
    LiveAudioInput (Oğuz) -> acoustic + NLP in parallel -> FeatureAggregator
    -> AttentionPredictor on everything so far -> ResultsAPI
Predictions are made again after every window, so earlier windows can change when
NLP features that needed the next window's context arrive (see the SDD, figure 3).
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import numpy as np

from api.analysis import MODEL_PATH
from api.results_api import results

# state: idle, starting (loading models), running, stopping (finishing the last audio), done, failed
status = {"state": "idle", "error": None, "overflows": 0}
startedAt = None          # time.monotonic() when the microphone started
stoppedAt = None          # time.monotonic() when the lecturer pressed stop
currentInput = None       # the LiveAudioInput of the running lecture
stopRequested = False


def listMicrophones():
    """The microphones the lecturer can choose from: [{"id": 3, "name": "...", "default": True}, ...]"""
    import sounddevice as sd

    try:
        default = sd.query_devices(kind="input")       # the system's default microphone
    except Exception:                                   # no microphone at all
        return []
    microphones = []
    for device in sd.query_devices():
        # Windows lists every microphone once per audio system (MME, WASAPI...);
        # showing only the default microphone's system keeps every name once.
        if device["max_input_channels"] > 0 and device["hostapi"] == default["hostapi"]:
            microphones.append({
                "id": device["index"],
                "name": device["name"],
                "default": device["index"] == default["index"],
            })
    return microphones


def startLive(device=None):
    """Start a live lecture in the background. False if a lecture is already running."""
    global stopRequested, startedAt, stoppedAt
    if status["state"] in ("starting", "running", "stopping"):
        return False
    status.update(state="starting", error=None, overflows=0)
    stopRequested = False
    startedAt = None
    stoppedAt = None
    results.startLecture(None)        # the page shows nothing old while the models load
    threading.Thread(target=_work, args=(device,), daemon=True).start()
    return True


def stopLive():
    """The lecturer pressed stop: the audio captured so far is still analyzed."""
    global stopRequested, stoppedAt
    if status["state"] not in ("starting", "running"):
        return False
    stopRequested = True
    stoppedAt = time.monotonic()
    if status["state"] == "running":
        status["state"] = "stopping"
        currentInput.stop()           # nextWindow() gives the remaining audio, then None
    return True


def getLiveStatus():
    """State, error and how long the microphone has been recording (in seconds)."""
    if startedAt is None:
        elapsed = 0
    else:
        elapsed = (stoppedAt or time.monotonic()) - startedAt
    return {"state": status["state"], "error": status["error"],
            "elapsedSec": round(elapsed, 1), "overflows": status["overflows"]}


def _work(device):
    global currentInput, startedAt
    try:
        _analyzeLive(device)
        status["state"] = "done"
    except Exception as error:
        print(f"Live analysis failed: {error}", flush=True)
        status["state"] = "failed"
        status["error"] = str(error)
    finally:
        if currentInput is not None:
            currentInput.close()          # always give the microphone back
        results.endLecture()


def _analyzeLive(device):
    global currentInput, startedAt
    # Imported here so the website starts quickly; the models load only when a lecture starts.
    from aggregation.aggregation import FeatureAggregator
    from audio.acoustic import AcousticAnalyzer
    from audio.live_audio_input import LiveAudioInput
    from nlp.pipeline import NLPPipeline
    from prediction.predictor import AttentionPredictor
    from shared.contracts import FeatureWindow

    lectureID = "live-" + datetime.now().strftime("%Y-%m-%d-%H%M%S")
    print("Loading the models for the live lecture...", flush=True)
    acoustic = AcousticAnalyzer()
    nlp = NLPPipeline()
    predictor = AttentionPredictor()
    predictor.loadModel(MODEL_PATH)
    aggregator = FeatureAggregator(lectureID)

    results.startLecture(lectureID)
    if stopRequested:                  # stopped while the models were loading
        return

    currentInput = LiveAudioInput(lectureID)
    currentInput.open(device)
    startedAt = time.monotonic()
    status["state"] = "running"
    print("Live lecture started.", flush=True)

    with ThreadPoolExecutor(max_workers=2) as executor:
        while (window := currentInput.nextWindow()) is not None:
            status["overflows"] += currentInput.windowInputOverflows
            acousticFuture = executor.submit(acoustic.extractFeatures, window)
            nlpFuture = executor.submit(nlp.process, window)
            acousticFeatures = acousticFuture.result()
            nlpResult = nlpFuture.result()

            aggregator.addFeatures(FeatureWindow(
                lectureID=lectureID,
                windowIndex=window.index,
                features={"elapsedLectureTime": window.startSec},
            ))
            aggregator.addFeatures(acousticFeatures)
            _addNLPResult(aggregator, nlpResult)
            results.addWindow({"windowIndex": window.index,
                               "startSec": window.startSec, "endSec": window.endSec})
            _publish(aggregator, predictor)
            print(f"Live window {window.index} done", flush=True)

        # the lecturer stopped: the last unfinished sentence is analyzed too
        _addNLPResult(aggregator, executor.submit(nlp.flush).result())
        _publish(aggregator, predictor)


def _addNLPResult(aggregator, result):
    results.addTranscript(result.transcript)
    for features in result.features:
        aggregator.addFeatures(features)
    if result.boundaries is not None:
        aggregator.addBoundaries(result.boundaries)


def _publish(aggregator, predictor):
    """Predict every window again and give the page a copy of everything so far."""
    table = aggregator.getFeatures()
    # NLP features of the newest windows can arrive later; until then they are missing (NaN).
    modelInput = table.copy()
    needed = predictor.featureColumns + (["windowLength"] if predictor.perMinute else [])
    for column in needed:
        if column not in modelInput.columns:
            modelInput[column] = np.nan
    results.setFeatureTable(table)
    results.setTopicBoundaries(list(aggregator.topicBoundaries))
    results.setPredictions(predictor.predict(modelInput))
