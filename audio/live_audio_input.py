"""Capture microphone audio as consecutive AudioWindow objects."""

from math import isfinite
from queue import Empty, SimpleQueue

import numpy as np
import sounddevice as sd

from audio.audio_input import config
from shared.contracts import AudioWindow


class LiveAudioInput:
    def __init__(self, lectureID: str):
        self.lectureID = lectureID
        self.sampleRate = config["sampleRate"]
        self.windowDuration = config["windowDurationSec"]
        if type(self.sampleRate) is not int or self.sampleRate <= 0:
            raise ValueError("sampleRate must be a positive integer.")
        if not isfinite(self.windowDuration) or round(self.windowDuration * self.sampleRate) < 1:
            raise ValueError("Window duration must be positive and correspond to at least one sample.")
        self._windowSamples = round(self.windowDuration * self.sampleRate)
        self._inputLatency = config["liveInputLatencySec"]
        if not isfinite(self._inputLatency) or self._inputLatency <= 0:
            raise ValueError("liveInputLatencySec must be positive and finite.")
        bufferDuration = config["liveBufferDurationSec"]
        if not isfinite(bufferDuration) or round(bufferDuration * self.sampleRate) < 1:
            raise ValueError("liveBufferDurationSec must be finite and cover at least one sample.")
        self._bufferLimit = self._windowSamples + round(bufferDuration * self.sampleRate)
        self._stream = None

    def open(self, device: int | str | None = None) -> None:
        """Start a new session on the selected microphone or the system default."""
        self.close()
        self._blocks = SimpleQueue()
        self._remainder = np.empty(0, dtype=np.float32)
        self._received = 0
        self._position = 0
        self._index = 0
        self.windowInputOverflows = 0
        self._ended = False
        self._stopped = False
        self._error = None

        # PortAudio captures the next block while the caller analyzes the previous window.
        self._stream = sd.InputStream(
            device=device, samplerate=self.sampleRate, channels=1, dtype="float32",
            blocksize=0, latency=self._inputLatency, callback=self._capture,
        )
        try:
            self._stream.start()
        except Exception:
            self.close()
            raise

    def _capture(self, data, frames, time, status):
        if self._received + frames - self._position > self._bufferLimit:
            self._error = "Live audio buffer full: analysis could not keep up with the microphone."
            raise sd.CallbackAbort
        # Copy the mono samples before the microphone reuses its input buffer.
        # With blocksize=0, any lost samples precede this valid block.
        # Send the flag to the reader so the callback never waits for terminal I/O.
        self._blocks.put((data[:, 0].copy(), status.input_overflow))
        self._received += frames

    def nextWindow(self) -> AudioWindow | None:
        """Wait for one complete window or the remaining audio after stop()."""
        if self._stream is None:
            raise RuntimeError("Call open() before reading a live audio window.")
        if self._ended:
            return None

        # A microphone block may straddle the boundary between two windows.
        blocks = [self._remainder]
        count = len(self._remainder)
        overflows = 0
        while count < self._windowSamples:
            try:
                # A timeout lets us detect a disconnected microphone while waiting.
                block = self._blocks.get(timeout=0.2)
            except Empty:
                if self._error:
                    raise RuntimeError(self._error)
                if not self._stopped and not self._stream.active and self._blocks.empty():
                    raise RuntimeError("The microphone stopped unexpectedly.")
                continue
            if block is None:
                self._ended = True
                if self._error:
                    raise RuntimeError(self._error)
                break
            data, overflow = block
            if overflow:
                overflows += 1
            blocks.append(data)
            count += len(data)

        if count == 0:
            return None
        samples = np.concatenate(blocks)
        self._remainder = samples[self._windowSamples:].copy()
        samples = samples[:self._windowSamples]

        # PortAudio reports a gap without its length. Timestamps count captured samples only.
        self.windowInputOverflows = overflows
        window = AudioWindow(
            lectureID=self.lectureID,
            index=self._index,
            startSec=self._position / self.sampleRate,
            endSec=(self._position + len(samples)) / self.sampleRate,
            samples=samples,
            sampleRate=self.sampleRate,
        )
        self._position += len(samples)
        self._index += 1
        return window

    def stop(self) -> None:
        """Stop capturing and let nextWindow() drain the queued audio."""
        if self._stream is not None and not self._stopped:
            self._stopped = True
            try:
                if self._stream.active:
                    self._stream.stop()
            except sd.PortAudioError as error:
                self._error = f"Could not stop the microphone: {error}"
                raise
            finally:
                # Wake the reader even if the device failed while stopping.
                self._blocks.put(None)

    def close(self) -> None:
        """Release the microphone when the session ends or analysis fails."""
        if self._stream is not None:
            self._stream.close()
            self._stream = None
