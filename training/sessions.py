"""
Reading recorded sessions, shared by make_prompt_times, labels and make_training_data.

Anything wrong with one session raises SessionError, so a batch can print it
and continue with the next session instead of stopping.
"""

import json
import math
import tomllib
from pathlib import Path

import pandas as pd
import soundfile as sf

REPO_ROOT = Path(__file__).resolve().parents[1]

with Path(__file__).with_name("config.toml").open("rb") as file:
    CONFIG = tomllib.load(file)["trainingData"]


def repoPath(path: str | Path) -> Path:
    """Absolute paths stay as they are; relative ones are relative to the repo root."""
    path = Path(path).expanduser()
    return path if path.is_absolute() else REPO_ROOT / path


RECORDINGS = repoPath(CONFIG["recordingsDir"])
OUTPUT_DIR = repoPath(CONFIG["outputDir"])
MIN_WINDOW_SEC = float(CONFIG["minWindowSec"])


class SessionError(Exception):
    """A problem with one session (missing file, no valid prompts, ...)."""


def sessionFolders(recordingsDir: Path, sessionIds=()) -> list[Path]:
    """The given sessions, or every folder in recordingsDir that has a session.json."""
    if sessionIds:
        return [recordingsDir / s for s in sessionIds]
    return sorted(p.parent for p in recordingsDir.glob("*/session.json"))


def readSession(folder: Path) -> dict:
    path = folder / "session.json"
    if not path.exists():
        raise SessionError("no session.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise SessionError(f"session.json is not valid JSON ({error})") from error


def isFinishedPrompted(session: dict) -> bool:
    return session.get("mode") == "prompted" and session.get("state") == "finished"


def findAudio(folder: Path) -> Path:
    """The session's audio.wav."""
    if not (folder / "audio.wav").exists():
        raise SessionError("no audio.wav")
    return folder / "audio.wav"


def audioEndSec(folder: Path, session: dict) -> float:
    """
    Length of the recording in seconds: audioEndRelativeMs from session.json, but never past
    the end of the audio file. If audioEndRelativeMs is missing or invalid, the file's length is used.
    """
    fileSec = None
    try:
        fileSec = sf.info(str(findAudio(folder))).duration
    except Exception:
        pass     # no readable audio: rely on session.json alone

    sessionSec = None
    value = session.get("audioEndRelativeMs")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
        sessionSec = value / 1000

    lengths = [s for s in (sessionSec, fileSec) if s]
    if not lengths:
        raise SessionError("no valid audioEndRelativeMs and no readable audio file")
    return min(lengths)


def promptAnswers(folder: Path, endSec: float) -> pd.DataFrame:
    """
    Every valid answer, with promptSec = the time of its prompt.

    A prompt's time is the earliest moment anyone in its prompt group saw it, so all answers
    of one prompt share the same promptSec (and later land in the same window), even if their
    phones showed it slightly later. Prompts outside the recording (<= 0 or >= endSec) are left out.
    """
    path = folder / "reports.csv"
    if not path.exists():
        raise SessionError("no reports.csv")
    try:
        reports = pd.read_csv(path)
    except (pd.errors.EmptyDataError, pd.errors.ParserError) as error:
        raise SessionError(f"reports.csv cannot be read ({error})") from error

    missing = {"promptGroupId", "participantId", "value", "audioRelativeMs"} - set(reports.columns)
    if missing:
        raise SessionError(f"reports.csv has no {sorted(missing)} column")

    reports["value"] = pd.to_numeric(reports["value"], errors="coerce")
    reports["audioRelativeMs"] = pd.to_numeric(reports["audioRelativeMs"], errors="coerce")
    reports = reports.dropna(subset=["promptGroupId", "value", "audioRelativeMs"]).copy()

    reports["promptSec"] = reports.groupby("promptGroupId")["audioRelativeMs"].transform("min") / 1000
    return reports[(reports["promptSec"] > 0) & (reports["promptSec"] < endSec)]