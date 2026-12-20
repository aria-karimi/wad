"""
Try labels.py and make_training_data.py without running Whisper.

Part 1: labels on a fake session where we know the right answer.
Part 2: the make_training_data batch, with a stand-in LectureAnalyzer that only cuts the
        audio (so it runs in seconds). Checks: one bad session doesn't stop the others,
        --overwrite, labels are merged, and wrong windows are caught.

Run from the repo root:
    python -m training.try_training_data
"""

import sys
import tempfile
import types
from pathlib import Path

import numpy as np
import pandas as pd


# ---------- a stand-in for LectureAnalyzer: cuts the audio, no Whisper ----------

class FakeAnalyzer:
    def __init__(self, audioPath, lectureID, mod="default"):
        self.audioPath, self.lectureID, self.mod = Path(audioPath), lectureID, mod

    def extractFeatures(self):
        from audio.audio_input import AudioInput
        audio = AudioInput(self.lectureID, self.mod)
        audio.open(str(self.audioPath))
        rows, self.windowTimes = [], []
        while (window := audio.nextWindow()) is not None:
            self.windowTimes.append({"windowIndex": window.index, "startSec": window.startSec, "endSec": window.endSec})
            rows.append({"lectureID": self.lectureID, "windowIndex": window.index,
                         "windowLength": window.endSec - window.startSec})
        audio.close()
        return pd.DataFrame(rows)


fakeModule = types.ModuleType("lectureAnalyzer")
fakeModule.LectureAnalyzer = FakeAnalyzer
sys.modules["lectureAnalyzer"] = fakeModule     # make_training_data imports this instead of the real one

from training import make_training_data                      # noqa: E402
from training.labels import windowLabels                     # noqa: E402
from training.make_prompt_times import writePromptTimes      # noqa: E402
from training.sessions import SessionError                   # noqa: E402
from training.try_prompt_times import check, fakeSession, results   # noqa: E402

ECE, ARIA = "ece-id", "aria-id"
SESSION = {"mode": "prompted", "state": "finished", "audioEndRelativeMs": 60_000, "observerIds": [ECE, ARIA]}


def part1(tmp: Path) -> None:
    print("=== Part 1: labels (boundaries 12, 30, 50 s; recording 60 s) ===")
    answers = [
        # window 0 (0-12 s)
        ("p03", "a", 0.75, 3.0),
        ("p12", "a", 0.50, 12.0),    # prompt on the boundary -> window 0 (the window that ends there)
        ("p12", "b", 0.50, 12.4),    # same prompt, seen later -> still window 0  => majority 0.5
        # window 1 (12-30 s)
        ("p14", "c", 1.00, 14.0),    # prompt too close to be a boundary: still counts for window 1
        ("p16", "d", 0.25, 16.0),
        ("p30", "b", 0.75, 30.0),
        ("p30", ECE, 0.50, 30.1),    # no majority -> Ece's answer 0.5
        # window 2 (30-50 s)
        ("p31", "a", 1.00, 31.0),
        ("p50", ECE, 0.25, 50.0),
        ("p50", ARIA, 0.75, 50.2),   # no majority, Ece and Aria disagree -> no label
        # extra final window (50-60 s)
        ("p53", "a", 0.50, 53.0),
        ("p53", "b", 0.50, 53.1),    # -> majority 0.5
    ]
    folder = fakeSession(tmp / "labels", answers=answers, session=SESSION)
    boundaries = writePromptTimes(folder)
    labels = windowLabels(folder, boundaries)
    got = [(None if np.isnan(l) else l, s) for l, s in zip(labels["label"], labels["labelSource"])]
    want = [(0.5, "majority"), (0.5, "observer"), (None, "none"), (0.5, "majority")]
    check("labels per window", got == want, str(got))

    folder = fakeSession(tmp / "noTail", answers=answers[:-2], session=SESSION)
    labels = windowLabels(folder, writePromptTimes(folder))
    check("extra final window without ratings has no label", np.isnan(labels["label"].iloc[-1]))


def runBatch(recordings: Path, output: Path, *options: str) -> int:
    sys.argv = ["make_training_data", "--recordings", str(recordings), "--output", str(output), "--allow-cpu", *options]
    try:
        make_training_data.main()
        return 0
    except SystemExit as exit:
        return exit.code or 0


def part2(tmp: Path) -> None:
    print("\n=== Part 2: make_training_data batch (stand-in analyzer, no Whisper) ===")
    recordings, output = tmp / "recordings", tmp / "out"
    fakeSession(recordings / "1_good", session=SESSION)
    fakeSession(recordings / "2_noReports", session=SESSION)
    (recordings / "2_noReports" / "reports.csv").unlink()
    fakeSession(recordings / "3_noValidAnswers", answers=[("p1", "a", None, 10.0)], session=SESSION)
    fakeSession(recordings / "4_live", session={"mode": "live", "state": "finished"})
    fakeSession(recordings / "5_good", session=SESSION)

    code = runBatch(recordings, output)
    made = sorted(p.name for p in output.glob("*.csv"))
    check("bad sessions don't stop the batch: both good sessions saved",
          made == ["1_good.csv", "5_good.csv"], str(made))
    check("the batch reports the failures (exit code 1)", code == 1)

    table = pd.read_csv(output / "1_good.csv")
    check("4 rows (3 prompt windows + the extra final one)", len(table) == 4, str(len(table)))
    check("window lengths match the prompts", np.allclose(table["windowLength"], [12, 18, 20, 10], atol=0.001),
          str(table["windowLength"].round(3).tolist()))
    check("label and labelSource columns added", {"label", "labelSource"} <= set(table.columns))

    before = (output / "1_good.csv").stat().st_mtime_ns
    runBatch(recordings, output, "1_good")
    check("existing CSV is skipped without --overwrite", (output / "1_good.csv").stat().st_mtime_ns == before)
    runBatch(recordings, output, "1_good", "--overwrite")
    check("--overwrite makes it again", (output / "1_good.csv").stat().st_mtime_ns != before)

    runBatch(recordings, output, "1_good", "--overwrite", "--min-window", "15")
    table = pd.read_csv(output / "1_good.csv")
    check("--min-window 15 gives windows 16, 15, 19 (+10)",
          np.allclose(table["windowLength"], [16, 15, 19, 10], atol=0.001), str(table["windowLength"].round(3).tolist()))

    try:
        make_training_data.checkWindows([{"windowIndex": 0, "endSec": 12.0}, {"windowIndex": 1, "endSec": 31.0}],
                                        [12.0, 30.0])
        check("a window that ends in the wrong place is caught", False)
    except SessionError:
        check("a window that ends in the wrong place is caught", True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        part1(Path(tmp))
        part2(Path(tmp))
    print("\nAll good." if all(results) else "\nSomething is WRONG, see above.")