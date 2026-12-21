import asyncio
import io
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from math import ceil
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
import qrcode
import qrcode.image.svg
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from .recordings import audioBlock, pendingUploads, recordingFiles, recordingRoutes
from .session import Client, Session, collectionSettings, number, validId
from .auth import adminLogin, loadAdmins
from .storage import savePrivateJson

frontendPath = Path(__file__).with_name("frontend")
logger = logging.getLogger("wad.collection")
participantCookie = "wad_participant"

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
            manualUploads = expireUploads(min(retention, 30 * heartbeatSec))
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

    blockBytes = config["recording"]["uploadBlockBytes"]
    expireUploads = recordingRoutes(app, root, sessions, requireAdmin, retire, blockBytes)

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

    @app.post("/sessions/{sessionId}/finalize")
    async def finalizeInterrupted(sessionId: str, data: dict, request: Request):
        session = ownedSession(request, sessionId)
        if session.state != "stopping" or (session.recorder and session.recorder.connected):
            raise HTTPException(409, "Stop the session first and wait for the connected recorder.")
        if data.get("confirmed") is not True:
            raise HTTPException(400, "Confirm that the recorder is unavailable.")
        session.finishRecording({
            "status": "interrupted", "canUpload": False,
            "reason": "The owner finalized the lecture while the recorder was disconnected. Check the phone backup."
        })
        session.broadcast()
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
        body = await audioBlock(request, blockBytes)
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

    def participantSession(request, clientId):
        token = request.cookies.get(participantCookie)
        if not token or not token.isascii() or not validId(clientId):
            return None
        for session in sessions.values():
            saved = session.reconnects.get(("participant", clientId))
            if saved and secrets.compare_digest(saved, token):
                return session

    @app.post("/participant/join")
    async def joinSession(data: dict, request: Request, response: Response):
        origin = request.headers.get("origin")
        if origin not in origins:
            raise HTTPException(403, "Invalid origin.")
        clientId = data.get("clientId")
        if not validId(clientId) or clientId in observers.values():
            raise HTTPException(400, "Invalid participant ID.")
        current = participantSession(request, clientId)
        if current and current.state not in ("stopping", "finished"):
            raise HTTPException(409, "This browser has already joined a lecture. Reload the page to resume it.")

        # Only failed guesses count, since an entire lecture may share one IP.
        address = request.client.host
        code = data.get("code")
        now = time.monotonic()
        joinFailures[:] = [(stamp, ip) for stamp, ip in joinFailures if now - stamp < 60]
        if len(joinFailures) >= 300 or sum(ip == address for _, ip in joinFailures) >= 10:
            raise HTTPException(429, "Too many attempts. Please wait a minute and try again.")
        if isinstance(code, str) and len(code) == 6:
            for session in sessions.values():
                if session.joinCode == code and session.state in ("waiting", "starting", "recording"):
                    token = secrets.token_urlsafe(32)
                    session.reconnects[("participant", clientId)] = token
                    response.set_cookie(participantCookie, token, httponly=True, samesite="strict",
                                        secure=origin.startswith("https://"),
                                        max_age=ceil(config["recording"]["expectedDurationMin"] * 60 + retention))
                    return {"sessionId": session.sessionId}
        joinFailures.append((now, address))
        raise HTTPException(400, "Invalid code or session closed. Check the six digits and try again.")

    @app.post("/participant/finish")
    async def finishParticipation(data: dict, request: Request, response: Response):
        if request.headers.get("origin") not in origins:
            raise HTTPException(403, "Invalid origin.")
        session = participantSession(request, data.get("clientId"))
        if session and session.sessionId == data.get("sessionId") and session.state in ("stopping", "finished"):
            session.reconnects.pop(("participant", data["clientId"]))
            response.delete_cookie(participantCookie)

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
                client.send({"type": "heartbeat"})
                if client.role != "participant":
                    client.send(session.view(client))
            elif kind == "clock" and validId(message.get("requestId")):
                client.send({"type": "clock", "requestId": message["requestId"], "serverReceiveMs": receiptMs})
            elif kind == "clockEstimate":
                session.synchronize(client, message)
            elif kind == "recorderProgress":
                session.updateRecorderProgress(client, message)
            elif kind == "previewPrompt" and client.role == "admin":
                try:
                    count = session.previewPrompt()
                except ValueError as error:
                    client.send({"type": "error", "reason": str(error)})
                else:
                    client.send({"type": "previewPrompt", "count": count})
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

    async def authenticate(ws, hello):
        role = ws.query_params.get("role")
        sessionId = ws.query_params.get("sessionId")
        if (not isinstance(hello, dict) or hello.get("type") != "hello" or hello.get("role") != role
                or role not in ("admin", "participant", "observer", "recorder")
                or not validId(hello.get("clockId")) or (role == "participant" and sessionId is not None)):
            await ws.close(code=1008)
            return

        clientId = hello.get("clientId")
        session = sessions.get(sessionId)
        if role == "admin":
            username = adminName(ws)
            if not username:
                await ws.close(code=4003)
                return
            if session and session.owner != username:
                session = None
        elif role == "participant":
            session = participantSession(ws, clientId)
            # A reopened page has only the UUID and cookie. An existing tab stays bound to its lecture.
            if session and hello.get("sessionId") not in (None, session.sessionId):
                session = None
        if not session:
            await ws.send_json({"type": "expired"})
            return

        token = hello.get("token")
        reconnectToken = None
        observer = role == "observer"
        if observer:
            role = "participant"
            clientId, reconnectToken = session.observerIdentity(token)
        if not validId(clientId):
            await ws.close(code=1008)
            return
        if role == "recorder":
            reconnectToken = session.reconnects.get((role, clientId))
            invited = token == session.recorderToken and session.state not in ("stopping", "finished")
            if clientId in observers.values() or not (invited or (reconnectToken and token == reconnectToken)):
                await ws.close(code=1008)
                return
            original = session.recorder
            if (session.state in ("starting", "recording", "stopping") and original and original.connected
                    and original.clientId == clientId and original.clockId == session.recorderClockId
                    and original.clockId != hello["clockId"]):
                await ws.close(code=4002)
                return
            if not reconnectToken:
                reconnectToken = secrets.token_urlsafe(32)
                session.reconnects[(role, clientId)] = reconnectToken

        client = Client(role, clientId, hello["clockId"], asyncio.Queue(maxsize=128), observer=observer)
        return session, client, reconnectToken

    @app.websocket("/ws")
    async def websocketRoute(ws: WebSocket):
        if ws.headers.get("origin") not in origins:
            await ws.close(code=1008)
            return
        await ws.accept()
        client = None
        tasks = []
        try:
            hello = await asyncio.wait_for(ws.receive_json(), heartbeatSec)
            identity = await authenticate(ws, hello)
            if not identity:
                return
            session, client, reconnectToken = identity
            session.connect(client)
            greeting = welcome(client, session)
            if reconnectToken:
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
