import tempfile
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from api.analysis import getStatus, startInBackground
from api.live_analysis import getLiveStatus, listMicrophones, startLive, stopLive
from api.results_api import results

app = FastAPI()


@app.get("/api/live")
def live():
    # everything collected so far; the page asks for this every few seconds
    return results.getResults()


@app.get("/api/audio")
def audio():
    # the audio file of the recorded lecture, for the audio player on the page
    if results.audioPath is None:
        raise HTTPException(status_code=404, detail="No audio file for this lecture")
    return FileResponse(results.audioPath)


# ---------- Upload and analyze a recorded lecture ----------

UPLOAD_FOLDER = Path(tempfile.gettempdir()) / "wad_uploads"   # outside the repo, so git never sees it


@app.post("/api/upload")
async def upload(request: Request, filename: str):
    # the page sends the file itself as the request body, and its name in the address
    UPLOAD_FOLDER.mkdir(exist_ok=True)
    savedPath = UPLOAD_FOLDER / Path(filename).name
    savedPath.write_bytes(await request.body())   # take the whole file and save it
    return {"saved": True}


@app.post("/api/analyze")
def analyze(filename: str):
    # starts the analysis in the background and answers right away
    savedPath = UPLOAD_FOLDER / Path(filename).name
    if getLiveStatus()["state"] in ("starting", "running", "stopping"):
        raise HTTPException(status_code=409, detail="A live lecture is running. Please stop it first.")
    if not startInBackground(savedPath, Path(filename).stem):
        raise HTTPException(status_code=409, detail="Another lecture is being analyzed. Please wait until it finishes.")
    return {"started": True}


@app.get("/api/status")
def status():
    # how far the analysis is: state (running, done, failed) and percent
    return getStatus()


# ---------- Live lecture from the microphone ----------

@app.get("/api/microphones")
def microphones():
    # the microphones for the "Choose Microphone" list
    return listMicrophones()


@app.post("/api/live/start")
def liveStart(device: int | None = None):
    # starts recording and analyzing in the background (device: id from /api/microphones)
    if getStatus()["state"] == "running":
        raise HTTPException(status_code=409, detail="A recorded lecture is being analyzed. Please wait until it finishes.")
    if not startLive(device):
        raise HTTPException(status_code=409, detail="A live lecture is already running.")
    return {"started": True}


@app.post("/api/live/stop")
def liveStop():
    # stops the microphone; the audio captured so far is still analyzed
    return {"stopped": stopLive()}


@app.get("/api/live/status")
def liveStatus():
    # state (starting, running, stopping, done, failed), error and elapsed seconds
    return getLiveStatus()


@app.get("/")
def home():
    # the main address opens the home screen
    return RedirectResponse("/home.html")


# keep this last: serves the HTML/CSS/JS files from the frontend folder
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")