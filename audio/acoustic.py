"""Extract pause, pitch, and loudness measurements from an audio window."""

import numpy as np
import parselmouth
from silero_vad import get_speech_timestamps, load_silero_vad

from shared.contracts import AudioWindow, FeatureWindow


class AcousticAnalyzer:
    def __init__(self):
        # Load the pretrained VAD model once and reuse it for all windows.
        self.vadModel = load_silero_vad()

    def extractFeatures(self, window: AudioWindow) -> FeatureWindow:
        # Use the mono, 16 kHz audio produced by AudioInput.
        if window.sampleRate != 16000 or window.samples.ndim != 1:
            raise ValueError("Audio must be mono and sampled at 16000 Hz.")
        if window.samples.size == 0 or not np.isfinite(window.samples).all():
            raise ValueError("The audio window is empty or contains invalid samples.")

        # VAD returns the start and end sample indices of speech regions.
        # Separate speech regions with at least 500 ms of silence; do not pad their boundaries.
        speechRegions = get_speech_timestamps(
            window.samples,
            self.vadModel,
            sampling_rate=window.sampleRate,
            min_silence_duration_ms=500,
            speech_pad_ms=0,
        )

        # Count only gaps between two speech regions within this window.
        # Do not count silence at the start or end of the window as a pause.
        pauseCount = float(max(0, len(speechRegions) - 1))
        pitchValues = []
        loudnessValues = []

        for region in speechRegions:
            # Measure pitch and intensity in the audio identified as speech by VAD.
            speech = window.samples[region["start"]:region["end"]]
            if len(speech) / window.sampleRate < 0.064:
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
        return FeatureWindow(
            lectureID=window.lectureID,
            windowIndex=window.index,
            features={
                "pauseCount": pauseCount,
                "pitchVariation": pitchVariation,
                "loudnessVariation": loudnessVariation,
            },
        )
