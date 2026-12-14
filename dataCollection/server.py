import asyncio
import io
import json
import logging
import secrets
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
import qrcode
import qrcode.image.svg
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from .session import Client, Session, collectionSettings, number, validId

frontendPath = Path(__file__).with_name("frontend")
logger = logging.getLogger("wad.collection")

def createApp(mode: str | None, config: dict, recordingsPath: Path | None = None):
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
    tokens = {role: secrets.token_urlsafe(32) for role in ("admin", "recorder")}
    sessionConfig = {**config, "selfCaught": collectionSettings("selfCaught", config["selfCaught"]),
                     "prompted": collectionSettings("prompted", {"vibrateOnPrompt": True, **config["prompted"]})}
    root = recordingsPath or Path(__file__).with_name("recordings")
    sessions = {}
    schedulerTask = None
    clientConfig = {key: config[key] for key in ("connection", "synchronization", "recording")}
    heartbeatSec = config["connection"]["heartbeatIntervalSec"]

    def newSession(mode):
        session = Session(mode, sessionConfig, root)
        sessions[session.sessionId] = session
        return session

    def startScheduler(session):
        nonlocal schedulerTask
        if schedulerTask:
            schedulerTask.cancel()
        schedulerTask = asyncio.create_task(session.scheduler.run()) if session.mode == "prompted" else None

    @asynccontextmanager
    async def lifespan(app):
        host = config["server"]["host"]
        host = f"[{host}]" if ":" in host else host
        print(f"Administrator: http://{host}:{config['server']['port']}/admin#{tokens['admin']}", flush=True)
        if app.state.session:
            print(f"Session {app.state.session.sessionId}", flush=True)
            startScheduler(app.state.session)
        try:
            yield
        finally:
            if schedulerTask:
                schedulerTask.cancel()
                await asyncio.gather(schedulerTask, return_exceptions=True)

    def authorized(role, token):
        return (
            isinstance(token, str) and token.isascii()
            and secrets.compare_digest(token, tokens[role])
        )

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.session = newSession(mode) if mode is not None else None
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
    async def participantPage():
        return FileResponse(frontendPath / "participant.html")

    @app.get("/admin")
    async def adminPage():
        return FileResponse(frontendPath / "admin.html")

    @app.get("/recorder")
    async def recorderPage():
        return FileResponse(frontendPath / "recorder.html")

    def requireAdmin(request: Request):
        credential = request.headers.get("Authorization", "")
        if not credential.startswith("Bearer ") or not authorized("admin", credential[7:]):
            raise HTTPException(403, "Administrator access required.")

    @app.post("/sessions", status_code=201)
    async def createSession(data: dict, request: Request):
        requireAdmin(request)
        mode = data.get("mode")
        if mode not in modes:
            raise HTTPException(400, "Choose a collection mode.")
        current = app.state.session
        if data.get("sessionId") != (current.sessionId if current else None):
            raise HTTPException(409, "The current session changed. Reload the dashboard.")
        if current and current.state != "finished":
            raise HTTPException(409, "Finish the current session before creating the next one.")
        session = newSession(mode)
        app.state.session = session
        startScheduler(session)
        return {"sessionId": session.sessionId}

    def recordingSession(request: Request, sessionId: str):
        credential = request.headers.get("Authorization", "")
        if not credential.startswith("Bearer ") or not authorized("recorder", credential[7:]):
            raise HTTPException(403, "Assigned recorder access required.")
        session = sessions.get(sessionId)
        if not session:
            raise HTTPException(404, "Unknown session.")
        if session.recorderId is None or request.headers.get("X-Recorder-Id") != session.recorderId:
            raise HTTPException(403, "Assigned recorder access required.")
        return session

    @app.get("/recording/{sessionId}/audio")
    async def uploadedAudio(sessionId: str, request: Request):
        session = recordingSession(request, sessionId)
        return session.audioProgress()

    @app.put("/recording/{sessionId}/audio")
    async def appendAudio(sessionId: str, offset: int, request: Request):
        session = recordingSession(request, sessionId)
        if offset < 0 or session.state == "waiting":
            raise HTTPException(400, "Invalid audio upload offset or session state.")
        body = bytearray()
        async for block in request.stream():
            if len(body) + len(block) > config["recording"]["uploadBlockBytes"]:
                raise HTTPException(413, "Audio block is too large.")
            body.extend(block)
        if not body:
            raise HTTPException(400, "Audio block is empty.")
        if sha256(body).hexdigest() != request.headers.get("X-Audio-Sha256"):
            raise HTTPException(400, "Audio block checksum does not match.")
        try:
            session.storage.appendAudio(offset, body)
        except ValueError as error:
            raise HTTPException(409, str(error))
        return session.audioProgress()

    @app.post("/recording/{sessionId}/audio")
    async def finishAudio(sessionId: str, totalBytes: int, mimeType: str, request: Request):
        session = recordingSession(request, sessionId)
        if session.state != "finished":
            raise HTTPException(409, "Stop recording before finalizing the upload.")
        try:
            session.storage.finishAudio(totalBytes, mimeType)
        except ValueError as error:
            raise HTTPException(409, str(error))
        session.broadcast()
        return session.audioProgress()

    @app.post("/qr/{role}")
    async def qrCode(role: str, request: Request):
        requireAdmin(request)
        if role not in ("participant", "recorder"):
            raise HTTPException(404)
        body = await request.body()
        if len(body) > 2048:
            raise HTTPException(400, "URL is too long.")
        try:
            data = json.loads(body)
            url = data["url"]
            if not isinstance(url, str) or not url.isascii() or any(character.isspace() for character in url):
                raise ValueError
            parts = urlsplit(url)
            parts.port  # Validate an explicitly supplied port.
            if (not parts.hostname or parts.username is not None or parts.password is not None
                    or parts.path not in ("", "/") or parts.query or parts.fragment
                    or not (parts.scheme == "https" or (
                        parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1")
                    ))):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise HTTPException(400, "Enter the HTTPS application origin.")
        origin = f"{parts.scheme}://{parts.netloc}"
        link = f"{origin}/recorder#{tokens['recorder']}" if role == "recorder" else f"{origin}/"
        qr = qrcode.make(link, image_factory=qrcode.image.svg.SvgPathImage)
        svg = io.BytesIO()
        qr.save(svg)
        return {"url": link, "svg": svg.getvalue().decode()}

    def welcome(client, session):
        message = {"type": "welcome", "config": clientConfig, "sessionId": session.sessionId,
                   "clientId": client.clientId, "view": session.view(client)}
        if client.role == "admin":
            message["publicUrl"] = config["server"].get("publicUrl", "")
        return message

    async def sendMessages(ws, client, session):
        while True:
            message = await client.queue.get()
            if message["type"] == "clock":
                message["serverSendMs"] = session.now()
            await ws.send_json(message)
            if message["type"] == "superseded":
                await ws.close(code=4001)
                return

    async def readMessages(ws, client, session):
        while client.connected:
            message = await asyncio.wait_for(ws.receive_json(), heartbeatSec * 3)
            receiptMs = session.now()
            if not client.connected or not isinstance(message, dict):
                return
            kind = message.get("type")
            if kind == "heartbeat":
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
                    session.warnings.add("Server storage error. Pending events will retry.")
                    client.send({"type": "retry", "eventId": eventId})
                    session.broadcast()
                else:
                    client.send({"type": "ack", "eventId": eventId})
                    if message.get("kind") == "promptDisplayed":
                        session.broadcastAdmins()
                    else:
                        session.broadcast()
            else:
                client.send({"type": "error", "reason": "Unknown message."})

    @app.websocket("/ws")
    async def websocketRoute(ws: WebSocket):
        await ws.accept()
        session = sessions.get(ws.query_params.get("sessionId")) or app.state.session
        if session is None:
            await ws.send_json({"type": "noSession"})
            await ws.close()
            return
        client = None
        tasks = []
        try:
            await ws.send_json({"type": "session", "sessionId": session.sessionId})
            hello = await asyncio.wait_for(ws.receive_json(), heartbeatSec)
            if not isinstance(hello, dict):
                await ws.close(code=1008)
                return
            role = hello.get("role")
            if (hello.get("type") != "hello" or role not in ("participant", "admin", "recorder")
                    or not validId(hello.get("clientId")) or not validId(hello.get("clockId"))
                    or (role != "participant" and not authorized(role, hello.get("token")))):
                await ws.close(code=1008)
                return
            candidate = Client(role, hello["clientId"], hello["clockId"], asyncio.Queue(maxsize=128))
            original = session.clients.get(("recorder", candidate.clientId))
            if (role == "recorder" and session.state in ("starting", "recording", "stopping")
                    and original and original.connected and original.clockId == session.recorderClockId
                    and original.clockId != candidate.clockId):
                await ws.close(code=4002)
                return
            session.connect(candidate)
            client = candidate
            client.send(welcome(client, session))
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
