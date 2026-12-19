"""Extract lecture features and transcripts from completed recordings."""

import argparse
import json
import subprocess
import tomllib
from bisect import bisect_right
from dataclasses import asdict
from pathlib import Path
import pandas as pd
import soundfile as sf

configPath = Path(__file__).with_name("config.toml")
with configPath.open("rb") as file:
    settings = tomllib.load(file)
    paths = settings["paths"]
    config = settings["analysis"]


def findAudio(folder: Path) -> Path | None:
    extensions = {".wav", ".webm", ".m4a", ".mp4", ".ogg", ".aac", ".audio"}
    for name in ("audio", folder.name):
        for path in folder.glob(f"{name}.*"):
            if path.suffix.lower() in extensions:
                return path


def extract(audioPath: Path, lectureID: str, output: Path):
    from lectureAnalyzer import LectureAnalyzer

    output.mkdir(parents=True, exist_ok=True)
    # AudioInput handles channel mixing and resampling for files SoundFile can read.
    try:
        sf.info(audioPath)
    except sf.LibsndfileError:
        converted = output / "audio.wav"
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-y", "-i", str(audioPath),
            "-vn", "-c:a", "pcm_f32le", str(converted)
        ], check=True)
        audioPath = converted

    analyzer = LectureAnalyzer(audioPath, lectureID)
    features = analyzer.extractFeatures()   # window size comes from audio/config.toml
    windows = pd.DataFrame(analyzer.windowTimes)

    # NLP assigns text by midpoint. A segment or sentence can end after its window.
    ends = windows["endSec"].tolist()
    contentEnds = ends.copy()
    for segment in analyzer.transcript + getattr(analyzer, "sentences", []):
        index = bisect_right(ends, (segment.startSec + segment.endSec) / 2)
        if index < len(ends):
            contentEnds[index] = max(contentEnds[index], segment.endSec)
    windows["contentEndSec"] = contentEnds
    features = windows.merge(features, on="windowIndex", validate="one_to_one")

    transcript = [asdict(segment) for segment in analyzer.transcript]
    with (output / "transcript.tmp").open("w", encoding="utf-8") as file:
        json.dump(transcript, file, ensure_ascii=False, indent=2)
    features.to_csv(output / "features.tmp", index=False)
    (output / "transcript.tmp").replace(output / "transcript.json")
    (output / "features.tmp").replace(output / "features.csv")
    print(f"Saved {lectureID} ({len(features)} windows, {len(transcript)} segments)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lectureIDs", nargs="*", help="Session IDs to extract (default: all)")
    parser.add_argument("--force", action="store_true", help="Repeat completed extractions")
    args = parser.parse_args()

    recordings = Path(paths["recordings"])
    extracted = Path(paths["output"]) / f"{config['windowDurationSec']:g}s" / "extracted"
    folders = {path.parent.name: path.parent for path in recordings.glob("*/session.json")}
    unknown = set(args.lectureIDs) - folders.keys()
    if unknown:
        parser.error(f"Unknown lecture IDs: {', '.join(sorted(unknown))}")
    if not folders:
        parser.error(f"No sessions found in {recordings}")

    for lectureID in args.lectureIDs or sorted(folders):
        folder = folders[lectureID]
        output = extracted / lectureID
        if not args.force and (output / "features.csv").is_file() and (output / "transcript.json").is_file():
            print(f"Skipping {lectureID}, already extracted")
            continue
        with (folder / "session.json").open() as file:
            session = json.load(file)
        if session["mode"] != "prompted":
            print(f"Skipping {lectureID} ({session['mode']})")
            continue
        audioPath = findAudio(folder)
        if session["state"] != "finished" or audioPath is None:
            print(f"Skipping {lectureID}, no finished recording")
            continue
        extract(audioPath, lectureID, output)


if __name__ == "__main__":
    main()
