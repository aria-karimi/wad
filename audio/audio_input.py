"""Read recorded lecture audio as consecutive AudioWindow objects."""

from math import isfinite
from pathlib import Path
import tomllib

import numpy as np
import parselmouth
import soundfile as sf

from shared.contracts import AudioWindow


configPath = Path(__file__).with_name("config.toml")
with configPath.open("rb") as file:
    config = tomllib.load(file)["audioInput"]


class AudioInput:
    def __init__(self, lectureID: str, mod: str = config["mode"]):
        # Always read processing settings from the required configuration.
        windowDuration = config["windowDurationSec"]
        sampleRate = config["sampleRate"]
        if mod not in ("default", "promtedTimes"):
            raise ValueError("mod must be 'default' or 'promtedTimes'.")
        if type(sampleRate) is not int or sampleRate <= 0:
            raise ValueError("sampleRate must be a positive integer.")
        # The duration must be positive and finite so it can be converted to a sample count.
        if not isfinite(windowDuration) or round(windowDuration * sampleRate) < 1:
            raise ValueError("Window duration must be positive and correspond to at least one sample.")

        self.lectureID = lectureID
        self.mod = mod
        self.windowDuration = windowDuration
        self.sampleRate = sampleRate  # Target number of samples per second from the configuration.
        self.filePath = None
        self._file = None  # Keep the open audio file here.
        self._windowSamples = round(windowDuration * self.sampleRate)
        self._windowDurations = []  # Per-window durations read from this recording's TXT file.
        self._position = 0  # Number of output audio samples emitted so far.
        self._index = 0

    def open(self, filePath: str) -> None:
        # Close any previously opened file and prepare the new one for reading.
        self.close()
        windowDurations = []
        if self.mod == "promtedTimes":
            # Match lecture.wav with lecture.txt in the same folder.
            timesPath = Path(filePath).with_suffix(".txt")
            for lineNumber, line in enumerate(timesPath.read_text(encoding="utf-8-sig").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    duration = float(line)
                except ValueError as error:
                    raise ValueError(
                        f"{timesPath.name}, line {lineNumber}: use a duration in seconds, such as 12.5."
                    ) from error
                durationSamples = duration * self.sampleRate
                if not isfinite(durationSamples) or round(durationSamples) < 1:
                    raise ValueError(
                        f"{timesPath.name}, line {lineNumber}: duration must be positive, finite, "
                        "and contain at least one sample."
                    )
                windowDurations.append(duration)

        self._file = sf.SoundFile(filePath)
        self.filePath = filePath
        self._windowDurations = windowDurations
        self._position = 0
        self._index = 0

    def nextWindow(self) -> AudioWindow | None:
        if self._file is None:
            raise RuntimeError("Call open(filePath) before reading an audio window.")

        # Calculate the total sample count at the configured target sample rate.
        totalSamples = round(self._file.frames * self.sampleRate / self._file.samplerate)
        remainingSamples = totalSamples - self._position
        sampleCount = self._windowSamples
        if self.mod == "promtedTimes":
            # Once the TXT ends, emit all remaining audio as one final window.
            sampleCount = (
                round(self._windowDurations[self._index] * self.sampleRate)
                if self._index < len(self._windowDurations) else remainingSamples
            )
        sampleCount = min(sampleCount, remainingSamples)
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

        # If needed, use Parselmouth to resample the audio to the configured target rate.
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
