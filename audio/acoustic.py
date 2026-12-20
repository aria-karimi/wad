"""Extract pause, pitch, loudness, HNR, formant, jitter, and duration measurements from an audio window."""

from math import isfinite
from pathlib import Path
import tomllib

import numpy as np
import parselmouth
from parselmouth.praat import call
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
        self.jitterFrameDurationSec = acousticConfig["jitterFrameDurationSec"]
        self.jitterPeriodFloorSec = acousticConfig["jitterPeriodFloorSec"]
        self.jitterPeriodCeilingSec = acousticConfig["jitterPeriodCeilingSec"]
        self.jitterMaxPeriodFactor = acousticConfig["jitterMaxPeriodFactor"]
        self.enabledFeatures = acousticConfig["enabledFeatures"]
        if not 0 <= self.vadThreshold <= 1:
            raise ValueError("vadThreshold must be between 0 and 1.")
        if self.vadMinSilenceDurationMs < 0 or self.vadSpeechPadMs < 0:
            raise ValueError("VAD silence and padding durations must be non-negative.")
        if not isfinite(self.minPraatSegmentDurationSec) or self.minPraatSegmentDurationSec <= 0:
            raise ValueError("minPraatSegmentDurationSec must be positive and finite.")
        if not isfinite(self.jitterFrameDurationSec) or self.jitterFrameDurationSec <= 0:
            raise ValueError("jitterFrameDurationSec must be positive and finite.")
        if not (isfinite(self.jitterPeriodFloorSec) and isfinite(self.jitterPeriodCeilingSec)
                and 0 < self.jitterPeriodFloorSec < self.jitterPeriodCeilingSec):
            raise ValueError("Jitter period limits must be finite, positive, and ordered floor < ceiling.")
        if not isfinite(self.jitterMaxPeriodFactor) or self.jitterMaxPeriodFactor < 1:
            raise ValueError("jitterMaxPeriodFactor must be finite and at least 1.")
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
        hnrValues = []
        formantValues = {1: [], 2: [], 3: []}
        jitterValues = []
        halfJitterFrame = self.jitterFrameDurationSec / 2

        for region in speechRegions:
            # Measure acoustic properties in the audio identified as speech by VAD.
            speech = window.samples[region["start"]:region["end"]]
            if len(speech) / window.sampleRate < self.minPraatSegmentDurationSec:
                continue  # Very short audio segments do not provide reliable Praat measurements.
            sound = parselmouth.Sound(speech, sampling_frequency=window.sampleRate)

            # Get pitch values in Hz. Zero means that pitch could not be measured.
            pitch = sound.to_pitch()
            frequencies = pitch.selected_array["frequency"]
            validPitch = (frequencies > 0) & np.isfinite(frequencies)
            pitchValues.extend(frequencies[validPitch])

            # Reuse the pitch track to locate glottal pulses in voiced audio.
            pulses = call([sound, pitch], "To PointProcess (cc)")
            for time in pitch.xs()[validPitch]:
                start = time - halfJitterFrame
                end = time + halfJitterFrame
                if start < sound.xmin or end > sound.xmax:
                    continue  # Use only complete analysis frames inside this speech region.
                # Local jitter measures changes between consecutive glottal periods.
                jitter = call(
                    pulses, "Get jitter (local)", start, end,
                    self.jitterPeriodFloorSec, self.jitterPeriodCeilingSec,
                    self.jitterMaxPeriodFactor,
                )
                if isfinite(jitter) and jitter >= 0:
                    jitterValues.append(jitter)

            # Get speech intensity values in dB and discard invalid values.
            loudness = sound.to_intensity().values[0]
            loudnessValues.extend(loudness[np.isfinite(loudness)])

            # Get HNR in dB. Praat uses -200 for undefined frames.
            # Keep other finite values, including valid zero and negative HNR.
            hnr = sound.to_harmonicity_cc().values[0]
            hnrValues.extend(hnr[np.isfinite(hnr) & (hnr != -200.0)])

            # Run Burg analysis once per speech region and collect F1, F2, and F3 in Hz.
            formants = sound.to_formant_burg()
            for time in formants.xs():
                for number, values in formantValues.items():
                    value = formants.get_value_at_time(number, time)
                    if isfinite(value) and value > 0:
                        values.append(value)

        # Standard deviation measures how much the values change throughout the window.
        # Use None when no measurement is available to distinguish missing values from zero.
        pitchVariation = None
        loudnessVariation = None
        if pitchValues:
            pitchVariation = float(np.std(pitchValues))
        if loudnessValues:
            loudnessVariation = float(np.std(loudnessValues))

        # Average all valid HNR frames in this window, across its speech regions.
        hnrMean = float(np.mean(hnrValues)) if hnrValues else None
        # Average each formant across all valid frames; keep missing measurements as None.
        formantMeans = {
            number: float(np.mean(values)) if values else None
            for number, values in formantValues.items()
        }
        # Normalize local-jitter variability by its mean, as in the paper's summary statistic.
        # Require at least two valid frames; all-zero jitter has zero variability.
        jitterVariation = None
        if len(jitterValues) >= 2:
            jitterMean = float(np.mean(jitterValues))
            jitterVariation = float(np.std(jitterValues) / jitterMean) if jitterMean > 0 else 0.0

        # Pass the results to FeatureAggregator using the same lecture and window identifiers.
        # speakingPace and nonSpeechFraction are already calculated by linguistic analysis.
        features = {
            "pauseCount": pauseCount,
            "averagePauseDuration": averagePauseDuration,
            "pitchVariation": pitchVariation,
            "loudnessVariation": loudnessVariation,
            "windowLength": float(window.endSec - window.startSec),
            "hnrMean": hnrMean,
            "formant1Mean": formantMeans[1],
            "formant2Mean": formantMeans[2],
            "formant3Mean": formantMeans[3],
            "jitterVariation": jitterVariation,
        }
        return FeatureWindow(
            lectureID=window.lectureID,
            windowIndex=window.index,
            features={name: features[name] for name in self.enabledFeatures},
        )
