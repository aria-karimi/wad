import csv
import json
import logging
import re
from pathlib import Path

logger = logging.getLogger("wad.collection")
dataNames = ("session.json", "reports.csv", "prompts.csv", "connections.csv")
audioExtensions = ("wav", "webm", "m4a", "mp4", "ogg", "aac", "audio")

def recordingFiles(root: Path, sessionId: str, retained: bool):
    directory = root / sessionId
    if not re.fullmatch(r"[A-Za-z0-9_-]+", sessionId) or directory.is_symlink() or not directory.is_dir():
        return None
    files = {path.name: path for path in directory.iterdir() if not path.is_symlink() and path.is_file()}
    if "session.json" not in files:
        return None
    try:
        metadata = json.loads(files["session.json"].read_text(encoding="utf-8"))
    except ValueError:
        logger.warning("Unreadable session metadata for %s.", sessionId)
        return None
    if not isinstance(metadata, dict) or metadata.get("sessionId") != sessionId or metadata.get("state") == "waiting":
        return None
    data = [files[name] for name in dataNames if name in files]
    audio = [path for path in files.values() if path.stem in ("audio", sessionId)
             and path.suffix[1:] in audioExtensions and path.stat().st_size]
    # A retained session can still append to or rename audio.partial.
    if not retained and not audio and "audio.partial" in files:
        audio.append(files["audio.partial"])
    return metadata, data, audio

def listRecordings(root: Path, retained: set):
    recordings = []
    for directory in sorted(root.glob("*/"), reverse=True):
        sessionId = directory.name
        try:
            recording = recordingFiles(root, sessionId, sessionId in retained)
            if not recording:
                continue
            metadata, data, audio = recording
            names = {path.name for path in data}
            reports = None
            reporters = set()
            if "reports.csv" in names:
                with (directory / "reports.csv").open(newline="", encoding="utf-8") as file:
                    reports = 0
                    for row in csv.DictReader(file):
                        reports += 1
                        if row.get("participantId"):
                            reporters.add(row["participantId"])
            finished = metadata.get("state") == "finished"
            interrupted = metadata.get("recordingOutcome") == "interrupted"
            partial = bool(audio and audio[0].name == "audio.partial")
            stats = metadata.get("participantStats")
            required = {"reports.csv"}
            if isinstance(stats, dict):
                required.add("connections.csv")
                if metadata.get("mode") == "prompted":
                    required.add("prompts.csv")
            if not finished:
                status = "Recording in progress"
            elif interrupted:
                status = "Interrupted"
            elif not audio or partial or not required.issubset(names):
                status = "Incomplete"
            else:
                status = "Complete"
            recordings.append({
                "sessionId": sessionId, "owner": metadata.get("owner"), "lecturerID": metadata.get("lecturerID"),
                "durationMs": metadata.get("audioEndRelativeMs"), "reports": reports,
                "registered": stats.get("registered") if isinstance(stats, dict) else None,
                "reporters": len(reporters) if reports is not None else None,
                "status": status, "finished": finished, "partial": partial,
                "uploadPending": finished and not audio and sessionId in retained,
                "audioBytes": sum(path.stat().st_size for path in audio)
            })
        except (OSError, ValueError, csv.Error):
            logger.exception("Could not read recording %s.", sessionId)
    return recordings
