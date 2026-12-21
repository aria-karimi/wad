from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from aggregation.aggregation import FeatureAggregator
from audio.acoustic import AcousticAnalyzer
from audio.audio_input import AudioInput
from nlp.pipeline import NLPPipeline, NLPResult
from shared.contracts import FeatureWindow


class LectureAnalyzer:
    def __init__(self, audioPath: str | Path, lectureID: str, mod: str = "default"):
        self.audioPath = Path(audioPath)
        self.lectureID = lectureID
        self.mod = mod      # "default": fixed 10 s windows (prediction); "promtedTimes": audio.txt (training)
    def extractFeatures(self):
        print("Initializing analyzers...", flush=True)
        audioInput = AudioInput(self.lectureID,self.mod)
        acoustic = AcousticAnalyzer()
        nlp = NLPPipeline()
        self.aggregator = FeatureAggregator(self.lectureID)
        self.transcript = []
        self.windowTimes = []
        audioInput.open(str(self.audioPath))
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                while (window := audioInput.nextWindow()) is not None:
                    acousticFuture = executor.submit(acoustic.extractFeatures, window)
                    nlpFuture = executor.submit(nlp.process, window)
                    acousticFeatures = acousticFuture.result()
                    nlpResult = nlpFuture.result()
                    self.windowTimes.append({
                        "windowIndex": window.index,
                        "startSec": window.startSec,
                        "endSec": window.endSec,
                    })
                    self.aggregator.addFeatures(FeatureWindow(
                        lectureID=window.lectureID,
                        windowIndex=window.index,
                        features={"elapsedLectureTime": window.startSec},
                    ))
                    self.aggregator.addFeatures(acousticFeatures)
                    self._addNLPResult(nlpResult)
                    print(f"Processed audio window {window.index}", flush=True)
                self._addNLPResult(executor.submit(nlp.flush).result())
        finally:
            audioInput.close()
        return self.aggregator.getFeatures()

    def _addNLPResult(self, result: NLPResult) -> None:
        self.transcript.extend(result.transcript)
        for features in result.features:
            self.aggregator.addFeatures(features)
        if result.boundaries is not None:
            self.aggregator.addBoundaries(result.boundaries)
