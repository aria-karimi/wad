# Training the attention model

Everything needed to (re)train the model lives in this folder.
The trained model is saved to `prediction/model.joblib`, where the pipeline loads it.

## Folders

- `training_lecture_audios/` – WAV files of training lectures (not in git, see below)
- `test_lecture_audios/` – WAV files kept aside for testing (not in git)
- `training_data/` – one feature table CSV per training lecture (in git)
- `test_data/` – one feature table CSV per test lecture (in git)

**Audio files are too large for git, so they are not pushed.
Lecture audios must be added to `training_lecture_audios/` before running `make_training_data`.**


## Retrain on the existing CSVs (fast)

    python -m training.run

## Add new lectures

1. Convert each lecture to mono 16 kHz WAV and put it in `training_lecture_audios/`
   (or `test_lecture_audios/`):
       ffmpeg -i lecture.mp4 -ac 1 -ar 16000 training/training_lecture_audios/<name>.wav
2. Create the feature tables (slow, runs Whisper; finished lectures are skipped):
       python -m training.make_training_data
3. In `run.py`, use `realLectureTables(TRAINING_DATA)` and `realLectureTables(TEST_DATA)[0]`
   instead of the fake data, then run:
       python -m training.run
4. Check the printed cluster centres and `training/test_predictions.csv` look sensible.
5. Commit the new CSVs and `prediction/model.joblib`.

## Rules

- Only one person retrains at a time (`model.joblib` can't be merged).
- Retrain whenever a feature is added, renamed or switched off in `nlp/config.toml`.
- Use the scikit-learn version from `requirements.txt`, otherwise the model may not load.
- Never put test lectures in `training_data/`.