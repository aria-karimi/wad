"""Explore prompted ratings and lecture features saved by analysis.prepare."""

import itertools
import json
from pathlib import Path
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu, rankdata, spearmanr, t as tDistribution
from analysis.prepare import RATINGS, WINDOW_COLUMNS, config, output


def saveFigure(figure, path: Path):
    figure.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(figure)


def attentionPlots(reports: pd.DataFrame, windows: pd.DataFrame, folder: Path):
    valid = reports[reports["valid"]]
    ratings = valid["value"].value_counts().reindex(RATINGS, fill_value=0)
    ratings.rename_axis("value").to_csv(folder / "ratings.csv")
    participants = valid.groupby(["participantId", "value"]).size().unstack(fill_value=0)
    participants = participants.reindex(columns=RATINGS, fill_value=0)
    participants.insert(0, "reports", participants.sum(axis=1))
    participants = participants.sort_values("reports", ascending=False)
    participants.to_csv(folder / "participants.csv")

    uncertainty = reports.loc[~reports["invalidUncertainty"], "timingUncertaintyMs"]
    uncertainty.describe().to_csv(folder / "uncertainty.csv")
    counts = windows["ratingCount"].value_counts().sort_index()
    counts.rename_axis("ratingCount").to_csv(folder / "ratingsPerWindow.csv", header=["windows"])
    figure, axes = plt.subplots(1, 3, figsize=(13, 4), layout="constrained")
    colors = plt.get_cmap("viridis")(np.linspace(0.1, 0.9, len(RATINGS)))
    axes[0].bar(ratings.index.astype(str), ratings, color=colors)
    axes[0].set(xlabel="Attention rating", ylabel="Valid reports")
    axes[1].hist(uncertainty, bins="auto")
    axes[1].set(xlabel="Timing uncertainty (ms)", ylabel="Recorded reports")
    axes[2].bar(counts.index, counts)
    axes[2].set(xlabel="Ratings per window", ylabel="Audio windows", xticks=counts.index)
    saveFigure(figure, folder / "reports.png")

    if not participants.empty:
        figure, axis = plt.subplots(figsize=(8, 2 + 0.32 * len(participants)), layout="constrained")
        participants[RATINGS].plot.barh(stacked=True, color=colors, ax=axis, width=0.8)
        axis.set_yticks(range(len(participants)), participants.index.str[:8])
        axis.invert_yaxis()
        axis.set(xlabel="Valid reports", ylabel="Participant ID (prefix)")
        axis.legend(title="Rating", bbox_to_anchor=(1, 1))
        saveFigure(figure, folder / "participants.png")
    else:
        (folder / "participants.png").unlink(missing_ok=True)


def timeline(reports: pd.DataFrame, windows: pd.DataFrame, folder: Path):
    valid = reports[reports["valid"]]
    start = windows["startSec"] / 60
    end = windows["endSec"] / 60
    figure, axes = plt.subplots(2, 1, figsize=(10, 6), sharex=True, layout="constrained")
    axes[0].bar(start, windows["ratingCount"], width=end - start, align="edge", edgecolor="white")
    axes[0].set(ylabel="Assigned ratings", xlim=(0, end.iloc[-1]))
    axes[1].scatter(valid["audioRelativeMs"] / 60000, valid["value"], alpha=0.6, s=28)
    axes[1].set(yticks=RATINGS, xlabel="Time since audio start (min)", ylabel="Reported attention")
    saveFigure(figure, folder / "timeline.png")


def correlationPlot(matrix: pd.DataFrame, title: str, path: Path):
    rows, columns = matrix.shape
    figure, axis = plt.subplots(figsize=(max(8, 3 + 0.8 * columns), 3 + 0.48 * rows), layout="constrained")
    axis.grid(False)
    image = axis.imshow(matrix, cmap="RdBu", vmin=-1, vmax=1, aspect="auto")
    axis.set_xticks(range(columns), matrix.columns, rotation=45, ha="right")
    axis.set_yticks(range(rows), matrix.index)
    axis.set_title(title, pad=12)
    for (row, column), value in np.ndenumerate(matrix.to_numpy()):
        if np.isfinite(value):
            color = "white" if abs(value) > 0.6 else "black"
            axis.text(column, row, f"{value:.2f}", ha="center", va="center", color=color, fontsize=9)
    figure.colorbar(image, ax=axis, shrink=0.8)
    saveFigure(figure, path)


