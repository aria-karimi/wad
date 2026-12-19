import tempfile
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from api.analysis import analyzeLecture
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
    # runs the whole pipeline on the uploaded file; answers only when it is finished
    savedPath = UPLOAD_FOLDER / Path(filename).name
    try:
        analyzeLecture(savedPath, Path(filename).stem)
    except Exception as error:
        print(f"Analysis failed: {error}", flush=True)
        raise HTTPException(status_code=500, detail=f"The analysis failed: {error}")
    return {"finished": True}


@app.get("/")
def home():
    # the main address opens the home screen
    return RedirectResponse("/home.html")


# keep this last: serves the HTML/CSS/JS files from the frontend folder
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")