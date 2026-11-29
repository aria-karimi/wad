"""Read recorded lecture audio as consecutive AudioWindow objects."""

from math import isfinite

import numpy as np
import parselmouth
import soundfile as sf

from shared.contracts import AudioWindow


class AudioInput:
    def __init__(self, lectureID: str, windowDuration: float = 10.0):
        # The duration must be positive and finite so it can be converted to a sample count.
        if not isfinite(windowDuration) or round(windowDuration * 16000) < 1:
            raise ValueError("Window duration must be positive and correspond to at least one sample.")

        self.lectureID = lectureID
        self.windowDuration = windowDuration
        self.sampleRate = 16000  # Number of samples per second expected by transcription.
        self.filePath = None
        self._file = None  # Keep the open audio file here.
        self._windowSamples = round(windowDuration * self.sampleRate)
        self._position = 0  # Number of 16 kHz audio samples emitted so far.
        self._index = 0

    def open(self, filePath: str) -> None:
        # Close any previously opened file and prepare the new one for reading.
        self.close()
        self._file = sf.SoundFile(filePath)
        self.filePath = filePath
        self._position = 0
        self._index = 0

    def nextWindow(self) -> AudioWindow | None:
        if self._file is None:
            raise RuntimeError("Önce open(filePath) ile ses dosyasını açmalısın.")

        # Calculate the total number of samples the file would contain at 16 kHz.
        totalSamples = round(self._file.frames * self.sampleRate / self._file.samplerate)
        sampleCount = min(self._windowSamples, totalSamples - self._position)
        if sampleCount <= 0:
            return None  # End of file; no next window.

        # Convert the target window's end position to the file's original sample rate.
        # Compute each boundary from the total position to prevent rounding errors from accumulating.
        endFrame = round((self._position + sampleCount) * self._file.samplerate / self.sampleRate)
        endFrame = min(endFrame, self._file.frames)
        frameCount = endFrame - self._file.tell()
        if frameCount < 1:
            raise ValueError("Window duration is too short for this file's sample rate.")

        # Read only this window. Rows represent time instants; columns represent channels.
        channels = self._file.read(frameCount, dtype="float32", always_2d=True)
        samples = channels.mean(axis=1)  # Average the left and right channels to produce mono audio.

        # If needed, use the existing Parselmouth library to resample the audio to 16 kHz.
        if self._file.samplerate != self.sampleRate:
            sound = parselmouth.Sound(samples, sampling_frequency=self._file.samplerate)
            samples = sound.resample(self.sampleRate).values[0].astype(np.float32)

        # Match the target length by correcting a possible one-sample rounding difference.
        if len(samples) < sampleCount:
            samples = np.pad(samples, (0, sampleCount - len(samples)), mode="edge")
        samples = samples[:sampleCount]

        # Identifiers and timestamps allow other components to align this segment.
        window = AudioWindow(
            lectureID=self.lectureID,
            index=self._index,
            startSec=self._position / self.sampleRate,
            endSec=(self._position + sampleCount) / self.sampleRate,
            samples=samples,
            sampleRate=self.sampleRate,
        )
        self._position += sampleCount  # The next call starts where this window ends.
        self._index += 1
        return window  # Return the final window at its actual length if it is shorter.

    def close(self) -> None:
        # Release the file resource held by the operating system when finished.
        if self._file is not None:
            self._file.close()
            self._file = None
