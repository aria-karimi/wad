import asyncio
import secrets
import shutil
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4
from .scheduler import Scheduler
from .storage import Storage

def validId(value):
    try:
        return isinstance(value, str) and str(UUID(value, version=4)) == value
    except ValueError:
        return False

def number(value):
    return type(value) in (int, float) and abs(value) < 1e15

def lectureInfo(data):
    if not isinstance(data, dict):
        raise ValueError("Invalid lecture information.")
    info = {}
    for key in ("courseID", "lectureTopic", "lectureType", "sessionNotes"):
        value = data.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{key} must be text.")
        info[key] = (value or "").strip() or None
    attendance = data.get("estimatedAttendance")
    if attendance is not None and (type(attendance) is not int or attendance < 0):
        raise ValueError("Estimated attendance must be a non-negative whole number.")
    info["estimatedAttendance"] = attendance
    return info

def collectionSettings(mode, data):
    fields = {"minimumIntervalSec": (1000, "Minimum interval")}
    if mode == "prompted":
        fields.update(averagePromptIntervalMin=(60000, "Average time between prompts"),
                      responseTimeoutSec=(1000, "Response timeout"))
    settings = {}
    for key, (scale, label) in fields.items():
        value = data.get(key)
        if not number(value) or not 1 <= value * scale <= 2147483647:
            raise ValueError(f"{label} must be between 1 millisecond and 24.8 days.")
        settings[key] = value
    if mode == "prompted":
        count = data.get("participantsPerPrompt")
        if type(count) is not int or not number(count) or count < 1:
            raise ValueError("Participants per prompt must be a positive whole number.")
        vibrate = data.get("vibrateOnPrompt")
        if type(vibrate) is not bool:
            raise ValueError("Vibrate on prompt must be on or off.")
        settings.update(participantsPerPrompt=count, vibrateOnPrompt=vibrate)
    return settings

@dataclass
class Client:
    role: str
    clientId: str
    clockId: str
    queue: asyncio.Queue
    connected: bool = True
    synchronization: dict | None = None
    observer: bool = False

    def send(self, message):
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            self.connected = False

@dataclass
class Participant:
    participantId: str
    client: Client | None = None
    promptCount: int = 0
    lastPromptId: str | None = None
    outstanding: str | None = None
    lastTap: dict | None = None

