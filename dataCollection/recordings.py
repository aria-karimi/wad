import asyncio
import csv
import json
import logging
import re
import shutil
import time
from collections import Counter
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from fastapi import Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from zipstream import ZipStream
from .storage import Storage, wavHeader

logger = logging.getLogger("wad.collection")
pendingUploads = ("pending", "uploading", "paused")
dataNames = ("session.json", "reports.csv", "prompts.csv", "connections.csv")
audioExtensions = ("wav", "webm", "mka", "m4a", "mp4", "ogg", "aac", "audio")

def recordingFiles(root: Path, sessionId: str):
    directory = root / sessionId
    if not re.fullmatch(r"[A-Za-z0-9_-]+", sessionId) or directory.is_symlink() or not directory.is_dir():
        return None
    files = {path.name: path for path in directory.iterdir() if not path.is_symlink() and path.is_file()}
    if "session.json" not in files:
        return None
    try:
        metadata = json.loads(files["session.json"].read_text(encoding="utf-8"))
    except ValueError:
        logger.warning("Unreadable session metadata for %s.", sessionId)
        return None
    if not isinstance(metadata, dict) or metadata.get("sessionId") != sessionId or metadata.get("state") == "waiting":
        return None
    data = [files[name] for name in dataNames if name in files]
    audio = [path for path in files.values() if path.stem in ("audio", sessionId)
             and path.suffix[1:] in audioExtensions and path.stat().st_size]
    return metadata, data, audio

def listRecordings(root: Path):
    recordings = []
    for directory in sorted(root.glob("*/"), reverse=True):
        sessionId = directory.name
        try:
            recording = recordingFiles(root, sessionId)
            if not recording:
                continue
            metadata, data, audio = recording
            names = {path.name for path in data}
            reports = None
            reporters = set()
            if "reports.csv" in names:
                with (directory / "reports.csv").open(newline="", encoding="utf-8") as file:
                    reports = 0
                    for row in csv.DictReader(file):
                        reports += 1
                        if row.get("participantId"):
                            reporters.add(row["participantId"])
            finished = metadata.get("state") == "finished"
            interrupted = metadata.get("recordingOutcome") == "interrupted"
            stats = metadata.get("participantStats")
            required = {"reports.csv"}
            if isinstance(stats, dict):
                required.add("connections.csv")
                if metadata.get("mode") == "prompted":
                    required.add("prompts.csv")
            if not finished:
                status = "Recording in progress"
            elif interrupted:
                status = "Interrupted"
            elif not audio or not required.issubset(names):
                status = "Incomplete"
            else:
                status = "Complete"
            recordings.append({
                "sessionId": sessionId, "owner": metadata.get("owner"), "lecturerID": metadata.get("lecturerID"),
                "durationMs": metadata.get("audioEndRelativeMs"), "reports": reports,
                "registered": stats.get("registered") if isinstance(stats, dict) else None,
                "reporters": len(reporters) if reports is not None else None,
                "status": status, "finished": finished,
                "uploadStatus": metadata.get("uploadStatus", "complete" if audio else "failed"),
                "uploadSource": metadata.get("uploadSource"),
                "audioBytes": sum(path.stat().st_size for path in audio)
            })
        except (OSError, ValueError, csv.Error):
            logger.exception("Could not read recording %s.", sessionId)
    return recordings

async def audioBlock(request, blockBytes):
    body = bytearray()
    async for block in request.stream():
        if len(body) + len(block) > blockBytes:
            raise HTTPException(413, "Audio block is too large.")
        body.extend(block)
    if not body:
        raise HTTPException(400, "Audio block is empty.")
    if sha256(body).hexdigest() != request.headers.get("X-Audio-Sha256"):
        raise HTTPException(400, "Audio block checksum does not match.")
    return body

