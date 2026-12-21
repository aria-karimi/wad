"""
Random Forest trained on per-person min-max normalized ratings.

Same as training/normalized_random_forest (same features, model and test), but every
person's rating x becomes
    0.5 + (x - their average) / (their max - their min)
rounded to the nearest level, so each person's own range is stretched to the same spread.
People who always gave the same rating are left out. 0.5 = the person's usual attention.

Run from the repo root:
    python -m training.minmax_normalized_random_forest.train            # test + save
    python -m training.minmax_normalized_random_forest.train --use      # test + save + make it the demo model
"""

from pathlib import Path

from training.normalized_random_forest.train import main

if __name__ == "__main__":
    main(method="minmax",
         description="per-person min-max normalized: 0.5 + (x - average) / (max - min)",
         folder=Path(__file__).parent)