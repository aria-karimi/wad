from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from api.results_api import results

app = FastAPI()


@app.get("/api/live")
def live():
    # everything collected so far; the page asks for this every few seconds
    return results.getResults()


# keep this last: serves the HTML/CSS/JS files from the frontend folder
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")