def featurePlots(windows: pd.DataFrame, folder: Path):
    features = windows.drop(columns=[*WINDOW_COLUMNS, "ratingCount", "attentionRating"])
    statistics = features.describe().T
    statistics["missing"] = features.isna().sum()
    statistics["missingFraction"] = features.isna().mean()
    statistics.to_csv(folder / "features.csv", index_label="feature")

    rows = (len(features.columns) + 2) // 3
    figure, axes = plt.subplots(rows, 3, figsize=(12, 2.6 * rows), layout="constrained")
    for axis, name in zip(axes.flat, features):
        values = features[name].dropna()
        axis.set_title(name)
        if values.empty:
            axis.text(0.5, 0.5, "No observations", ha="center")
        else:
            axis.hist(values, bins="auto")
    for axis in list(axes.flat)[len(features.columns):]:
        axis.set_visible(False)
    figure.supylabel("Audio windows")
    saveFigure(figure, folder / "features.png")

    # Give each rated window one observation, regardless of its report count.
    values = features.assign(attentionRating=windows["attentionRating"])
    matrix = values.corr(method="spearman", min_periods=3)
    matrix.to_csv(folder / "correlations.csv", index_label="feature")
    correlationPlot(matrix, "Spearman correlations across audio windows", folder / "correlations.png")

    attention = matrix.loc[features.columns, "attentionRating"].rename("spearman")
    pairs = features[windows["ratingCount"] > 0].count().rename("ratedWindows")
    pd.concat([attention, pairs], axis=1).to_csv(folder / "attentionCorrelations.csv", index_label="feature")

# ---------- extra analyses ----------


LOW_RATING = 0.25           # a report at or below this counts as "low attention"
LOW_GROUP_MAX = 0.5         # windows with mean rating <= this form the low group
HIGH_GROUP_MIN = 0.75       # windows with mean rating >= this form the high group
BOOTSTRAP_SAMPLES = 2000
LAGS = [1, 2, 3]            # previous windows used for lagged correlations
ROLLING_SEC = 30            # length of the rolling-average feature
LISTED_WINDOWS = 10         # lowest/highest windows listed with transcript
TARGETS = {"attentionRating": "mean rating", "lowShare": "share of low ratings"}

rng = np.random.default_rng(0)


# ---------- helpers ----------

def shortName(lectureID: str) -> str:
    return lectureID[-8:]


def holm(pValues: pd.Series) -> pd.Series:
    p = pValues.dropna().sort_values()
    m = len(p)
    adjusted = np.maximum.accumulate([(m - i) * value for i, value in enumerate(p)])
    return pd.Series(np.minimum(adjusted, 1), index=p.index).reindex(pValues.index)


def benjaminiHochberg(pValues: pd.Series) -> pd.Series:
    p = pValues.dropna().sort_values()
    m = len(p)
    adjusted = (p * m / np.arange(1, m + 1)).to_numpy()
    adjusted = np.minimum.accumulate(adjusted[::-1])[::-1]
    return pd.Series(np.minimum(adjusted, 1), index=p.index).reindex(pValues.index)


