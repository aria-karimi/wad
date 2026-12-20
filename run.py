from shared.cudaRuntime import prepareCudaRuntime

# This is needed before the imports, in case cuda needs to be initialized.
if __name__ == "__main__":
    prepareCudaRuntime()

import argparse
from pathlib import Path
import uvicorn
from api.analysis import analyzeLecture
from api.main import app

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    # optional: without a file, the website starts at the home screen and lectures are uploaded there
    parser.add_argument("audioPath", type=Path, nargs="?")
    args = parser.parse_args()

    if args.audioPath is not None:
        analyzeLecture(args.audioPath)
        print("Results: http://127.0.0.1:8000/recorded/recorded.html", flush=True)

    uvicorn.run(app, host="127.0.0.1", port=8000)