class Session:
    def __init__(self, mode: str, config: dict, root: Path, owner: str, joinCode: str):
        self.mode = mode
        self.owner = owner
        startedAt = datetime.now(timezone.utc)
        self.sessionId = f"{startedAt:%Y-%m-%d_%H-%M-%S}_{uuid4().hex[:8]}"
        self.storage = Storage(root, self.sessionId, pcm=config["recording"]["format"] == "pcm",
                               prompted=mode == "prompted")
        self.metadata = {"sessionId": self.sessionId, "mode": mode, "owner": owner, "state": "waiting",
                         "audioFormat": config["recording"]["format"], "observerIds": [],
                         "uploadStatus": "pending", "uploadSource": "recorder",
                         "settingsHistory": [{"serverMs": self.now(), "settings": config[mode]}]}
        self.root = root
        recording = config["recording"]
        bitrate = 48000 * 32 if recording["format"] == "pcm" else recording["audioBitrate"]
        self.minimumBytes = bitrate / 8 * recording["expectedDurationMin"] * 60 * 2
        self.retentionStart = None
        self.joinCode = joinCode
        self.recorderToken = secrets.token_urlsafe(32)
        self.clients = {}
        self.observerInvites = {}
        self.observerReconnects = {}
        self.reconnects = {}
        self.participants = {}
        self.connections = []
        self.peakConnected = 0
        self.reportingParticipants = set()
        self.prompts = {}
        self.collectionPending = False
        self.handled = set()
        self.recorderId = None
        self.recorderClockId = None
        self.recorderStatus = {}
        self.audioStart = None
        self.stopRequestedMs = None
        self.recordingEnd = None
        self.reportCount = 0
        self.warnings = set()
        self.scheduler = Scheduler(config["prompted"], self)
        self.schedulerTask = None
        self.updateStats()

    @staticmethod
    def now():
        return time.monotonic_ns() / 1_000_000

    @property
    def state(self):
        return self.metadata["state"]

    @property
    def connectedCount(self):
        return sum(p.client is not None and p.client.connected for p in self.participants.values())

    @property
    def settingsHistory(self):
        return self.metadata["settingsHistory"]

    def transition(self, state: str, **data):
        metadata = {**self.metadata, **data, "state": state}
        if state == "starting" and self.state == "waiting":
            self.storage.initialize(metadata, self.connections)
        elif state != "waiting":
            self.storage.saveSession(metadata)
        if state == "finished" and self.state != "finished":
            self.retentionStart = time.monotonic()
        self.metadata = metadata

    def updateStats(self):
        self.metadata["participantStats"] = {
            "registered": len(self.participants), "reporting": len(self.reportingParticipants),
            "peakConnected": self.peakConnected
        }
        if self.mode == "prompted":
            prompts = self.prompts.values()
            outcomes = Counter(prompt["outcome"] for prompt in prompts)
            self.metadata["promptStats"] = {
                "groups": len({prompt["promptGroupId"] for prompt in prompts}),
                "issued": len(prompts), "displayed": sum(prompt["display"] is not None for prompt in prompts),
                **{key: outcomes[key] for key in ("answered", "expired", "undelivered", "interrupted")}
            }

    def saveCollection(self, *, connections=False, prompts=False):
        # A queued display or answer can revise an earlier timeout.
        self.updateStats()
        if self.state == "waiting":
            return
        warning = "Could not save collection logs. Check server storage."
        try:
            if connections or self.collectionPending:
                self.storage.saveConnections(self.connections, self.audioStart)
            if self.mode == "prompted" and (prompts or self.collectionPending):
                self.storage.savePrompts(self.prompts.values(), self.audioStart)
            self.storage.saveSession(self.metadata)
        except OSError:
            self.collectionPending = True
            self.warnings.add(warning)
        else:
            self.collectionPending = False
            self.warnings.discard(warning)

    def logConnection(self, participantId, event, nowMs):
        if self.state not in ("waiting", "starting", "recording"):
            return
        self.connections.append((participantId, event, nowMs))
        self.peakConnected = max(self.peakConnected, self.connectedCount)
        self.saveCollection(connections=True)

    def audioProgress(self):
        return {"status": self.metadata["uploadStatus"], "source": self.metadata["uploadSource"],
                "bytes": self.storage.audioBytes, "complete": self.storage.audioComplete,
                "file": self.storage.audioPath.name if self.storage.audioComplete else None}

    def cancelUpload(self):
        if self.state == "waiting" or self.metadata["uploadSource"] != "recorder":
            raise ValueError("No recorder upload is pending.")
        self.storage.discardAudio()
        self.transition(self.state, uploadStatus="failed")

    def observerIdentity(self, token):
        if not isinstance(token, str):
            return None, None
        observerId = self.observerReconnects.get(token)
        if self.state in ("stopping", "finished"):
            if observerId not in self.metadata["observerIds"]:
                return None, None
        elif not observerId:
            observerId = self.observerInvites.get(token)
            if observerId:
                token = secrets.token_urlsafe(32)
                self.observerReconnects[token] = observerId
        return observerId, token

    def connect(self, client: Client):
        key = client.role, client.clientId
        old = self.clients.get(key)
        if old:
            old.send({"type": "superseded"})
            old.connected = False
        self.clients[key] = client
        if client.role == "participant" and client.clientId in self.participants:
            nowMs = self.now()
            if old and self.state not in ("stopping", "finished"):
                self.connections.append((client.clientId, "disconnected", nowMs))
            self.participants[client.clientId].client = client
            self.logConnection(client.clientId, "connected", nowMs)
        self.scheduler.changed.set()

    def disconnect(self, client: Client):
        client.connected = False
        key = client.role, client.clientId
        if self.clients.get(key) is client:
            del self.clients[key]
        if client.role == "participant":
            participant = self.participants.get(client.clientId)
            if participant and participant.client is client:
                participant.client = None
                self.logConnection(client.clientId, "disconnected", self.now())
        self.scheduler.changed.set()

    def view(self, client: Client):
        nowMs = self.now()
        endMs = self.recordingEnd if self.recordingEnd is not None else nowMs
        if self.state == "finished" and self.recordingEnd is None and self.audioStart is not None:
            durationMs = self.recorderStatus.get("elapsedMs", 0)
            endMs = self.audioStart + (durationMs if number(durationMs) else 0)
        view = {
            "type": "state", "sessionId": self.sessionId, "mode": self.mode,
            "state": self.state, "serverMs": nowMs,
            "elapsedMs": max(0, endMs - self.audioStart) if self.audioStart is not None else 0
        }
        if client.role == "participant":
            participant = self.participants.get(client.clientId)
            view["registered"] = participant is not None
            view["settings"] = self.settingsHistory[-1]["settings"]
            view["settingsRevision"] = len(self.settingsHistory) - 1
            if participant and participant.lastTap:
                view["lastTap"] = participant.lastTap
            if self.state == "recording" and participant and participant.outstanding:
                prompt = self.prompts[participant.outstanding]
                view["prompt"] = self.promptView(prompt)
        elif client.role == "recorder":
            view["assigned"] = client.clientId == self.recorderId
            view["originalPage"] = client.clockId == self.recorderClockId
            view["upload"] = self.audioProgress()
        else:
            recorder = self.clients.get(("recorder", self.recorderId))
            recorderConnected = bool(recorder and recorder.connected)
            recorderReady = (
                recorderConnected and recorder.synchronization is not None
                and recorder.clockId == self.recorderClockId
                and self.recorderStatus.get("status") == "ready"
            )
            participants = [{
                "participantId": participant.participantId,
                "connected": bool(participant.client and participant.client.connected),
                "synchronization": self.syncSummary(participant.client)
            } for participant in self.participants.values()]
            connectedCount = sum(participant["connected"] for participant in participants)
            warnings = sorted(self.warnings)
            try:
                directory = self.root
                while not directory.exists() and directory != directory.parent:
                    directory = directory.parent
                freeBytes = shutil.disk_usage(directory).free
                if freeBytes < self.minimumBytes:
                    warnings.append("Low server storage. Free space is below twice the expected recording size.")
            except OSError:
                freeBytes = None
                warnings.append("Cannot check server storage.")
            minimumParticipants = self.scheduler.minimumParticipants()
            if self.mode == "prompted" and connectedCount < minimumParticipants:
                warnings.append(f"The target prompt rate needs at least {minimumParticipants} connected participants. "
                                "You can start anyway. Prompts may arrive less often.")
            if self.state in ("starting", "recording", "stopping") and not recorderConnected:
                warnings.append("Recorder disconnected. Check the phone before assuming recording has stopped.")
            if recorderConnected and self.state in ("starting", "recording", "stopping") and recorder.clockId != self.recorderClockId:
                warnings.append("Recorder page changed. Check the phone and recover the saved recording.")
            view.update({
                "participants": participants, "connectedCount": connectedCount,
                "owner": self.owner, "joinCode": self.joinCode, "lecturerID": self.metadata.get("lecturerID"),
                "lectureInfo": self.metadata.get("lectureInfo"),
                "reportCount": self.reportCount, "warnings": warnings, "freeBytes": freeBytes,
                "settings": self.settingsHistory[-1]["settings"], "minimumParticipants": minimumParticipants,
                "recorder": {
                    **self.recorderStatus, "connected": recorderConnected,
                    "ready": recorderReady, "synchronization": self.syncSummary(recorder), "upload": self.audioProgress()
                },
                "promptStats": self.metadata.get("promptStats", {})
            })
        return view

    @staticmethod
    def syncSummary(client: Client | None):
        return client.synchronization if client and client.connected else None

    def broadcast(self):
        for client in self.clients.values():
            if client.connected:
                client.send(self.view(client))

    def previewPromptCue(self):
        if self.mode != "prompted" or self.state != "waiting":
            raise ValueError("The visual cue preview is available before a prompted session starts.")
        count = 0
        for participant in self.participants.values():
            client = participant.client
            if client and client.connected:
                client.send({"type": "promptCuePreview"})
                count += client.connected
        return count

    @staticmethod
    def timing(value):
        fields = ("clockId", "clientMs", "serverMs", "uncertaintyMs")
        if not isinstance(value, dict) or not validId(value.get("clockId")) or any(
            not number(value.get(field)) or value[field] < 0 for field in fields[1:]
        ):
            raise ValueError("A synchronized event timestamp is required.")
        return {field: value[field] for field in fields}

    def synchronize(self, client, message):
        if client.role == "admin":
            return
        rttMs, uncertaintyMs = message.get("rttMs"), message.get("uncertaintyMs")
        if number(rttMs) and rttMs >= 0 and number(uncertaintyMs) and uncertaintyMs >= 0:
            client.synchronization = {"rttMs": rttMs, "uncertaintyMs": uncertaintyMs}
            self.scheduler.changed.set()
            self.broadcastAdmins()

    def broadcastAdmins(self):
        for client in self.clients.values():
            if client.role == "admin" and client.connected:
                client.send(self.view(client))

    def handle(self, client: Client, message: dict, receiptMs: float):
        eventId = message.get("eventId")
        data = message.get("data")
        kind = message.get("kind")
        if not validId(eventId) or not isinstance(data, dict):
            raise ValueError("Invalid event.")
        key = client.role, client.clientId, eventId
        if key in self.handled:
            if self.collectionPending:
                self.saveCollection()
            return
        if client.role == "participant":
            self.handleParticipant(client, eventId, kind, data, receiptMs)
        elif client.role == "admin":
            self.handleAdmin(kind, data, receiptMs)
        elif client.role == "recorder":
            self.handleRecorder(client, kind, data)
        self.handled.add(key)

    def handleAdmin(self, kind, data, nowMs):
        if kind == "start":
            if self.state in ("starting", "recording"):
                return
            if self.state != "waiting":
                raise ValueError("This session cannot be restarted.")
            lecturerID = data.get("lecturerID")
            if not isinstance(lecturerID, str) or not lecturerID.strip():
                raise ValueError("Enter the lecturer ID before starting.")
            recorder = self.clients.get(("recorder", self.recorderId))
            if not (recorder and recorder.connected and recorder.synchronization
                    and recorder.clockId == self.recorderClockId and self.recorderStatus.get("status") == "ready"):
                raise ValueError("Connect and prepare the recorder before starting.")
            self.transition("starting", lecturerID=lecturerID.strip(),
                            lectureInfo=lectureInfo(data.get("lectureInfo", {})))
        elif kind == "stop":
            if self.state in ("stopping", "finished"):
                return
            if self.state not in ("starting", "recording"):
                raise ValueError("The session has not started.")
            cutoff = nowMs - self.audioStart if self.audioStart is not None else None
            self.transition("stopping", reportingEndRelativeMs=cutoff)
            self.endReporting(nowMs)
            self.scheduler.changed.set()
        elif kind == "settings":
            if self.state not in ("waiting", "starting", "recording"):
                raise ValueError("Settings can only change during an open session.")
            settings = collectionSettings(self.mode, data)
            if settings != self.settingsHistory[-1]["settings"]:
                history = [*self.settingsHistory, {"serverMs": nowMs, "settings": settings}]
                self.transition(self.state, settingsHistory=history)
                if self.mode == "prompted":
                    self.scheduler.updateSettings(settings)
        else:
            raise ValueError("Unknown administrator event.")

    def updateRecorderProgress(self, client, data):
        if (client.role != "recorder" or client.clientId != self.recorderId
                or client.clockId != self.recorderClockId or self.state == "finished"):
            return
        self.recorderStatus.update({key: data[key] for key in ("elapsedMs", "bytes", "chunks")
                                    if number(data.get(key)) and data[key] >= 0})
        self.broadcastAdmins()

    def handleRecorder(self, client, kind, data):
        if kind == "recorderReady":
            if self.state != "waiting":
                raise ValueError("The session is already underway.")
            if data.get("clockId") != client.clockId:
                return
            other = self.clients.get(("recorder", self.recorderId))
            if self.recorderId not in (None, client.clientId) and other and other.connected:
                raise ValueError("Another recorder is already prepared.")
            self.recorderId, self.recorderClockId = client.clientId, client.clockId
            self.recorderStatus = {"status": "ready", "storage": data.get("storage")}
            return
        if kind == "recorderUnavailable":
            if (self.state == "waiting" and self.recorderId in (None, client.clientId)
                    and data.get("clockId") == client.clockId):
                self.recorderStatus["status"] = "error"
                if isinstance(data.get("reason"), str):
                    self.warnings.add(data["reason"])
            return
        if self.recorderId != client.clientId:
            raise ValueError("This device is not the assigned recorder.")

        if kind == "cancelUpload":
            self.cancelUpload()
        elif kind == "pauseUpload":
            if (self.state == "waiting" or self.metadata["uploadSource"] != "recorder"
                    or self.metadata["uploadStatus"] in ("failed", "complete") or type(data.get("paused")) is not bool):
                raise ValueError("This upload cannot be paused or resumed.")
            status = "uploading" if self.storage.audioBytes else "pending"
            self.transition(self.state, uploadStatus="paused" if data["paused"] else status)
        elif kind == "recorderStarted":
            stamp = self.timing(data.get("timing"))
            if (self.audioStart is not None or self.state not in ("starting", "stopping")
                    or stamp["clockId"] != self.recorderClockId):
                raise ValueError("Unexpected recording start.")
            uncertaintyMs = stamp["uncertaintyMs"]
            microphoneSettings = data.get("microphoneSettings")
            self.transition("recording" if self.state == "starting" else "stopping",
                            audioStartServerMs=stamp["serverMs"], audioStartUncertaintyMs=uncertaintyMs,
                            microphoneSettings=microphoneSettings)
            self.audioStart = stamp["serverMs"]
            self.saveCollection(connections=True)
            self.recorderStatus["status"] = "recording"
        elif kind == "recorderStopped":
            if self.state == "finished":
                return
            if self.state not in ("starting", "recording", "stopping"):
                raise ValueError("The recorder has no active session.")
            stamp = self.timing(data["timing"]) if data.get("timing") is not None else None
            recordingEnd = stamp["serverMs"] if stamp else None
            endTimes = [timeMs for timeMs in (recordingEnd, self.stopRequestedMs) if timeMs is not None]
            cutoff = min(endTimes) - self.audioStart if endTimes and self.audioStart is not None else None
            outcome = "interrupted" if data.get("status") == "interrupted" else "finished"
            reason = data.get("reason")
            details = {"finishReason": reason} if outcome == "interrupted" and isinstance(reason, str) else {}
            if outcome == "finished" and type(data.get("bytes")) is int and data["bytes"] > 0:
                details["recordedBytes"] = data["bytes"]
            if data.get("canUpload") is False:
                self.storage.discardAudio()
                details["uploadStatus"] = "failed"
            if stamp and self.audioStart is not None:
                details.update(audioEndRelativeMs=recordingEnd - self.audioStart,
                               audioEndUncertaintyMs=stamp["uncertaintyMs"] + self.metadata["audioStartUncertaintyMs"])
            self.transition("finished", recordingOutcome=outcome, reportingEndRelativeMs=cutoff, **details)
            self.recordingEnd = recordingEnd
            self.endReporting(min(endTimes) if endTimes else self.now())
            self.recorderStatus.update({key: data[key] for key in ("bytes", "chunks", "elapsedMs")
                                        if number(data.get(key)) and data[key] >= 0})
            self.recorderStatus["status"] = outcome
            if details:
                self.warnings.add(reason)
        elif kind == "recorderIssue":
            stamp = self.timing(data.get("timing"))
            reason = data.get("reason")
            if self.audioStart is not None and isinstance(reason, str):
                issue = {"audioRelativeMs": stamp["serverMs"] - self.audioStart, "reason": reason}
                self.transition(self.state, recordingIssues=[*self.metadata.get("recordingIssues", []), issue])
        else:
            raise ValueError("Unknown recorder event.")
        self.scheduler.changed.set()

    def handleParticipant(self, client, eventId, kind, data, receiptMs):
        participant = self.participants.get(client.clientId)
        if kind == "consent":
            if not participant:
                if self.state in ("stopping", "finished"):
                    raise ValueError("This session is closed to new participants.")
                self.participants[client.clientId] = Participant(client.clientId, client)
                if client.observer:
                    self.metadata["observerIds"].append(client.clientId)
                self.logConnection(client.clientId, "connected", receiptMs)
                self.scheduler.changed.set()
            return
        if not participant:
            raise ValueError("Consent is required.")
        if self.mode == "selfCaught" and kind == "attentionLapse":
            stamp = self.timing(data.get("timing"))
            if self.audioStart is None:
                raise ValueError("Invalid self-caught report.")
            revision = data.get("settingsRevision", len(self.settingsHistory) - 1)
            if type(revision) is not int or not 0 <= revision < len(self.settingsHistory):
                raise ValueError("Invalid settings version for this tap.")
            lastTap = participant.lastTap
            if lastTap:
                field = "clientMs" if stamp["clockId"] == lastTap["clockId"] else "serverMs"
                if stamp[field] - lastTap[field] < lastTap["cooldownMs"]:
                    raise ValueError("This tap was within the minimum interval.")
            self.saveReport(eventId, participant, 1, stamp)
            self.saveCollection()
            cooldownMs = self.settingsHistory[revision]["settings"]["minimumIntervalSec"] * 1000
            participant.lastTap = {**stamp, "eventId": eventId, "cooldownMs": cooldownMs}
        elif self.mode == "prompted" and kind in ("promptDisplayed", "promptAnswered"):
            self.handlePrompt(participant, eventId, kind, data, receiptMs)
        else:
            raise ValueError("Unknown participant event for this mode.")

    def saveReport(self, eventId, participant, value, stamp, **details):
        self.storage.appendReport({
            "eventId": eventId, "participantId": participant.participantId, "value": value,
            "audioRelativeMs": stamp["serverMs"] - self.audioStart,
            "timingUncertaintyMs": stamp["uncertaintyMs"] + self.metadata["audioStartUncertaintyMs"],
            **details
        })
        self.reportCount += 1
        self.reportingParticipants.add(participant.participantId)

    def eligibleParticipants(self, nowMs):
        eligible = []
        nextMs = None
        for participant in self.participants.values():
            client = participant.client
            if not client or not client.connected or client.synchronization is None or participant.outstanding:
                continue
            lastPrompt = self.prompts.get(participant.lastPromptId)
            eligibleMs = 0
            if lastPrompt:
                dispatchMs = lastPrompt["dispatchServerMs"]
                display = lastPrompt["display"]
                if display:
                    eligibleMs = max(dispatchMs, display["serverMs"] + display["uncertaintyMs"]) + self.scheduler.minimumMs
                elif lastPrompt["outcome"] == "undelivered":
                    eligibleMs = lastPrompt["displayDeadlineServerMs"] + max(self.scheduler.minimumMs, lastPrompt["responseTimeoutMs"])
                else:
                    eligibleMs = dispatchMs + self.scheduler.minimumMs
            if eligibleMs <= nowMs:
                eligible.append(participant)
            else:
                nextMs = min(nextMs, eligibleMs) if nextMs is not None else eligibleMs
        return eligible, nextMs

    @staticmethod
    def promptView(prompt):
        return {key: prompt[key] for key in (
            "promptId", "dispatchServerMs", "displayDeadlineServerMs", "responseDeadlineServerMs", "responseTimeoutMs", "display"
        )}

    def issuePrompts(self, participants, nowMs):
        groupId = str(uuid4())
        for participant in participants:
            promptId = str(uuid4())
            self.prompts[promptId] = {
                "promptId": promptId, "promptGroupId": groupId, "participantId": participant.participantId,
                "dispatchServerMs": nowMs, "displayDeadlineServerMs": nowMs + self.scheduler.timeoutMs,
                "responseTimeoutMs": self.scheduler.timeoutMs,
                "responseDeadlineServerMs": None, "display": None, "outcome": None
            }
            participant.lastPromptId = promptId
            participant.promptCount += 1
            participant.outstanding = promptId
        self.saveCollection(prompts=True)
        self.broadcast()

    def expirePrompts(self, nowMs):
        nextMs = None
        changed = False
        for participant in self.participants.values():
            if not participant.outstanding:
                continue
            prompt = self.prompts[participant.outstanding]
            deadlineMs = prompt["responseDeadlineServerMs"] or prompt["displayDeadlineServerMs"]
            if nowMs >= deadlineMs:
                prompt["outcome"] = self.unansweredOutcome(prompt, nowMs)
                participant.outstanding = None
                changed = True
            else:
                nextMs = min(nextMs, deadlineMs) if nextMs is not None else deadlineMs
        if changed:
            self.saveCollection(prompts=True)
            self.broadcast()
        return nextMs

    def endReporting(self, endMs):
        # An offline recorder can report an earlier stop after a prompt has timed out.
        self.stopRequestedMs = endMs
        self.joinCode = None
        self.observerInvites.clear()
        for prompt in self.prompts.values():
            if prompt["outcome"] != "answered":
                prompt["outcome"] = self.unansweredOutcome(prompt, endMs)
        for participant in self.participants.values():
            participant.outstanding = None
        if self.prompts or self.collectionPending:
            self.saveCollection(prompts=True)

    def unansweredOutcome(self, prompt, nowMs):
        deadlineMs = prompt["responseDeadlineServerMs"] or prompt["displayDeadlineServerMs"]
        if self.stopRequestedMs is not None and self.stopRequestedMs < deadlineMs:
            return "interrupted"
        if deadlineMs <= nowMs:
            return "expired" if prompt["display"] else "undelivered"

    def handlePrompt(self, participant, eventId, kind, data, receiptMs):
        promptId = data.get("promptId")
        prompt = self.prompts.get(promptId) if validId(promptId) else None
        if not prompt or prompt["participantId"] != participant.participantId:
            raise ValueError("Unknown prompt.")
        stamp = self.timing(data.get("timing"))
        if kind == "promptDisplayed":
            if prompt["display"]:
                raise ValueError("A display timestamp is already recorded.")
            if stamp["serverMs"] < prompt["dispatchServerMs"] - stamp["uncertaintyMs"] or stamp["serverMs"] > prompt["displayDeadlineServerMs"]:
                raise ValueError("Display outside the prompt window.")
            deadlineMs = stamp["serverMs"] + prompt["responseTimeoutMs"]
            prompt.update(display=stamp, responseDeadlineServerMs=deadlineMs)
            prompt["outcome"] = self.unansweredOutcome(prompt, receiptMs)
            if participant.outstanding is None and prompt["outcome"] is None:
                participant.outstanding = promptId
            elif participant.outstanding == promptId and prompt["outcome"] is not None:
                participant.outstanding = None
        else:
            value = data.get("value")
            display = prompt["display"]
            if not number(value) or value not in (0, .25, .5, .75, 1) or not display or prompt["outcome"] == "answered":
                raise ValueError("Invalid prompt response.")
            sameClock = stamp["clockId"] == display["clockId"]
            field = "clientMs" if sameClock else "serverMs"
            latencyMs = stamp[field] - display[field]
            if not 0 <= latencyMs <= prompt["responseTimeoutMs"]:
                raise ValueError("The response was outside the response window.")
            self.saveReport(eventId, participant, float(value), display,
                            promptGroupId=prompt["promptGroupId"], responseLatencyMs=latencyMs)
            prompt["outcome"] = "answered"
            if participant.outstanding == promptId:
                participant.outstanding = None
        self.saveCollection(prompts=True)
        self.scheduler.changed.set()
