from pathlib import Path
from audio.audio_input import AudioInput
from audio.acoustic import AcousticAnalyzer
from nlp.transcription import Transcriber
from nlp.linguistic import LinguisticAnalyzer
from nlp.semantic import SemanticAnalyzer
from aggregation.aggregation import FeatureAggregator
from shared.contracts import FeatureWindow
from nlp.topicSegmentation import TopicSegmenter

class LectureAnalyzer:
    def __init__(self, audioPath: str | Path, lectureID: str, mod: str = "default"):
        self.audioPath = Path(audioPath)
        self.lectureID = lectureID
        self.mod = mod      # "default": fixed 10 s windows (prediction); "promtedTimes": audio.txt (training)
    def extractFeatures(self):
        print("Initializing analyzers...", flush=True)
        audioInput = AudioInput(self.lectureID,self.mod)
        acoustic = AcousticAnalyzer()
        transcriber = Transcriber()
        linguistic = LinguisticAnalyzer()
        semantic = SemanticAnalyzer()
        topicSegmenter = TopicSegmenter()
        self.aggregator = FeatureAggregator(self.lectureID)
        self.transcript = []
        self.windowTimes = []
        windows = []
        # Audio input, acoustic analysis and transcription
        audioInput.open(str(self.audioPath))
        try:
            while (window := audioInput.nextWindow()) is not None:
                windows.append(window)
                self.aggregator.addFeatures(
                    FeatureWindow(
                        lectureID=window.lectureID,
                        windowIndex=window.index,
                        features={"elapsedLectureTime": window.startSec},
                    )
                )
                self.windowTimes.append({
                    "windowIndex": window.index,
                    "startSec": window.startSec,
                    "endSec": window.endSec,
                })
                self.aggregator.addFeatures(
                    acoustic.extractFeatures(window)
                )
                self.transcript.extend(transcriber.process(window))
                print(f"Processed audio window {window.index}", flush=True)
        finally:
            audioInput.close()

        self.transcript.extend(transcriber.flush())
        for segment in self.transcript:
            linguistic.accumulateTranscript(segment)
            semantic.accumulateTranscript(segment)
        linguistic.flush()
        for sentence in linguistic.sentences:
            topicSegmenter.accumulateSentence(sentence)
        self.aggregator.addBoundaries(
            topicSegmenter.extractBoundaries(windows, final=True)
        )
        for window in windows:
            self.aggregator.addFeatures(
                linguistic.extractFeatures(window)
            )
            self.aggregator.addFeatures(
                semantic.extractFeatures(window)
            )
        return self.aggregator.getFeatures()