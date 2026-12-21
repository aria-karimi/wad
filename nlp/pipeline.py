from dataclasses import dataclass
from math import inf
from nlp.linguistic import LinguisticAnalyzer
from nlp.semantic import SemanticAnalyzer
from nlp.topicSegmentation import TopicSegmenter
from nlp.transcription import Transcriber
from shared.contracts import AudioWindow, FeatureWindow, TopicBoundary, TranscriptSegment

@dataclass
class NLPResult:
    transcript: list[TranscriptSegment]
    features: list[FeatureWindow]
    boundaries: list[TopicBoundary] | None

class NLPPipeline:
    def __init__(self):
        self.transcriber = Transcriber()
        self.linguistic = LinguisticAnalyzer()
        self.semantic = SemanticAnalyzer()
        self.topicSegmenter = TopicSegmenter()
        self.windows: list[AudioWindow] = []
        self.nextWindow = 0
        self.nextSentence = 0

    def process(self, window: AudioWindow) -> NLPResult:
        self.windows.append(window)
        return self._collect(self.transcriber.process(window), final=False)

    def flush(self) -> NLPResult:
        return self._collect(self.transcriber.flush(), final=True)

    def _collect(
        self, segments: list[TranscriptSegment], *, final: bool
    ) -> NLPResult:
        for segment in segments:
            self.linguistic.accumulateTranscript(segment)
            self.semantic.accumulateTranscript(segment)
        if final:
            self.linguistic.flush()
        newSentences = self.linguistic.sentences[self.nextSentence:]
        for sentence in newSentences:
            self.topicSegmenter.accumulateSentence(sentence)
        self.nextSentence += len(newSentences)
        boundaries = None
        if newSentences or final:
            boundaries = self.topicSegmenter.extractBoundaries(self.windows, final=final)
        readyUntil = inf
        if not final:
            pendingSentenceStart = min(
                (segment.startSec for _, _, segment in self.linguistic.pendingSegments),
                default=inf,
            )
            # Future transcript or an unfinished sentence can still affect later windows.
            readyUntil = min(self.transcriber.bufferStartSec, pendingSentenceStart)
        features = []
        while self.nextWindow < len(self.windows):
            window = self.windows[self.nextWindow]
            if window.endSec > readyUntil:
                break
            features.append(self.linguistic.extractFeatures(window))
            features.append(self.semantic.extractFeatures(window))
            self.nextWindow += 1
        return NLPResult(segments, features, boundaries)