def bootstrapSpearman(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """95% percentile interval of Spearman's rho, resampling windows."""
    indices = rng.integers(0, len(x), size=(BOOTSTRAP_SAMPLES, len(x)))
    rx = rankdata(x[indices], axis=1)
    ry = rankdata(y[indices], axis=1)
    rx -= rx.mean(axis=1, keepdims=True)
    ry -= ry.mean(axis=1, keepdims=True)
    denominator = np.sqrt((rx ** 2).sum(axis=1) * (ry ** 2).sum(axis=1))
    with np.errstate(invalid="ignore", divide="ignore"):
        rho = (rx * ry).sum(axis=1) / denominator
    rho = rho[np.isfinite(rho)]
    if len(rho) < BOOTSTRAP_SAMPLES / 2:
        return np.nan, np.nan
    return tuple(np.percentile(rho, [2.5, 97.5]))


def partialSpearman(x: np.ndarray, y: np.ndarray, control: np.ndarray) -> tuple[float, float]:
    """Spearman correlation of x and y after removing the linear effect of control (on ranks)."""
    rx, ry, rc = rankdata(x), rankdata(y), rankdata(control)
    design = np.column_stack([np.ones_like(rc), rc])
    residualX = rx - design @ np.linalg.lstsq(design, rx, rcond=None)[0]
    residualY = ry - design @ np.linalg.lstsq(design, ry, rcond=None)[0]
    if residualX.std() == 0 or residualY.std() == 0:
        return np.nan, np.nan
    r = np.corrcoef(residualX, residualY)[0, 1]
    degrees = len(x) - 3
    if degrees < 1 or abs(r) >= 1:
        return r, np.nan
    statistic = r * np.sqrt(degrees / (1 - r ** 2))
    return r, 2 * tDistribution.sf(abs(statistic), degrees)


def kappa(a: np.ndarray, b: np.ndarray, categories: int, weights: str | None = None) -> float:
    """Cohen's kappa for label arrays a and b (labels 0..categories-1)."""
    observed = np.zeros((categories, categories))
    np.add.at(observed, (a, b), 1)
    observed /= observed.sum()
    expected = np.outer(observed.sum(axis=1), observed.sum(axis=0))
    i, j = np.indices((categories, categories))
    if weights is None:
        weight = (i != j).astype(float)
    elif weights == "linear":
        weight = np.abs(i - j) / (categories - 1)
    else:  # quadratic
        weight = ((i - j) / (categories - 1)) ** 2
    disagreementExpected = (weight * expected).sum()
    if disagreementExpected == 0:
        return np.nan
    return 1 - (weight * observed).sum() / disagreementExpected


# ---------- data ----------

def loadData() -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    prepared = output / "prepared"
    if not (prepared / "windows.csv").is_file():
        raise SystemExit("Run python -m analysis.prepare first.")
    windows = pd.read_csv(prepared / "windows.csv", dtype={"lectureID": str})
    reports = pd.read_csv(prepared / "reports.csv", dtype={"lectureID": str, "participantId": str})
    assigned = reports.dropna(subset=["windowIndex"]).copy()
    assigned["windowIndex"] = assigned["windowIndex"].astype(int)

    features = [c for c in windows.columns if c not in [*WINDOW_COLUMNS, "ratingCount", "attentionRating"]]

    # Share of low ratings per window (second target next to the mean rating)
    lowShare = (assigned.assign(low=assigned["value"] <= LOW_RATING)
                .groupby(["lectureID", "windowIndex"])["low"].mean().rename("lowShare"))
    windows = windows.join(lowShare, on=["lectureID", "windowIndex"])
    windows["elapsedMinutes"] = (windows["startSec"] + windows["endSec"]) / 2 / 60
    return windows, assigned, features


def addLaggedFeatures(windows: pd.DataFrame, features: list[str]) -> list[str]:
    """Add previous-window and rolling-average versions of each feature, per lecture."""
    rollingWindows = max(2, round(ROLLING_SEC / config["windowDurationSec"]))
    grouped = windows.groupby("lectureID")[features]
    names = []
    for lag in LAGS:
        lagged = grouped.shift(lag).add_suffix(f"_lag{lag}")
        windows[lagged.columns] = lagged
        names += list(lagged.columns)
    rolling = (grouped.rolling(rollingWindows, min_periods=1).mean()
               .reset_index(level=0, drop=True).add_suffix(f"_rolling{ROLLING_SEC}s"))
    windows[rolling.columns] = rolling
    names += list(rolling.columns)
    return names


# ---------- 1. agreement ----------

def labelPairs(reports: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Every pair of ratings in the same window, in both orders, as labels 0..4."""
    first, second = [], []
    for _, window in reports.groupby(["lectureID", "windowIndex"]):
        for x, y in itertools.combinations(window["value"].to_numpy(), 2):
            first += [x, y]
            second += [y, x]
    toLabel = {value: index for index, value in enumerate(RATINGS)}
    return (np.array([toLabel[v] for v in first], dtype=int),
            np.array([toLabel[v] for v in second], dtype=int))


def agreement(reports: pd.DataFrame, folder: Path):
    """Kappa on label pairs and per-window disagreement for the reports given."""
    a, b = labelPairs(reports)
    pairs = len(a) // 2
    row = {"windowsWith2Plus": reports.groupby(["lectureID", "windowIndex"]).size().ge(2).sum(), "pairs": pairs}
    if pairs:
        row.update({
            "exactAgreement": (a == b).mean(),
            "meanAbsoluteDifference": np.abs(a - b).mean() / (len(RATINGS) - 1),
            "kappa": kappa(a, b, len(RATINGS)),
            "kappaLinear": kappa(a, b, len(RATINGS), "linear"),
            "kappaQuadratic": kappa(a, b, len(RATINGS), "quadratic"),
        })
    pd.DataFrame([row]).to_csv(folder / "agreement.csv", index=False)

    # Disagreement per window: spread of ratings in windows with 2+ ratings
    spread = (reports.groupby(["lectureID", "windowIndex"])["value"]
              .agg(ratingCount="size", mean="mean", std="std", minimum="min", maximum="max"))
    spread["range"] = spread["maximum"] - spread["minimum"]
    spread[spread["ratingCount"] >= 2].to_csv(folder / "windowDisagreement.csv")


# ---------- 2. correlations ----------

def correlationTable(windows: pd.DataFrame, features: list[str]) -> pd.DataFrame:
    rows = []
    rated = windows[windows["ratingCount"] > 0]
    for target in TARGETS:
        for feature in features:
            pair = rated[[feature, target]].dropna()
            row = {"target": target, "feature": feature, "n": len(pair)}
            if len(pair) >= 5 and pair[feature].nunique() > 1 and pair[target].nunique() > 1:
                result = spearmanr(pair[feature], pair[target])
                low, high = bootstrapSpearman(pair[feature].to_numpy(), pair[target].to_numpy())
                row.update({"spearman": result.statistic, "p": result.pvalue, "ciLow": low, "ciHigh": high})
            rows.append(row)
    table = pd.DataFrame(rows)
    # Separate test families: current features, lagged, rolling (so extra tests don't dilute the main ones)
    table["kind"] = np.select([table["feature"].str.contains("_lag"), table["feature"].str.contains("_rolling")],
                              ["lagged", "rolling"], "current")
    family = table.groupby(["target", "kind"])["p"]
    table["pHolm"] = family.transform(holm)
    table["pFDR"] = family.transform(benjaminiHochberg)
    table["significantFDR"] = table["pFDR"] < 0.05
    return table


def partialTable(windows: pd.DataFrame, features: list[str]) -> pd.DataFrame:
    """Correlations with attention after controlling for elapsed time."""
    rows = []
    rated = windows[windows["ratingCount"] > 0]
    for target in TARGETS:
        for feature in features:
            pair = rated[[feature, target, "elapsedMinutes"]].dropna()
            row = {"target": target, "feature": feature, "n": len(pair)}
            if len(pair) >= 6 and pair[feature].nunique() > 1 and pair[target].nunique() > 1:
                r, p = partialSpearman(*(pair[c].to_numpy() for c in [feature, target, "elapsedMinutes"]))
                row.update({"partialSpearman": r, "p": p})
            rows.append(row)
    table = pd.DataFrame(rows)
    table["pFDR"] = table.groupby("target")["p"].transform(benjaminiHochberg)
    return table


def lagHeatmap(table: pd.DataFrame, features: list[str], path: Path):
    """Rows: features. Columns: current window, previous windows, rolling average."""
    combined = table[table["target"] == "attentionRating"].set_index("feature")
    suffixes = ["", *[f"_lag{lag}" for lag in LAGS], f"_rolling{ROLLING_SEC}s"]
    labels = ["current", *[f"lag {lag}" for lag in LAGS], f"rolling {ROLLING_SEC}s"]
    matrix = pd.DataFrame({label: [combined["spearman"].get(f + s, np.nan) for f in features]
                           for label, s in zip(labels, suffixes)}, index=features)
    figure, axis = plt.subplots(figsize=(7, 1 + 0.45 * len(features)), layout="constrained")
    axis.grid(False)
    image = axis.imshow(matrix, cmap="RdBu", vmin=-0.5, vmax=0.5, aspect="auto")
    axis.set_xticks(range(len(labels)), labels)
    axis.set_yticks(range(len(features)), features)
    for (row, column), value in np.ndenumerate(matrix.to_numpy()):
        if np.isfinite(value):
            axis.text(column, row, f"{value:.2f}", ha="center", va="center", fontsize=9)
    axis.set_title("Spearman with mean rating: current vs earlier windows")
    figure.colorbar(image, ax=axis, shrink=0.8)
    saveFigure(figure, path)


# ---------- 3. feature checks ----------

def featureFlags(windows: pd.DataFrame, features: list[str]) -> pd.DataFrame:
    rows = []
    for feature in features:
        values = windows[feature]
        present = values.dropna()
        mostCommon = present.value_counts(normalize=True).iloc[0] if len(present) else np.nan
        flags = []
        if present.nunique() <= 1:
            flags.append("constant")
        elif mostCommon > 0.8:
            flags.append("mostlyOneValue")
        if values.isna().mean() > 0.2:
            flags.append("manyMissing")
        rows.append({"feature": feature, "uniqueValues": present.nunique(), "mostCommonFraction": mostCommon,
                     "zeroFraction": (present == 0).mean(), "missingFraction": values.isna().mean(),
                     "flag": ", ".join(flags)})
    return pd.DataFrame(rows)


def highVsLow(windows: pd.DataFrame, features: list[str]) -> pd.DataFrame:
    rated = windows[windows["ratingCount"] > 0]
    low = rated[rated["attentionRating"] <= LOW_GROUP_MAX]
    high = rated[rated["attentionRating"] >= HIGH_GROUP_MIN]
    rows = []
    for feature in features:
        a, b = low[feature].dropna(), high[feature].dropna()
        row = {"feature": feature, "nLow": len(a), "nHigh": len(b),
               "medianLow": a.median(), "medianHigh": b.median()}
        if len(a) >= 3 and len(b) >= 3 and pd.concat([a, b]).nunique() > 1:
            result = mannwhitneyu(a, b)
            row["p"] = result.pvalue
            row["rankBiserial"] = 1 - 2 * result.statistic / (len(a) * len(b))  # >0: higher in high-attention windows
        rows.append(row)
    table = pd.DataFrame(rows)
    table["pFDR"] = benjaminiHochberg(table["p"]) if "p" in table else np.nan
    return table


def binnedPlots(windows: pd.DataFrame, features: list[str], path: Path):
    """Mean rating per feature quintile, to see non-linear patterns."""
    rated = windows[windows["ratingCount"] > 0]
    usable = [f for f in features if rated[f].nunique() > 1]
    if not usable:
        return
    rows = (len(usable) + 2) // 3
    figure, axes = plt.subplots(rows, 3, figsize=(12, 2.8 * rows), layout="constrained", squeeze=False)
    for axis, feature in zip(axes.flat, usable):
        data = rated[[feature, "attentionRating"]].dropna()
        if data[feature].nunique() <= 6:   # few distinct values (counts): one group per value
            bins = data[feature]
        else:
            bins = pd.qcut(data[feature].rank(method="first"), q=min(5, len(data) // 3), labels=False)
        summary = data.groupby(bins).agg(x=(feature, "median"), mean=("attentionRating", "mean"),
                                         se=("attentionRating", "sem"), n=("attentionRating", "size"))
        axis.errorbar(summary["x"], summary["mean"], yerr=summary["se"], marker="o", capsize=3)
        axis.set_title(feature)
        axis.set_ylim(0, 1)
    for axis in list(axes.flat)[len(usable):]:
        axis.set_visible(False)
    figure.supylabel("Mean rating (± SE) per quintile or value")
    saveFigure(figure, path)


def lectureBoxplots(windows: pd.DataFrame, features: list[str], path: Path):
    lectures = sorted(windows["lectureID"].unique())
    rows = (len(features) + 2) // 3
    figure, axes = plt.subplots(rows, 3, figsize=(12, 2.6 * rows), layout="constrained", squeeze=False)
    for axis, feature in zip(axes.flat, features):
        data = [windows.loc[windows["lectureID"] == lecture, feature].dropna() for lecture in lectures]
        axis.boxplot(data, tick_labels=[shortName(l) for l in lectures])
        axis.set_title(feature)
    for axis in list(axes.flat)[len(features):]:
        axis.set_visible(False)
    saveFigure(figure, path)


# ---------- 4. time ----------

def timeTrends(windows: pd.DataFrame, reports: pd.DataFrame) -> pd.DataFrame:
    times = windows.set_index(["lectureID", "windowIndex"])["elapsedMinutes"]
    reports = reports.join(times, on=["lectureID", "windowIndex"])
    rows = []
    for lectureID, lecture in reports.groupby("lectureID"):
        result = spearmanr(lecture["elapsedMinutes"], lecture["value"])
        duration = windows.loc[windows["lectureID"] == lectureID, "endSec"].max() / 60
        first = lecture[lecture["elapsedMinutes"] <= duration / 3]["value"]
        last = lecture[lecture["elapsedMinutes"] >= 2 * duration / 3]["value"]
        row = {"lectureID": lectureID, "reports": len(lecture), "spearmanWithTime": result.statistic,
               "p": result.pvalue, "meanFirstThird": first.mean(), "meanLastThird": last.mean(),
               "nFirstThird": len(first), "nLastThird": len(last)}
        if len(first) >= 3 and len(last) >= 3:
            row["pFirstVsLast"] = mannwhitneyu(first, last).pvalue
        rows.append(row)
    return pd.DataFrame(rows)


def assignedTimeline(windows: pd.DataFrame, reports: pd.DataFrame, path: Path):
    """Ratings drawn at the window they were assigned to, with window mean, 1-minute trend and spread."""
    mid = (windows["startSec"] + windows["endSec"]) / 2 / 60
    times = windows.assign(mid=mid).set_index("windowIndex")["mid"]
    points = reports.assign(mid=reports["windowIndex"].map(times))
    rated = windows[windows["ratingCount"] > 0]
    spread = reports.groupby("windowIndex")["value"].agg(lambda v: v.max() - v.min() if len(v) > 1 else np.nan)

    figure, axes = plt.subplots(3, 1, figsize=(10, 8), sharex=True, layout="constrained",
                                gridspec_kw={"height_ratios": [1, 2, 1]})
    start, end = windows["startSec"] / 60, windows["endSec"] / 60
    axes[0].bar(start, windows["ratingCount"], width=end - start, align="edge", edgecolor="white")
    axes[0].set(ylabel="Ratings")

    jitter = rng.uniform(-0.03, 0.03, len(points))
    axes[1].scatter(points["mid"] + jitter, points["value"], alpha=0.35, s=20, label="report")
    axes[1].plot(mid[rated.index], rated["attentionRating"], ".", color="black", label="window mean")
    minute = (points["mid"] // 1)
    trend = points.groupby(minute).agg(x=("mid", "mean"), mean=("value", "mean"), sem=("value", "sem"))
    axes[1].errorbar(trend["x"], trend["mean"], yerr=trend["sem"], color="crimson",
                     marker="o", capsize=3, label="1-minute mean")
    axes[1].set(yticks=RATINGS, ylabel="Reported attention", ylim=(-0.05, 1.05))
    axes[1].legend(loc="upper left", bbox_to_anchor=(1, 1), fontsize=8)

    axes[2].bar(start, spread.reindex(windows["windowIndex"]).to_numpy(), width=end - start,
                align="edge", color="grey", edgecolor="white")
    axes[2].set(ylabel="Rating range\n(2+ ratings)", xlabel="Lecture time of assigned window (min)",
                xlim=(0, end.iloc[-1]), ylim=(0, 1))
    saveFigure(figure, path)


# ---------- 5. transcript of extreme windows ----------

def windowText(lectureID: str, windows: pd.DataFrame) -> dict[int, str]:
    path = output / "extracted" / lectureID / "transcript.json"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as file:
        segments = json.load(file)
    ends = windows["endSec"].to_numpy()
    texts: dict[int, list[str]] = {}
    for segment in segments:
        index = int(np.searchsorted(ends, (segment["startSec"] + segment["endSec"]) / 2, side="right"))
        if index < len(ends):  # same midpoint rule as the pipeline
            texts.setdefault(int(windows["windowIndex"].iloc[index]), []).append(segment["text"])
    return {index: " ".join(parts) for index, parts in texts.items()}


def extremeWindows(windows: pd.DataFrame, features: list[str]) -> pd.DataFrame:
    rated = windows[windows["ratingCount"] > 0].copy()
    texts = {}
    for lectureID, lecture in windows.groupby("lectureID"):
        for index, text in windowText(lectureID, lecture.sort_values("windowIndex")).items():
            texts[(lectureID, index)] = text
    rated["text"] = [texts.get((l, i), "") for l, i in zip(rated["lectureID"], rated["windowIndex"])]
    order = ["attentionRating", "ratingCount"]
    lowest = rated.sort_values(order, ascending=[True, False]).head(LISTED_WINDOWS).assign(kind="lowest")
    highest = rated.sort_values(order, ascending=[False, False]).head(LISTED_WINDOWS).assign(kind="highest")
    columns = ["kind", "lectureID", "windowIndex", "startSec", "attentionRating", "ratingCount", "text", *features]
    return pd.concat([lowest, highest])[columns]


def extraAnalysesFor(windows: pd.DataFrame, reports: pd.DataFrame, features: list[str],
                     lagged: list[str], folder: Path):
    """All extra statistics for one scope (all lectures together, or one lecture)."""
    agreement(reports, folder)
    featureFlags(windows, features).to_csv(folder / "featureFlags.csv", index=False)
    binnedPlots(windows, features, folder / "binnedFeatures.png")
    highVsLow(windows, features).to_csv(folder / "highVsLowWindows.csv", index=False)

    correlations = correlationTable(windows, [*features, "elapsedMinutes", *lagged])
    correlations.to_csv(folder / "attentionStatistics.csv", index=False)
    lagHeatmap(correlations, features, folder / "laggedCorrelations.png")
    partialTable(windows, features).to_csv(folder / "partialCorrelations.csv", index=False)
    timeTrends(windows, reports).to_csv(folder / "timeTrends.csv", index=False)
    extremeWindows(windows, features).to_csv(folder / "extremeWindows.csv", index=False)


def extraAnalyses():
    """Extra statistics, saved next to the original EDA in eda/combined and eda/<lectureID>."""
    windows, reports, features = loadData()
    lagged = addLaggedFeatures(windows, features)   # lags are computed within each lecture

    combined = output / "eda" / "combined"
    extraAnalysesFor(windows, reports, features, lagged, combined)
    lectureBoxplots(windows, features, combined / "featuresByLecture.png")

    for lectureID, lecture in windows.groupby("lectureID"):
        folder = output / "eda" / lectureID
        lectureReports = reports[reports["lectureID"] == lectureID]
        extraAnalysesFor(lecture, lectureReports, features, lagged, folder)
        assignedTimeline(lecture.reset_index(drop=True), lectureReports, folder / "timelineAssigned.png")


# ---------- main ----------

def main():
    prepared = output / "prepared"
    if not (prepared / "windows.csv").is_file():
        raise SystemExit("Run python -m analysis.prepare first.")
    windows = pd.read_csv(prepared / "windows.csv", dtype={"lectureID": str})
    reports = pd.read_csv(prepared / "reports.csv", dtype={
        "lectureID": str, "participantId": str, "valid": bool,
        "invalidUncertainty": bool, "timingUncertaintyMs": float
    })

    plt.style.use("seaborn-v0_8-whitegrid")
    combined = output / "eda" / "combined"
    combined.mkdir(parents=True, exist_ok=True)
    attentionPlots(reports, windows, combined)
    featurePlots(windows, combined)

    for lectureID, lecture in windows.groupby("lectureID"):
        folder = output / "eda" / lectureID
        folder.mkdir(exist_ok=True)
        individual = reports[reports["lectureID"] == lectureID]
        attentionPlots(individual, lecture, folder)
        timeline(individual, lecture, folder)
        featurePlots(lecture, folder)

    extraAnalyses()
    print(f"Saved results in {output / 'eda'}")


if __name__ == "__main__":
    main()