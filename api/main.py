from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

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


# keep this last: serves the HTML/CSS/JS files from the frontend folder
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")