def recordingRoutes(app, root, sessions, requireAdmin, retire, blockBytes):
    downloads = Counter()
    manualUploads = {}

    @app.get("/recordings")
    async def recordings(request: Request):
        username = requireAdmin(request)
        items = await asyncio.to_thread(listRecordings, root)
        for item in items:
            session = sessions.get(item["sessionId"])
            item["canManage"] = item["owner"] == username and item["finished"]
            if item["canManage"] and item["sessionId"] in manualUploads:
                item["uploadId"] = manualUploads[item["sessionId"]]["id"]
            item["canDelete"] = (item["canManage"] and item["uploadStatus"] in ("complete", "failed")
                                 and not (session and session.collectionPending))
        return items

    def ownedRecording(request, sessionId):
        username = requireAdmin(request)
        recording = recordingFiles(root, sessionId)
        if not recording:
            raise HTTPException(404, "Unknown recording.")
        metadata, _, audio = recording
        if metadata.get("owner") != username:
            raise HTTPException(403, "Only the recording owner can manage it.")
        if metadata.get("state") != "finished":
            raise HTTPException(409, "Finish the recording first.")
        return metadata, audio

    @app.post("/recordings/{sessionId}/delete")
    async def deleteRecording(sessionId: str, data: dict, request: Request):
        metadata, _ = ownedRecording(request, sessionId)
        session = sessions.get(sessionId)
        if (metadata.get("uploadStatus") in pendingUploads or sessionId in manualUploads
                or (session and session.collectionPending)):
            raise HTTPException(409, "Wait for recording and uploads to finish before deleting.")
        if downloads[sessionId]:
            raise HTTPException(409, "A download is in progress. Try again when it finishes.")
        if data.get("confirmed") is not True:
            raise HTTPException(400, "Confirm deletion of this recording.")
        try:
            shutil.rmtree(root / sessionId)
        except OSError:
            logger.exception("Could not delete recording %s.", sessionId)
            raise HTTPException(500, "Could not delete the recording. Check server storage.")
        if sessionId in sessions:
            retire(sessions[sessionId], "expired")
        return {"sessionId": sessionId}

    async def trackDownload(sessionId: str):
        # The ZIP reads the audio from disk as it streams.
        downloads[sessionId] += 1
        try:
            yield
        finally:
            downloads[sessionId] -= 1
            if not downloads[sessionId]:
                del downloads[sessionId]

    @app.get("/recordings/{sessionId}/download", dependencies=[Depends(trackDownload)])
    async def downloadRecording(sessionId: str, request: Request, audio: bool = True):
        requireAdmin(request)
        recording = recordingFiles(root, sessionId)
        if not recording:
            raise HTTPException(404, "Unknown recording.")
        metadata, data, audioFiles = recording
        if metadata.get("state") != "finished":
            raise HTTPException(409, "Finish the recording before downloading.")
        if audio and not audioFiles:
            raise HTTPException(409, "Audio is unavailable. Check the upload or download data only.")

        archive = ZipStream(sized=True)
        # Snapshot the small files together because late reports can still arrive.
        for path in data:
            archive.add(path.read_bytes(), f"{sessionId}/{path.name}")
        if audio:
            for path in audioFiles:
                archive.add_path(path, f"{sessionId}/{path.name}", recurse=False)
        suffix = "" if audio else "-data"
        return StreamingResponse(archive, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{sessionId}{suffix}.zip"',
            "Content-Length": str(len(archive))
        })

    def setManualStatus(sessionId, status):
        upload = manualUploads[sessionId]
        if status == "failed":
            upload["storage"].discardAudio()
        session = sessions.get(sessionId)
        if session:
            session.metadata.update(uploadSource="manual", uploadStatus=status)
            session.saveCollection()
            session.broadcast()
        else:
            upload["metadata"].update(uploadSource="manual", uploadStatus=status)
            upload["storage"].saveSession(upload["metadata"])
        if status != "uploading":
            del manualUploads[sessionId]

    @app.post("/recordings/{sessionId}/cancel-upload")
    async def cancelUpload(sessionId: str, data: dict, request: Request):
        metadata, audio = ownedRecording(request, sessionId)
        upload = manualUploads.get(sessionId)
        if audio or metadata.get("uploadStatus") not in pendingUploads:
            raise HTTPException(409, "No upload is pending.")
        if upload:
            if data.get("uploadId") != upload["id"]:
                raise HTTPException(409, "The upload changed. Refresh the recordings.")
            setManualStatus(sessionId, "failed")
        else:
            session = sessions.get(sessionId)
            if not session:
                raise HTTPException(409, "Recorder upload is no longer available.")
            session.cancelUpload()
            session.broadcast()
        return {"sessionId": sessionId}

    @app.post("/recordings/{sessionId}/upload")
    async def startBackup(sessionId: str, data: dict, request: Request):
        metadata, audio = ownedRecording(request, sessionId)
        if audio or metadata.get("uploadStatus", "failed") != "failed" or sessionId in manualUploads:
            raise HTTPException(409, "Only failed uploads can be recovered.")
        totalBytes = data.get("totalBytes")
        if type(totalBytes) is not int or totalBytes <= 0:
            raise HTTPException(400, "Select a nonempty audio file.")
        headerBytes = wavHeader.size if metadata.get("audioFormat") == "pcm" else 0
        if "recordedBytes" in metadata and totalBytes != metadata["recordedBytes"] + headerBytes:
            raise HTTPException(400, "The audio file size does not match this lecture. Check the phone backup.")
        session = sessions.get(sessionId)
        storage = session.storage if session else Storage(root, sessionId)
        storage.discardAudio()
        storage.audioHeaderBytes = 0
        uploadId = str(uuid4())
        manualUploads[sessionId] = {"id": uploadId, "metadata": metadata, "storage": storage,
                                    "totalBytes": totalBytes, "updated": time.monotonic()}
        try:
            setManualStatus(sessionId, "uploading")
        except OSError:
            del manualUploads[sessionId]
            raise HTTPException(500, "Could not start the upload. Check server storage.")
        return {"uploadId": uploadId, "blockBytes": blockBytes}

    @app.put("/recordings/{sessionId}/upload")
    async def uploadBackup(sessionId: str, offset: int, request: Request):
        username = requireAdmin(request)
        upload = manualUploads.get(sessionId)
        if not upload or upload["id"] != request.headers.get("X-Upload-Id"):
            raise HTTPException(409, "This upload is no longer active.")
        if upload["metadata"]["owner"] != username:
            raise HTTPException(403, "Only the recording owner can upload audio.")
        body = await audioBlock(request, blockBytes)
        if manualUploads.get(sessionId) is not upload:
            raise HTTPException(409, "This upload was cancelled.")
        storage = upload["storage"]
        try:
            if offset < 0 or offset + len(body) > upload["totalBytes"]:
                raise ValueError("Invalid audio block offset or size.")
            storage.appendAudio(offset, body)
            upload["updated"] = time.monotonic()
            if storage.audioBytes == upload["totalBytes"]:
                storage.finishBackup(upload["metadata"].get("audioFormat"))
                setManualStatus(sessionId, "complete")
        except ValueError as error:
            setManualStatus(sessionId, "failed")
            raise HTTPException(400, str(error))
        return {"bytes": storage.audioBytes, "complete": storage.audioComplete}

    def expireUploads(timeout):
        for sessionId, upload in list(manualUploads.items()):
            if time.monotonic() - upload["updated"] >= timeout:
                try:
                    setManualStatus(sessionId, "complete" if upload["storage"].audioComplete else "failed")
                except OSError:
                    logger.exception("Could not clean up manual upload %s.", sessionId)
        return manualUploads.keys()

    return expireUploads
