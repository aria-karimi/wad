"""
ResultsAPI: the meeting point between the analysis pipeline and the frontend.

- The pipeline (teammates' code) PUTS results in with the add...() methods.
- The FastAPI endpoints in main.py TAKE results out with getResults().

Everything is stored using the data classes from shared/contracts.py and
converted to JSON-safe dictionaries (NaN -> None) when it is taken out.
"""

import math
import threading
from dataclasses import asdict


class ResultsAPI:

    def __init__(self):
        self._lock = threading.Lock()   # the pipeline and the web server may run at the same time
        self.startLecture(None)

    # ---------- Called by the pipeline ----------

    def startLecture(self, lectureID):
        """Forget the previous lecture and start a new, empty one."""
        with self._lock:
            self.lectureID = lectureID
            self.finished = False
            self.transcript = []    # list[TranscriptSegment]
            self.features = []      # list[FeatureWindow]
            self.boundaries = []    # list[TopicBoundary]
            self.predictions = []   # list[AttentionPrediction]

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

    def endLecture(self):
        """Mark the lecture as finished (no more results will come)."""
        with self._lock:
            self.finished = True

    # ---------- Called by the FastAPI endpoints ----------

    def getResults(self):
        """Everything collected so far, ready to be sent as JSON."""
        with self._lock:
            return {
                "lectureID": self.lectureID,
                "finished": self.finished,
                "transcript": [_toJSON(s) for s in self.transcript],
                "features": [_toJSON(w) for w in self.features],
                "topicBoundaries": [_toJSON(b) for b in self.boundaries],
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


# One shared object for the whole program.
# Teammates use it with:   from api.results_api import results
results = ResultsAPI()
