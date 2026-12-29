"""
ResultsAPI: the meeting point between the analysis pipeline and the frontend.

- The pipeline PUTS results in:
    transcript and predictions with the add...() methods,
    features and topic boundaries through the FeatureAggregator (useAggregator()).
- The FastAPI endpoints in main.py TAKE results out with getResults().

Everything is converted to JSON-safe dictionaries (NaN -> None) when it is taken out.
"""

import math
import threading
from dataclasses import asdict


class ResultsAPI:

    def __init__(self):
        self._lock = threading.Lock()   # the pipeline and the web server may run at the same time
        self.startLecture(None)

    # ---------- Called by the pipeline ----------
    def startLecture(self, lectureID, windowTimes=None):
        """Forget the previous lecture and start a new, empty one."""
        with self._lock:
            self.lectureID = lectureID
            self.finished = False
            self.transcript = []    # list[TranscriptSegment]
            self.predictions = []   # list[AttentionPrediction]
            self.features = []
            self.boundaries = []
            self.aggregator = None  # FeatureAggregator: holds the features and topic boundaries
            self.featureTable = None   # live lecture: a copy of the aggregator's table, given after every window
            self.windowTimes = windowTimes or []
            self.audioPath = None   # audio file of a recorded lecture (None for live lectures)

    def setAudio(self, audioPath):
        """Give the audio file of a recorded lecture, so the page can play it."""
        with self._lock:
            self.audioPath = audioPath

    def useAggregator(self, aggregator):
        """Give the FeatureAggregator of this lecture. Features and topic boundaries are read from it."""
        with self._lock:
            self.aggregator = aggregator

    def addTranscript(self, segments):
        """Add new TranscriptSegment objects."""
        with self._lock:
            self.transcript.extend(segments)

    def addFeatures(self, windows):
        """Add new FeatureWindow objects."""
        with self._lock:
            self.features.extend(windows)

    def addTopicBoundaries(self, boundaries):
        """Add new TopicBoundary objects."""
        with self._lock:
            self.boundaries.extend(boundaries)

    def addPredictions(self, predictions):
        """Add new AttentionPrediction objects."""
        with self._lock:
            self.predictions.extend(predictions)

    # ---------- Live lectures: the newest copy replaces the old one after every window ----------
    def addWindow(self, windowTime):
        """Add one finished audio window: {"windowIndex": ..., "startSec": ..., "endSec": ...}."""
        with self._lock:
            self.windowTimes.append(windowTime)

    def setFeatureTable(self, table):
        """Give a copy of the aggregator's feature table (pandas DataFrame)."""
        with self._lock:
            self.featureTable = table

    def setTopicBoundaries(self, boundaries):
        """Replace the topic boundaries (topic segmentation sends the whole list every time)."""
        with self._lock:
            self.boundaries = list(boundaries)

    def setPredictions(self, predictions):
        """Replace the predictions: earlier windows can change when more context arrives."""
        with self._lock:
            self.predictions = list(predictions)

    def endLecture(self):
        """Mark the lecture as finished (no more results will come)."""
        with self._lock:
            self.finished = True

    # ---------- Called by the FastAPI endpoints ----------
    def getResults(self):
        """Everything collected so far, ready to be sent as JSON."""
        with self._lock:
            features = [_toJSON(w) for w in self.features]
            boundaries = [_toJSON(b) for b in self.boundaries]

            if self.featureTable is not None:
                features = _tableToJSON(self.featureTable)
            elif self.aggregator is not None:
                features = _featureTableToJSON(self.aggregator)
                boundaries = [
                    _toJSON(b) for b in self.aggregator.topicBoundaries
                ]

            return {
                "lectureID": self.lectureID,
                "finished": self.finished,
                "hasAudio": self.audioPath is not None,
                "windows": list(self.windowTimes),
                "transcript": [_toJSON(s) for s in self.transcript],
                "features": features,
                "topicBoundaries": boundaries,
                "predictions": [_toJSON(p) for p in self.predictions],
            }


# ---------- Helpers ----------

def _clean(value):
    """NaN is not valid JSON, so it becomes None (null in JSON)."""
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, dict):
        return {key: _clean(v) for key, v in value.items()}
    return value


def _toJSON(obj):
    """Turn a data class object into a dictionary without NaN values."""
    return {key: _clean(value) for key, value in asdict(obj).items()}


def _featureTableToJSON(aggregator):
    """
    Turn the aggregator's feature table (one row per window) into the
    FeatureWindow shape the frontend uses:
        [{"lectureID": ..., "windowIndex": ..., "features": {name: value, ...}}, ...]
    """
    try:
        table = aggregator.getFeatures()
    except ValueError:          # AggregationError: no features received yet
        return []
    return _tableToJSON(table)


def _tableToJSON(table):
    """One row per window -> [{"lectureID": ..., "windowIndex": ..., "features": {...}}, ...]"""
    featureNames = [c for c in table.columns if c not in ("lectureID", "windowIndex")]
    windows = []
    for _, row in table.iterrows():
        windows.append({
            "lectureID": str(row["lectureID"]),
            "windowIndex": int(row["windowIndex"]),                        # numpy number -> normal int
            "features": {name: _clean(float(row[name])) for name in featureNames},
        })
    return windows


# One shared object for the whole program.
# Teammates use it with:   from api.results_api import results
results = ResultsAPI()
