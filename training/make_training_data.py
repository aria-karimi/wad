"""
Turn the recorded sessions into feature tables for training.

For every finished prompted session in <recordingsDir>/<sessionId>/:
    1. make_prompt_times writes the prompt-to-prompt window lengths next to the audio
    2. LectureAnalyzer ("promtedTimes" mode) cuts the audio at those windows and computes their features
    3. a check that every feature row is the window we asked for (window i ends at prompt boundary i)
    4. labels.py adds each window's label (empty when the window has no usable rating)
    5. the table is saved to <outputDir>/<sessionId>.csv

The CSV keeps every window, including AudioInput's extra final one; training uses only
rows with a label. A problem in one session is printed and the batch continues.
Feature extraction runs Whisper, so it is slow: existing CSVs are skipped unless --overwrite.
It stops at the start if Whisper can't use the GPU (use --allow-cpu to run on the CPU anyway).

Run from the repo root:
    python -m training.make_training_data
    python -m training.make_training_data <sessionId>... --overwrite
    python -m training.make_training_data --recordings /content/drive/MyDrive/recordings --output out --min-window 8
Defaults are in training/config.toml.
"""

from shared.cudaRuntime import prepareCudaRuntime

# Needed before the imports, so Whisper finds the CUDA libraries (same as run.py).
if __name__ == "__main__":
    prepareCudaRuntime()

import argparse
import sys
import tomllib
import traceback
from pathlib import Path

from lectureAnalyzer import LectureAnalyzer
from training.labels import windowLabels
from training.make_prompt_times import writePromptTimes
from training.sessions import (MIN_WINDOW_SEC, OUTPUT_DIR, RECORDINGS, SessionError, findAudio,
                               isFinishedPrompted, readSession, sessionFolders)

MAX_EDGE_ERROR_SEC = 0.01   # a feature window may end at most this far from its prompt boundary
NLP_CONFIG = Path(__file__).resolve().parents[1] / "nlp" / "config.toml"


def checkGpu(allowCpu: bool) -> None:
    """Make sure Whisper will run on the GPU, instead of silently taking hours on the CPU."""
    import ctranslate2   # Whisper's engine (faster-whisper)
    import torch         # used by the topic segmentation and semantic models

    with NLP_CONFIG.open("rb") as file:
        whisperDevice = tomllib.load(file)["transcription"]["device"]
    gpus = ctranslate2.get_cuda_device_count()
    print(f"GPU check: Whisper device = {whisperDevice!r}, CUDA GPUs for Whisper: {gpus}, "
          f"torch sees a GPU: {torch.cuda.is_available()}", flush=True)

    problem = None
    if gpus == 0:
        problem = "Whisper can't find a CUDA GPU (check the GPU setup: pip install -r requirements-gpu.txt)"
    elif whisperDevice == "cpu":
        problem = 'nlp/config.toml has device = "cpu" for transcription; set it to "cuda"'
    if problem and not allowCpu:
        raise SystemExit(f"Stopped: {problem}. Use --allow-cpu to run on the CPU anyway.")
    if problem:
        print(f"Warning: {problem}. Running on the CPU, this will be slow.", flush=True)
    if not torch.cuda.is_available():
        print("Note: torch has no GPU, so topic segmentation and sentence embeddings run on the CPU "
              "(slower, but the results are the same).", flush=True)


def checkWindows(windowTimes: list[dict], boundaries: list[float]) -> float:
    """
    Make sure the feature rows are the windows we asked for: window i must end at boundary i,
    plus at most one extra final window. Returns the largest difference in seconds.
    """
    ends = [w["endSec"] for w in sorted(windowTimes, key=lambda w: w["windowIndex"])]
    if not len(boundaries) <= len(ends) <= len(boundaries) + 1:
        raise SessionError(f"expected {len(boundaries)} or {len(boundaries) + 1} windows, got {len(ends)}")
    worst = max(abs(end - boundary) for end, boundary in zip(ends, boundaries))
    if worst > MAX_EDGE_ERROR_SEC:
        raise SessionError(f"a window ends {worst:.3f} s away from its prompt boundary")
    return worst


def makeSessionData(folder: Path, outputDir: Path, minWindowSec: float, overwrite: bool) -> str:
    """Process one session. Returns what happened, or raises SessionError."""
    if not isFinishedPrompted(readSession(folder)):
        return "skipped (not a finished prompted session)"
    outputPath = outputDir / f"{folder.name}.csv"
    if outputPath.exists() and not overwrite:
        return "skipped (CSV already exists, use --overwrite to make it again)"

    audioPath = findAudio(folder)
    boundaries = writePromptTimes(folder, minWindowSec)                       # 1
    print(f"{folder.name}: {len(boundaries)} prompt windows, extracting features...", flush=True)

    analyzer = LectureAnalyzer(audioPath, folder.name, "promtedTimes")         # 2
    features = analyzer.extractFeatures()

    worst = checkWindows(analyzer.windowTimes, boundaries)                     # 3
    features = features.merge(windowLabels(folder, boundaries), on="windowIndex", how="left")   # 4

    temporary = outputPath.with_suffix(".tmp")                                 # 5
    features.to_csv(temporary, index=False)
    temporary.replace(outputPath)   # an interrupted run never leaves a half-written CSV behind
    labeled = int(features["label"].notna().sum())
    return (f"saved {outputPath} ({len(features)} windows, {labeled} labeled; "
            f"window edges at most {worst * 1000:.2f} ms from the prompts)")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sessionIds", nargs="*", help="sessions to process (default: all)")
    parser.add_argument("--recordings", type=Path, default=RECORDINGS, help="folder with the session folders")
    parser.add_argument("--output", type=Path, default=OUTPUT_DIR, help="folder for the feature CSVs")
    parser.add_argument("--min-window", type=float, default=MIN_WINDOW_SEC, help="shortest window in seconds")
    parser.add_argument("--overwrite", action="store_true", help="make CSVs again even if they exist")
    parser.add_argument("--allow-cpu", action="store_true", help="run even if Whisper can't use the GPU")
    args = parser.parse_args()

    folders = sessionFolders(args.recordings, args.sessionIds)
    if not folders:
        print(f"No sessions found in {args.recordings}")
        return
    checkGpu(args.allow_cpu)
    args.output.mkdir(parents=True, exist_ok=True)

    failed = []
    for folder in folders:
        try:
            print(f"{folder.name}: {makeSessionData(folder, args.output, args.min_window, args.overwrite)}", flush=True)
        except SessionError as error:
            failed.append(folder.name)
            print(f"{folder.name}: FAILED ({error})", flush=True)
        except Exception:
            # an unexpected error in one session must not stop the others
            failed.append(folder.name)
            print(f"{folder.name}: FAILED with an unexpected error:", flush=True)
            traceback.print_exc()

    print(f"\nDone: {len(folders) - len(failed)} of {len(folders)} sessions OK."
          + (f" Failed: {', '.join(failed)}" if failed else ""))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
