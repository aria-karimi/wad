import asyncio
import io
import json
import logging
import secrets
import shutil
import time
from collections import Counter
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
import qrcode
import qrcode.image.svg
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from zipstream import ZipStream
from .downloads import listRecordings, recordingFiles
from .session import Client, Session, collectionSettings, number, validId
from .auth import adminLogin, loadAdmins
from .storage import Storage, savePrivateJson, wavHeader

frontendPath = Path(__file__).with_name("frontend")
logger = logging.getLogger("wad.collection")
pendingUploads = ("pending", "uploading", "paused")

def qrImage(url: str):
    qr = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage)
    svg = io.BytesIO()
    qr.save(svg)
    return svg.getvalue()

def createApp(mode: str | None, config: dict, recordingsPath: Path | None = None, *, owner: str | None = None):
    modes = ("selfCaught", "prompted")
    if mode is not None and mode not in modes:
        raise ValueError("Unknown collection mode.")
    if config["recording"]["format"] not in ("compressed", "pcm"):
        raise ValueError('recording.format must be "compressed" or "pcm".')
    for section, keys in {
        "connection": ("heartbeatIntervalSec", "reconnectIntervalSec"),
        "synchronization": ("samples", "intervalSec"),
        "recording": ("audioBitrate", "chunkIntervalSec", "expectedDurationMin", "uploadBlockBytes")
    }.items():
        for key in keys:
            value = config[section][key]
            if not number(value) or value <= 0 or (key in ("samples", "audioBitrate", "uploadBlockBytes")
                                                   and type(value) is not int):
                raise ValueError(f"{section}.{key} must be positive and use the configured type.")
    port = config["server"]["port"]
    origins = {f"http://{host}:{port}" for host in ("127.0.0.1", "localhost", "[::1]")}
    publicUrl = config["server"].get("publicUrl", "").rstrip("/")
    if publicUrl:
        parts = urlsplit(publicUrl)
        if publicUrl not in origins and (parts.scheme != "https" or not parts.hostname or parts.username
                                         or parts.path or parts.query or parts.fragment):
            raise ValueError("Set server.publicUrl to the HTTPS application origin.")
        origins.add(publicUrl)
    storage = config["storage"]
    retention = storage["retentionHours"] * 3600
    lifetime = int(config["admin"]["loginHours"] * 3600)
    if retention <= 0 or lifetime <= 0:
        raise ValueError("Retention and login times must be positive.")
    sessionConfig = {**config, "selfCaught": collectionSettings("selfCaught", config["selfCaught"]),
                     "prompted": collectionSettings("prompted", {"vibrateOnPrompt": True, **config["prompted"]})}
    directory = recordingsPath.parent if recordingsPath else frontendPath.parent
    root = recordingsPath or directory / storage["recordingsPath"]
    observersPath = directory / storage["observersPath"]
    adminsPath = directory / storage["adminsPath"]
    if any(path.resolve().is_relative_to(frontendPath.resolve()) for path in (root, observersPath, adminsPath)):
        raise ValueError("Store recordings and private registries outside the frontend directory.")
    observers = json.loads(observersPath.read_text(encoding="utf-8")) if observersPath.exists() else {}
    if (not isinstance(observers, dict) or not all(validId(uid) for uid in observers.values())
            or len(set(observers.values())) != len(observers)):
        raise ValueError(f"Expected unique observer UUIDs in {observersPath}.")
    sessions = {}
    downloads = Counter()
    manualUploads = {}
    joinFailures = []
    participantUrl = publicUrl or f"http://127.0.0.1:{port}"
    participantQr = qrImage(participantUrl)
    if mode is not None:
        admins = loadAdmins(adminsPath)
        if owner is None and len(admins) == 1:
            owner = next(iter(admins))
        if owner not in admins:
            raise ValueError("Choose an existing administrator with --owner USERNAME or create a session after login.")
    clientConfig = {key: config[key] for key in ("connection", "synchronization", "recording")}
    heartbeatSec = config["connection"]["heartbeatIntervalSec"]

    def newSession(mode, owner):
        if any(session.owner == owner and session.state != "finished" for session in sessions.values()):
            raise HTTPException(409, "Finish or cancel your current session first.")
        usedCodes = {s.joinCode for s in sessions.values()}
        while True:
            code = f"{secrets.randbelow(1_000_000):06d}"
            if code not in usedCodes:
                break
        session = Session(mode, sessionConfig, root, owner, code)
        sessions[session.sessionId] = session
        if mode == "prompted":
            session.schedulerTask = asyncio.create_task(session.scheduler.run())
        return session

    def retire(session, reason):
        if session.schedulerTask:
            session.schedulerTask.cancel()
        if reason == "cancelled":
            session.joinCode = None
            session.metadata["state"] = reason
        del sessions[session.sessionId]
        for client in session.clients.values():
            client.send({"type": reason})

    async def cleanup():
        while True:
            await asyncio.sleep(min(heartbeatSec, retention))
            for sessionId, upload in list(manualUploads.items()):
                if time.monotonic() - upload["updated"] >= min(retention, 30 * heartbeatSec):
                    try:
                        setManualStatus(sessionId, "complete" if upload["storage"].audioComplete else "failed")
                    except OSError:
                        logger.exception("Could not clean up manual upload %s.", sessionId)
            for session in list(sessions.values()):
                if session.retentionStart is None or time.monotonic() - session.retentionStart < retention:
                    continue
                if session.sessionId in manualUploads:
                    continue
                if session.metadata["uploadStatus"] in pendingUploads:
                    try:
                        session.cancelUpload()
                    except OSError:
                        logger.exception("Could not discard expired audio for %s.", session.sessionId)
                        continue
                if session.collectionPending:
                    session.saveCollection()
                if not session.collectionPending:
                    retire(session, "expired")

    @asynccontextmanager
    async def lifespan(app):
        for path in root.glob("*/session.json"):
            try:
                recording = recordingFiles(root, path.parent.name)
                if not recording:
                    continue
                metadata, _, audio = recording
                interrupted = metadata.get("state") in ("starting", "recording", "stopping")
                if interrupted:
                    metadata.update(state="finished", recordingOutcome="interrupted",
                                    finishReason="Server restarted before recording finished.")
                    logger.warning("Interrupted recording at %s. Check the phone backup.", path.parent)
                partial = path.with_name("audio.partial")
                if interrupted or partial.exists() or metadata.get("uploadStatus") in pendingUploads:
                    metadata["uploadStatus"] = "complete" if audio else "failed"
                    savePrivateJson(path, metadata)
                    partial.unlink(missing_ok=True)
            except (ValueError, OSError):
                logger.exception("Could not check %s.", path)
        print(f"Administrator: http://127.0.0.1:{port}/admin", flush=True)
        if publicUrl:
            print(f"Public administrator page: {publicUrl}/admin", flush=True)
        if not adminsPath.exists():
            print("Create an administrator with python -m dataCollection.auth set USERNAME", flush=True)
        cleanupTask = asyncio.create_task(cleanup())
        if mode is not None:
            session = newSession(mode, owner)
            print(f"Session {session.sessionId} owned by {owner}", flush=True)
        try:
            yield
        finally:
            tasks = [cleanupTask, *(session.schedulerTask for session in sessions.values() if session.schedulerTask)]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for session in sessions.values():
                if session.state == "recording":
                    session.endReporting(session.now())
                elif session.collectionPending:
                    session.saveCollection()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    adminName = adminLogin(app, adminsPath, lifetime, origins)
    app.state.sessions = sessions

    @app.get("/static/admin.html")
    async def staticAdminPage():
        return RedirectResponse("/admin")

    app.mount("/static", StaticFiles(directory=frontendPath), name="static")

    @app.middleware("http")
    async def setHeaders(request: Request, callNext):
        response = await callNext(request)
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; connect-src 'self' ws: wss:; "
            "img-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.get("/")
    @app.get("/observer")
    async def participantPage():
        return FileResponse(frontendPath / "participant.html")

    @app.get("/qr")
    async def qrPage():
        return FileResponse(frontendPath / "qr.html")

    @app.get("/login")
    async def loginPage():
        return FileResponse(frontendPath / "login.html")

    @app.get("/admin")
    async def adminPage(request: Request):
        username = adminName(request)
        if not username:
            return RedirectResponse("/login", status_code=303)
        sessionId = request.query_params.get("sessionId")
        if sessionId and (sessionId not in sessions or sessions[sessionId].owner != username):
            return RedirectResponse("/admin", status_code=303)
        return FileResponse(frontendPath / "admin.html")

    @app.get("/recorder")
    async def recorderPage():
        return FileResponse(frontendPath / "recorder.html")

    def requireAdmin(request: Request):
        if (request.method != "GET" or "origin" in request.headers) and request.headers.get("origin") not in origins:
            raise HTTPException(403, "Invalid origin.")
        username = adminName(request)
        if not username:
            raise HTTPException(401, "Administrator login required.")
        return username

    def ownedSession(request, sessionId):
        username = requireAdmin(request)
        if not isinstance(sessionId, str) or sessionId not in sessions:
            raise HTTPException(404, "Unknown session.")
        session = sessions[sessionId]
        if session.owner != username:
            raise HTTPException(403, "Only the session owner can manage it.")
        return session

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

    @app.post("/observers", status_code=201)
    async def registerObserver(data: dict, request: Request):
        requireAdmin(request)
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise HTTPException(400, "Enter the observer's name.")
        name = name.strip()
        if any(existing.casefold() == name.casefold() for existing in observers):
            raise HTTPException(409, "That observer is already registered.")
        observerId = str(uuid4())
        savePrivateJson(observersPath, {**observers, name: observerId})
        observers[name] = observerId
        return {"observers": observers, "observerId": observerId}

    @app.get("/sessions")
    async def activeSessions(request: Request):
        username = requireAdmin(request)
        return {"username": username, "sessions": [
            {"sessionId": session.sessionId, "owner": session.owner, "mode": session.mode,
             "lecturerID": session.metadata.get("lecturerID"), "state": session.state,
             "connectedCount": session.connectedCount, "reportCount": session.reportCount}
            for session in sessions.values() if session.state != "finished"
        ]}

    @app.post("/sessions", status_code=201)
    async def createSession(data: dict, request: Request):
        username = requireAdmin(request)
        mode = data.get("mode")
        if mode not in modes:
            raise HTTPException(400, "Choose a collection mode.")
        session = newSession(mode, username)
        return {"sessionId": session.sessionId}

    @app.post("/sessions/{sessionId}/cancel")
    async def cancelSession(sessionId: str, request: Request):
        session = ownedSession(request, sessionId)
        if session.state != "waiting":
            raise HTTPException(409, "Only waiting sessions can be cancelled.")
        retire(session, "cancelled")
        return {"sessionId": sessionId}

    def recordingSession(request: Request, sessionId: str):
        session = sessions.get(sessionId)
        credential = request.headers.get("Authorization", "")
        if (not session or not session.recorderId or request.headers.get("X-Recorder-Id") != session.recorderId
                or not credential.isascii() or not secrets.compare_digest(
                    credential, "Bearer " + session.reconnects[("recorder", session.recorderId)])):
            raise HTTPException(403, "Assigned recorder access required.")
        return session

    @app.get("/recording/{sessionId}/audio")
    async def uploadedAudio(sessionId: str, request: Request):
        session = recordingSession(request, sessionId)
        return session.audioProgress()

    async def audioBlock(request):
        body = bytearray()
        async for block in request.stream():
            if len(body) + len(block) > config["recording"]["uploadBlockBytes"]:
                raise HTTPException(413, "Audio block is too large.")
            body.extend(block)
        if not body:
            raise HTTPException(400, "Audio block is empty.")
        if sha256(body).hexdigest() != request.headers.get("X-Audio-Sha256"):
            raise HTTPException(400, "Audio block checksum does not match.")
        return body

    def checkRecorderUpload(session):
        if session.metadata["uploadStatus"] == "paused":
            raise HTTPException(409, "The recorder upload is paused.")
        if (sessions.get(session.sessionId) is not session or session.metadata["uploadStatus"] == "failed"
                or session.metadata["uploadSource"] != "recorder"):
            raise HTTPException(409, "The recorder upload has ended.")

    @app.put("/recording/{sessionId}/audio")
    async def appendAudio(sessionId: str, offset: int, request: Request):
        session = recordingSession(request, sessionId)
        if offset < 0 or session.state == "waiting":
            raise HTTPException(400, "Invalid audio upload offset or session state.")
        body = await audioBlock(request)
        checkRecorderUpload(session)
        try:
            previousBytes = session.storage.audioBytes
            session.storage.appendAudio(offset, body)
            if session.metadata["uploadStatus"] == "pending":
                session.transition(session.state, uploadStatus="uploading")
            if session.retentionStart is not None and session.storage.audioBytes > previousBytes:
                session.retentionStart = time.monotonic()
        except ValueError as error:
            raise HTTPException(409, str(error))
        return session.audioProgress()

    @app.post("/recording/{sessionId}/audio")
    async def finishAudio(sessionId: str, totalBytes: int, mimeType: str, request: Request):
        session = recordingSession(request, sessionId)
        checkRecorderUpload(session)
        if session.state != "finished":
            raise HTTPException(409, "Stop recording before finalizing the upload.")
        if totalBytes != session.metadata.get("recordedBytes", totalBytes):
            raise HTTPException(409, "Audio size does not match the recording.")
        try:
            session.storage.finishAudio(totalBytes, mimeType)
            session.metadata["uploadStatus"] = "complete"
            session.saveCollection()
        except ValueError as error:
            raise HTTPException(409, str(error))
        session.broadcast()
        return session.audioProgress()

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
            session = ownedSession(request, sessionId)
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
        return {"uploadId": uploadId, "blockBytes": config["recording"]["uploadBlockBytes"]}

    @app.put("/recordings/{sessionId}/upload")
    async def uploadBackup(sessionId: str, offset: int, request: Request):
        username = requireAdmin(request)
        upload = manualUploads.get(sessionId)
        if not upload or upload["id"] != request.headers.get("X-Upload-Id"):
            raise HTTPException(409, "This upload is no longer active.")
        if upload["metadata"]["owner"] != username:
            raise HTTPException(403, "Only the recording owner can upload audio.")
        body = await audioBlock(request)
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

    @app.get("/participant.svg")
    async def participantQrImage():
        return Response(participantQr, media_type="image/svg+xml")

    @app.post("/qr/{role}")
    async def qrCode(role: str, data: dict, request: Request):
        if role not in ("recorder", "observer"):
            raise HTTPException(404)
        session = ownedSession(request, data.get("sessionId"))
        origin = data.get("url")
        if not isinstance(origin, str) or origin.rstrip("/") not in origins:
            raise HTTPException(400, "Use the configured public URL or local server address.")
        origin = origin.rstrip("/")
        if session.state in ("stopping", "finished"):
            raise HTTPException(409, "Choose an active session.")
        if role == "observer":
            observerId = data.get("observerId")
            if observerId not in observers.values():
                raise HTTPException(400, "Select a registered observer.")
            token = secrets.token_urlsafe(32)
            session.observerInvites[token] = observerId
        else:
            token = session.recorderToken
        link = f"{origin}/{role}?sessionId={session.sessionId}#{token}"
        return {"url": link, "svg": qrImage(link).decode()}

    def joinSession(code, address):
        # Only failed guesses count, since an entire lecture may share one IP.
        now = time.monotonic()
        joinFailures[:] = [(stamp, ip) for stamp, ip in joinFailures if now - stamp < 60]
        if len(joinFailures) >= 300 or sum(ip == address for _, ip in joinFailures) >= 10:
            return None, "Too many attempts. Please wait a minute and try again."
        if isinstance(code, str) and len(code) == 6:
            for session in sessions.values():
                if session.joinCode == code and session.state in ("waiting", "starting", "recording"):
                    return session, None
        joinFailures.append((now, address))
        return None, "Invalid code or session closed. Check the six digits and try again."

    def welcome(client, session):
        message = {"type": "welcome", "config": clientConfig, "sessionId": session.sessionId,
                   "clientId": client.clientId, "view": session.view(client)}
        if client.role == "admin":
            message["publicUrl"] = publicUrl
            message["participantUrl"] = participantUrl
            message["observers"] = observers
        return message

    async def sendMessages(ws, client, session):
        while True:
            message = await client.queue.get()
            if client.role == "admin" and adminName(ws) != session.owner:
                await ws.close(code=4003)
                return
            if message["type"] == "clock":
                message["serverSendMs"] = session.now()
            await ws.send_json(message)
            if message["type"] in ("cancelled", "expired", "superseded"):
                await ws.close(code=4001)
                return

    async def readMessages(ws, client, session):
        while client.connected:
            message = await asyncio.wait_for(ws.receive_json(), heartbeatSec * 3)
            receiptMs = session.now()
            if client.role == "admin" and adminName(ws) != session.owner:
                await ws.close(code=4003)
                return
            if session.sessionId not in sessions:
                continue
            if not client.connected or not isinstance(message, dict):
                return
            kind = message.get("type")
            if kind == "heartbeat":
                if session.collectionPending:
                    session.saveCollection()
                client.send({"type": "heartbeat", "serverMs": receiptMs})
                if client.role != "participant":
                    client.send(session.view(client))
            elif kind == "clock" and number(message.get("clientSendMs")) and validId(message.get("requestId")):
                client.send({"type": "clock", "requestId": message["requestId"], "serverReceiveMs": receiptMs})
            elif kind == "clockEstimate":
                session.synchronize(client, message)
            elif kind == "recorderProgress":
                session.updateRecorderProgress(client, message)
            elif kind == "promptCuePreview" and client.role == "admin":
                try:
                    count = session.previewPromptCue()
                except ValueError as error:
                    client.send({"type": "error", "reason": str(error)})
                else:
                    client.send({"type": "promptCuePreview", "count": count})
            elif kind == "event":
                eventId = message.get("eventId")
                try:
                    session.handle(client, message, receiptMs)
                except ValueError as error:
                    client.send({"type": "rejected", "eventId": eventId, "reason": str(error)})
                except OSError:
                    logger.exception("Could not save an event.")
                    if session.state == "waiting":
                        client.send({"type": "rejected", "eventId": eventId,
                                     "reason": "Could not start the session. Check server storage and try again."})
                        continue
                    session.warnings.add("Server storage error. Pending events will retry.")
                    client.send({"type": "retry", "eventId": eventId})
                    session.broadcast()
                else:
                    client.send({"type": "retry" if session.collectionPending else "ack", "eventId": eventId})
                    if message.get("kind") == "promptDisplayed":
                        session.broadcastAdmins()
                    else:
                        session.broadcast()
            else:
                client.send({"type": "error", "reason": "Unknown message."})

    @app.websocket("/ws")
    async def websocketRoute(ws: WebSocket):
        if ws.headers.get("origin") not in origins:
            await ws.close(code=1008)
            return
        await ws.accept()
        role = ws.query_params.get("role")
        username = adminName(ws) if role == "admin" else None
        if role == "admin" and not username:
            await ws.close(code=4003)
            return
        sessionId = ws.query_params.get("sessionId")
        if role == "participant" and sessionId is not None:
            await ws.close(code=1008)
            return
        client = None
        tasks = []
        try:
            if role != "participant":
                session = sessions.get(sessionId)
                if not session or (role == "admin" and session.owner != username):
                    await ws.send_json({"type": "expired"})
                    return
                await ws.send_json({"type": "session", "sessionId": sessionId})
            hello = await asyncio.wait_for(ws.receive_json(), heartbeatSec)
            if (not isinstance(hello, dict) or hello.get("type") != "hello" or hello.get("role") != role
                    or role not in ("admin", "participant", "observer", "recorder")
                    or not validId(hello.get("clockId"))):
                await ws.close(code=1008)
                return
            clientId = hello.get("clientId")
            token = hello.get("token")
            observer = role == "observer"
            if role == "participant":
                if not validId(clientId) or clientId in observers.values():
                    await ws.close(code=1008)
                    return
                if "code" in hello:
                    session, error = joinSession(hello["code"], ws.client.host)
                    if error:
                        await ws.send_json({"type": "joinError", "reason": error})
                        return
                    reconnectToken = secrets.token_urlsafe(32)
                    session.reconnects[(role, clientId)] = reconnectToken
                else:
                    sessionId = hello.get("sessionId")
                    session = sessions.get(sessionId) if isinstance(sessionId, str) else None
                    reconnectToken = session.reconnects.get((role, clientId)) if session else None
                    if (not reconnectToken or not isinstance(token, str) or not token.isascii()
                            or not secrets.compare_digest(token, reconnectToken)):
                        await ws.send_json({"type": "expired"})
                        return
            elif sessions.get(sessionId) is not session:
                await ws.send_json({"type": "expired"})
                return
            elif role == "admin":
                if adminName(ws) != session.owner:
                    await ws.close(code=4003)
                    return
            elif observer:
                role = "participant"
                clientId, reconnectToken = session.observerIdentity(token)
            elif validId(clientId):
                reconnectToken = session.reconnects.get((role, clientId))
                invited = token == session.recorderToken and session.state not in ("stopping", "finished")
                if (clientId in observers.values() or not isinstance(token, str)
                        or (token != reconnectToken and not invited)):
                    await ws.close(code=1008)
                    return
                if not reconnectToken:
                    reconnectToken = secrets.token_urlsafe(32)
                    session.reconnects[(role, clientId)] = reconnectToken
            if not validId(clientId):
                await ws.close(code=1008)
                return
            candidate = Client(role, clientId, hello["clockId"], asyncio.Queue(maxsize=128), observer=observer)
            original = session.clients.get(("recorder", candidate.clientId))
            if (role == "recorder" and session.state in ("starting", "recording", "stopping")
                    and original and original.connected and original.clockId == session.recorderClockId
                    and original.clockId != candidate.clockId):
                await ws.close(code=4002)
                return
            session.connect(candidate)
            client = candidate
            greeting = welcome(client, session)
            if role != "admin":
                greeting["reconnectToken"] = reconnectToken
            client.send(greeting)
            session.broadcast()
            tasks = [asyncio.create_task(sendMessages(ws, client, session)),
                     asyncio.create_task(readMessages(ws, client, session))]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, TimeoutError, ValueError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if client:
                session.disconnect(client)
                session.broadcast()
            try:
                await ws.close()
            except (RuntimeError, WebSocketDisconnect):
                pass

    return app
