"""Check prompted reports and align them with preceding lecture windows."""

import json
import tomllib
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.stats import gmean

configPath = Path(__file__).with_name("config.toml")
with configPath.open("rb") as file:
    settings = tomllib.load(file)
    paths = settings["paths"]
    config = settings["analysis"]

output = Path(paths["output"]) / f"{config['windowDurationSec']:g}s"
AGGREGATIONS = {"arithmeticMean": "mean", "geometricMean": gmean, "median": "median"}

WINDOW_COLUMNS = ["lectureID", "windowIndex", "startSec", "endSec"]
RATINGS = [0, 0.25, 0.5, 0.75, 1]


def loadWindows(path: Path, lectureID: str) -> pd.DataFrame:
    windows = pd.read_csv(path, dtype={"lectureID": str}).sort_values("windowIndex")
    times = windows[["startSec", "endSec", "contentEndSec"]]
    if (
        windows.empty or not windows["lectureID"].eq(lectureID).all()
        or not np.array_equal(windows["windowIndex"], np.arange(len(windows)))
        or not np.isfinite(times).all().all()
        or not np.array_equal(times["startSec"], np.r_[0, times["endSec"].values[:-1]])
        or (times["startSec"] >= times["endSec"]).any()
        or (times["contentEndSec"] < times["endSec"]).any()
    ):
        raise ValueError(f"Invalid lecture ID, window indices or timestamps in {path}")
    names = windows.columns.difference([*WINDOW_COLUMNS, "contentEndSec"])
    windows[names] = windows[names].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
    return windows[[*WINDOW_COLUMNS, "contentEndSec", *names]]


def loadReports(path: Path, session: dict, durationSec: float) -> pd.DataFrame:
    reports = pd.read_csv(path, dtype={"eventId": str, "participantId": str})
    reports.insert(0, "lectureID", session["sessionId"])
    for name in ["value", "audioRelativeMs", "timingUncertaintyMs"]:
        reports[name] = pd.to_numeric(reports[name], errors="coerce")

    cutoff = session.get("reportingEndRelativeMs")
    endMs = durationSec * 1000
    if cutoff is not None:
        endMs = min(endMs, cutoff)
    reports["missingID"] = reports[["eventId", "participantId"]].isna().any(axis=1)
    reports["duplicateEvent"] = reports["eventId"].duplicated()
    reports["invalidRating"] = ~reports["value"].isin(RATINGS)
    reports["invalidTime"] = ~reports["audioRelativeMs"].between(0, endMs)
    uncertainty = reports["timingUncertaintyMs"]
    reports["invalidUncertainty"] = ~np.isfinite(uncertainty) | (uncertainty < 0)
    reports["highUncertainty"] = uncertainty > config["maxTimingUncertaintyMs"]
    reports["valid"] = ~reports[["missingID", "duplicateEvent", "invalidRating", "invalidTime"]].any(axis=1)
    reports["eligible"] = reports["valid"] & ~reports["invalidUncertainty"] & ~reports["highUncertainty"]
    return reports.sort_values("audioRelativeMs")


def assignRatings(windows: pd.DataFrame, reports: pd.DataFrame) -> pd.DataFrame:
    """Assign each eligible report to its latest fully completed window."""
    # Account for text extending past a window and entering later windows' history.
    completed = windows["contentEndSec"].cummax()
    promptSec = (reports["audioRelativeMs"] - reports["timingUncertaintyMs"]) / 1000
    indices = completed.searchsorted(promptSec, side="right") - 1
    reports["windowIndex"] = pd.Series(indices, index=reports.index, dtype="Int64")
    reports.loc[~reports["eligible"] | (indices < 0), "windowIndex"] = pd.NA

    method = AGGREGATIONS[config["ratingAggregation"]]
    ratings = reports.groupby("windowIndex")["value"].agg(ratingCount="size", attentionRating=method)
    windows = windows.drop(columns="contentEndSec").join(ratings, on="windowIndex")
    windows["ratingCount"] = windows["ratingCount"].fillna(0).astype(int)
    return windows


def collectionStatistics(windows: pd.DataFrame, reports: pd.DataFrame) -> dict:
    counts = windows["ratingCount"]
    return {
        "windows": len(counts),
        "ratedWindows": (counts > 0).sum(),
        "unratedWindows": (counts == 0).sum(),
        "totalRatings": counts.sum(),
        "averageRatingsPerWindow": counts.mean(),
        "reports": len(reports),
        "participants": reports.loc[reports["valid"], "participantId"].nunique(),
        "eligible": reports["eligible"].sum(),
        "noCompletedWindow": (reports["eligible"] & reports["windowIndex"].isna()).sum(),
        **reports[[
            "missingID", "duplicateEvent", "invalidRating", "invalidTime",
            "invalidUncertainty", "highUncertainty"
        ]].sum().to_dict()
    }


def main():
    if config["ratingAggregation"] not in AGGREGATIONS:
        raise ValueError(f"Choose a ratingAggregation from {list(AGGREGATIONS)}.")

    summary = []
    allWindows = []
    allReports = []
    for path in sorted((output / "extracted").glob("*/features.csv")):
        lectureID = path.parent.name
        folder = Path(paths["recordings"]) / lectureID
        with (folder / "session.json").open() as file:
            session = json.load(file)
        if session["mode"] != "prompted":
            continue
        if session["sessionId"] != lectureID:
            raise ValueError(f"Session ID does not match {folder}")

        windows = loadWindows(path, lectureID)
        durationSec = windows["endSec"].iloc[-1]
        reports = loadReports(folder / "reports.csv", session, durationSec)
        windows = assignRatings(windows, reports)
        allWindows.append(windows)
        allReports.append(reports)
        summary.append({
            "lectureID": lectureID, "durationSec": durationSec,
            **collectionStatistics(windows, reports),
            "lecturerID": session.get("lecturerID"),
            "recordingOutcome": session.get("recordingOutcome"),
            "recordingIssueCount": len(session.get("recordingIssues", [])),
            "reportingEndRelativeMs": session.get("reportingEndRelativeMs"),
            "audioEndRelativeMs": session.get("audioEndRelativeMs")
        })

    if not allWindows:
        raise SystemExit("No prompted lectures for this duration. Run python -m analysis.extract first.")
    windows = pd.concat(allWindows, ignore_index=True)
    reports = pd.concat(allReports, ignore_index=True)
    summary.append({
        "lectureID": "combined", "durationSec": sum(row["durationSec"] for row in summary),
        **collectionStatistics(windows, reports)
    })
    summary = pd.DataFrame(summary)
    summary["ratingAggregation"] = config["ratingAggregation"]
    summary["maxTimingUncertaintyMs"] = config["maxTimingUncertaintyMs"]

    prepared = output / "prepared"
    prepared.mkdir(parents=True, exist_ok=True)
    summary.to_csv(prepared / "summary.csv", index=False)
    reports.to_csv(prepared / "reports.csv", index=False)
    windows.to_csv(prepared / "windows.csv", index=False)
    windows[windows["ratingCount"] > 0].to_csv(prepared / "training.csv", index=False)
    columns = ["lectureID", "windows", "ratedWindows", "totalRatings", "averageRatingsPerWindow"]
    print(summary[columns].to_string(index=False))
    print(f"Saved datasets in {prepared}")


if __name__ == "__main__":
    main()
