"""Extract pause, pitch, and loudness measurements from an audio window."""

from math import isfinite
from pathlib import Path
import tomllib

import numpy as np
import parselmouth
from silero_vad import get_speech_timestamps, load_silero_vad

from shared.contracts import AudioWindow, FeatureWindow


configPath = Path(__file__).with_name("config.toml")
with configPath.open("rb") as file:
    config = tomllib.load(file)


class AcousticAnalyzer:
    def __init__(self):
        acousticConfig = config["acoustic"]
        self.sampleRate = config["audioInput"]["sampleRate"]
        self.vadThreshold = acousticConfig["vadThreshold"]
        self.vadMinSilenceDurationMs = acousticConfig["vadMinSilenceDurationMs"]
        self.vadSpeechPadMs = acousticConfig["vadSpeechPadMs"]
        self.minPraatSegmentDurationSec = acousticConfig["minPraatSegmentDurationSec"]
        self.enabledFeatures = acousticConfig["enabledFeatures"]
        if not 0 <= self.vadThreshold <= 1:
            raise ValueError("vadThreshold must be between 0 and 1.")
        if self.vadMinSilenceDurationMs < 0 or self.vadSpeechPadMs < 0:
            raise ValueError("VAD silence and padding durations must be non-negative.")
        if not isfinite(self.minPraatSegmentDurationSec) or self.minPraatSegmentDurationSec <= 0:
            raise ValueError("minPraatSegmentDurationSec must be positive and finite.")
        # Load the pretrained VAD model once and reuse it for all windows.
        self.vadModel = load_silero_vad(onnx=True)

    def extractFeatures(self, window: AudioWindow) -> FeatureWindow:
        # Use the mono audio produced at AudioInput's configured sample rate.
        if window.sampleRate != self.sampleRate or window.samples.ndim != 1:
            raise ValueError(f"Audio must be mono and sampled at {self.sampleRate} Hz.")
        if window.samples.size == 0 or not np.isfinite(window.samples).all():
            raise ValueError("The audio window is empty or contains invalid samples.")

        # VAD returns the start and end sample indices of speech regions.
        # Apply the configured speech threshold, silence gap, and boundary padding.
        speechRegions = get_speech_timestamps(
            window.samples,
            self.vadModel,
            sampling_rate=window.sampleRate,
            threshold=self.vadThreshold,
            min_silence_duration_ms=self.vadMinSilenceDurationMs,
            speech_pad_ms=self.vadSpeechPadMs,
        )

        # Count only gaps between two speech regions within this window.
        # Do not count silence at the start or end of the window as a pause.
        pauseCount = float(max(0, len(speechRegions) - 1))
        # Average the same internal gaps in seconds; no pauses means no duration to measure.
        pauseDurations = [
            (nextRegion["start"] - region["end"]) / window.sampleRate
            for region, nextRegion in zip(speechRegions, speechRegions[1:])
        ]
        averagePauseDuration = float(np.mean(pauseDurations)) if pauseDurations else None
        pitchValues = []
        loudnessValues = []

        for region in speechRegions:
            # Measure pitch and intensity in the audio identified as speech by VAD.
            speech = window.samples[region["start"]:region["end"]]
            if len(speech) / window.sampleRate < self.minPraatSegmentDurationSec:
                continue  # Very short audio segments do not provide reliable Praat measurements.
            sound = parselmouth.Sound(speech, sampling_frequency=window.sampleRate)

            # Get pitch values in Hz. Zero means that pitch could not be measured.
            pitch = sound.to_pitch().selected_array["frequency"]
            pitch = pitch[(pitch > 0) & np.isfinite(pitch)]
            pitchValues.extend(pitch)

            # Get speech intensity values in dB and discard invalid values.
            loudness = sound.to_intensity().values[0]
            loudnessValues.extend(loudness[np.isfinite(loudness)])

        # Standard deviation measures how much the values change throughout the window.
        # Use None when no measurement is available to distinguish missing values from zero.
        pitchVariation = None
        loudnessVariation = None
        if pitchValues:
            pitchVariation = float(np.std(pitchValues))
        if loudnessValues:
            loudnessVariation = float(np.std(loudnessValues))

        # Pass the results to FeatureAggregator using the same lecture and window identifiers.
        # speakingPace and nonSpeechFraction are already calculated by linguistic analysis.
        features = {
            "pauseCount": pauseCount,
            "averagePauseDuration": averagePauseDuration,
            "pitchVariation": pitchVariation,
            "loudnessVariation": loudnessVariation,
            "windowLength": float(window.endSec - window.startSec),
        }
        return FeatureWindow(
            lectureID=window.lectureID,
            windowIndex=window.index,
            features={name: features[name] for name in self.enabledFeatures},
        )
