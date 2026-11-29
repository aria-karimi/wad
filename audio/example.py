"""Can be run directly in VS Code; uses wad/test.wav by default."""

import argparse
from pathlib import Path
import sys
from uuid import uuid4

# The parent of this file's folder is wad, which contains the audio and shared packages.
projectFolder = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    # Allow Python to find the project packages when started with the normal Run button.
    sys.path.insert(0, str(projectFolder))

from audio.audio_input import AudioInput
from audio.acoustic import AcousticAnalyzer


if __name__ == "__main__":
    # Use the supplied file path, or wad/test.wav when started with the normal Run button.
    parser = argparse.ArgumentParser(description="Divide lecture audio into windows and display acoustic features.")
    parser.add_argument(
        "filePath", nargs="?", default=str(projectFolder / "test.wav"),
        help="Path to the audio file; defaults to wad/test.wav.",
    )
    args = parser.parse_args()

    # Create a separate identifier for each lecture and use 10-second windows.
    audioInput = AudioInput(lectureID=uuid4().hex, windowDuration=10.0)
    audioInput.open(args.filePath)
    try:
        analyzer = AcousticAnalyzer()
        window = audioInput.nextWindow()
        while window is not None:
            # Display the window timestamps, then the three measurements extracted from that window.
            print(f"Pencere {window.index}: {window.startSec:.2f}–{window.endSec:.2f} saniye")
            print(analyzer.extractFeatures(window))
            window = audioInput.nextWindow()
    finally:
        # Close the file even if reading or analysis raises an error.
        audioInput.close()
