"""Run in VS Code to test live microphone windows and acoustic features."""

from pathlib import Path
import sys
from threading import Thread
from uuid import uuid4

import sounddevice as sd

if __package__ in (None, ""):
    # Allow VS Code's Run Python File button to find the project packages.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from audio.acoustic import AcousticAnalyzer
from audio.live_audio_input import LiveAudioInput


def waitForStop(audioInput: LiveAudioInput) -> None:
    # Keep the stop control available while nextWindow() waits for microphone data.
    sys.stdin.readline()
    audioInput.stop()


if __name__ == "__main__":
    print("Loading the acoustic analyzer...", flush=True)
    analyzer = AcousticAnalyzer()
    audioInput = LiveAudioInput(lectureID=uuid4().hex)
    try:
        microphone = sd.query_devices(kind="input")["name"]
        print(f"Microphone: {microphone} | Window duration: {audioInput.windowDuration:g} seconds")
        input("Press Enter to start the microphone. ")
        audioInput.open()
        print("Listening... Press Enter to stop and analyze the remaining audio.", flush=True)
        Thread(target=waitForStop, args=(audioInput,), daemon=True).start()

        while (window := audioInput.nextWindow()) is not None:
            print(f"Window {window.index}: {window.startSec:.2f}-{window.endSec:.2f} seconds", flush=True)
            if audioInput.windowInputOverflows:
                print(
                    f"Warning: {audioInput.windowInputOverflows} microphone overflow(s). "
                    "Some audio was lost. Analysis continues using the captured samples.",
                    flush=True,
                )
            print(analyzer.extractFeatures(window), flush=True)
        print("Live session finished.")
    except sd.PortAudioError as error:
        raise SystemExit(f"Check the selected microphone and microphone permissions. {error}") from error
    finally:
        audioInput.close()
