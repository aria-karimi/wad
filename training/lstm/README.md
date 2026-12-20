# LSTM attention model

Predicts, for every fixed-length window of a lecture, the **distribution of the students'
ratings**: five probabilities for 0, 0.25, 0.5, 0.75 and 1. The model reads the lecture in
order and only uses the current and earlier windows (causal), so it can also run live.

Independent of the Random Forests and k-means: it does not change `prediction/model.joblib`
or the application (which uses 10 s windows and one number per window).

## Files

- `config.toml`: window duration, feature list and order, model and training settings
- `model.py`: preprocessing, the network, loss, metrics, inference, saving and loading
- `train.py`: dataset checks, leave-one-lecture-out evaluation, final model
- `try_lstm.py`: focused tests on made-up data (`python -m training.lstm.try_lstm`)

## 1. Prepare a dataset (fixed windows)

Uses the analysis pipeline (or the Colab notebook), not the prompt windows of the Random Forests.
For 20 s windows, set `windowDurationSec = 20` and the recordings path in `analysis/config.toml`, then:

    python -m analysis.extract      # slow: runs Whisper, once per window duration
    python -m analysis.prepare      # assigns every eligible report to a window

This creates `outputs/analysis/20s/prepared/` with `windows.csv` and `reports.csv`
(`training.csv` is not used: it leaves out unlabeled windows, which the LSTM needs).

## 2. Train and evaluate

    python -m training.lstm.train
    python -m training.lstm.train --data outputs/analysis/20s/prepared

The dataset must match `windowDurationSec` in `config.toml` (checked; a shorter final window is fine).
For another duration, prepare a separate dataset and change `windowDurationSec`
(or pass a copy of the config with `--config`). One run never mixes durations.

Checks before training: windows chronological, consecutive and back to back, every window the
configured length, and the ratings counted from `reports.csv` equal `ratingCount` in `windows.csv`
(and `totalRatings` in `summary.csv`).

## How it works

- **Targets**: per window, the number of eligible ratings at each level, e.g. ratings
  `[0.25, 0.5, 0.5, 0.75, 1]` -> counts `[0, 1, 2, 1, 1]`, distribution `[0, .2, .4, .2, .2]`, 5 ratings.
  No majority vote, no observer rule, no per-person normalization.
- **Inputs**: the 18 features of `featureColumns` (counts per minute, `windowLength` left out,
  `elapsedLectureTime` = the window's start), each with a 0/1 missingness indicator: 36 values.
  Missing values get the training median, then features are standardized with training statistics.
- **Network**: LSTM (16 hidden units) -> linear layer -> 5 logits per window; softmax gives the probabilities.
- **Loss**: `-sum_t n[t] * sum_c q[t,c] * log p[t,c] / sum_t n[t]`. A window with 5 ratings counts
  5 times as much as one with 1; unlabeled windows still go through the LSTM but add no loss.
- **Training**: each lecture is one sequence from a fresh hidden and cell state. Gradients of all
  training lectures are added up, clipped, then one Adam step per epoch.

## Evaluation

Leave-one-lecture-out: each lecture is held out once; preprocessing and models are fitted on the others.

| Model | What it predicts |
|---|---|
| Constant distribution | the training lectures' overall rating distribution, for every window |
| Time-only LSTM | the same LSTM with only `elapsedLectureTime` as input |
| Full WAD LSTM | all features |

Metrics (lower is better), averaged over held-out lectures with each lecture counting equally:

- **Cross-entropy**: the training loss, on the held-out ratings
- **MAE**: |actual mean rating - predicted mean rating| per labeled window
- **RPS** (ranked probability score): how far the predicted cumulative distribution is from each rating

## Outputs (`training/lstm/output/<duration>s/`, not in git)

- `comparison.csv`: Model | Cross-Entropy | MAE | RPS
- `lecture_results.csv`: the same per held-out lecture
- `leave_one_out_predictions.csv`: every window (unlabeled ones too), all three models: counts,
  probabilities, expected attention and its spread
- `training_losses.csv`: training loss per epoch, per fold and model
- `model.pt`: the final model trained on all lectures (weights, settings, feature order,
  preprocessing statistics, rating levels, window duration, training lectures).
  Use it for new lectures, not to report scores: the scores come from the held-out folds.

## Using the final model

    from training.lstm.model import loadCheckpoint, predictLecture
    model, preprocessor, info = loadCheckpoint("training/lstm/output/20s/model.pt")
    predictions = predictLecture(model, preprocessor, windows, info["ratingLevels"])

`windows` needs `lectureID`, `windowIndex`, `startSec`, `endSec` and the features, in windows of
`info["windowDurationSec"]` seconds. Each row gets `p0 ... p1`, `expectedAttention` (sum of p x level,
the main line) and `attentionStd` (the predicted spread of the students' answers, for the dashed
lines expected +- std; it is not the model's confidence).

Showing it in the application needs a separate integration (20 s windows and a distribution
instead of one number per window).
