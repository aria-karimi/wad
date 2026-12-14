import csv
import io
import json
import os
from pathlib import Path
from struct import Struct
from tempfile import NamedTemporaryFile, TemporaryDirectory

reportFields = ["eventId", "participantId", "value", "audioRelativeMs", "timingUncertaintyMs"]
promptedReportFields = ["eventId", "participantId", "promptGroupId", "value", "audioRelativeMs",
                        "timingUncertaintyMs", "responseLatencyMs"]
promptFields = ["promptGroupId", "participantId", "issuedRelativeMs", "displayedRelativeMs", "outcome"]
connectionFields = ["participantId", "event", "audioRelativeMs"]
wavHeader = Struct("<4sI4s4sIHHIIHHH4sII4sI")

def pcmHeader(totalBytes):
    if totalBytes <= 0 or totalBytes % 4 or totalBytes + wavHeader.size - 8 > 0xffffffff:
        raise ValueError("Invalid PCM data for a WAV file.")
    return wavHeader.pack(b"RIFF", totalBytes + wavHeader.size - 8, b"WAVE", b"fmt ", 18,
                          3, 1, 48000, 192000, 4, 32, 0, b"fact", 4, totalBytes // 4, b"data", totalBytes)

def savePrivateJson(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, prefix=path.stem + ".", suffix=".tmp",
                            encoding="utf-8", delete=False) as file:
        temporaryPath = Path(file.name)
        try:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        except OSError:
            temporaryPath.unlink(missing_ok=True)
            raise
    temporaryPath.replace(path)

class Storage:
    def __init__(self, root: Path, sessionId: str, pcm: bool = False, prompted: bool = False):
        self.path = root / sessionId
        self.audioPath = self.path / "audio.partial"
        self.audioHeaderBytes = wavHeader.size if pcm else 0
        self.audioBytes = 0
        self.audioComplete = False
        self.reportsPath = self.path / "reports.csv"
        self.reportFields = promptedReportFields if prompted else reportFields

    def initialize(self, metadata, connections):
        # Publish the directory only after all initial files have been written.
        destination = self.path
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent) as temporary:
            self.path = Path(temporary)
            try:
                self.saveTable("reports.csv", self.reportFields, [])
                self.saveConnections(connections, None)
                if metadata["mode"] == "prompted":
                    self.savePrompts([], None)
                self.saveSession(metadata)
                self.path.rename(destination)
            finally:
                self.path = destination

    def saveTable(self, name, fields, rows):
        path = self.path / name
        temporaryPath = path.with_suffix(".tmp")
        with temporaryPath.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(fields)
            writer.writerows(rows)
            file.flush()
            os.fsync(file.fileno())
        temporaryPath.replace(path)

    def saveConnections(self, connections, audioStart):
        self.saveTable("connections.csv", connectionFields, (
            (participantId, event, serverMs - audioStart if audioStart is not None else None)
            for participantId, event, serverMs in connections
        ))

    def savePrompts(self, prompts, audioStart):
        self.saveTable("prompts.csv", promptFields, (
            (prompt["promptGroupId"], prompt["participantId"], prompt["dispatchServerMs"] - audioStart,
             prompt["display"]["serverMs"] - audioStart if prompt["display"] else None, prompt["outcome"])
            for prompt in prompts
        ))

    def appendAudio(self, offset: int, data: bytearray):
        if offset < self.audioBytes and offset + len(data) <= self.audioBytes:
            with self.audioPath.open("rb") as file:
                file.seek(self.audioHeaderBytes + offset)
                if file.read(len(data)) == data:
                    return
        if self.audioComplete or offset != self.audioBytes:
            raise ValueError("Audio bytes do not match the server offset.")
        with self.audioPath.open("ab") as file:
            previousSize = file.tell()
            try:
                if not previousSize and self.audioHeaderBytes:
                    file.write(bytes(self.audioHeaderBytes))
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            except OSError:
                file.truncate(previousSize)
                raise
        self.audioBytes += len(data)

    def discardAudio(self):
        if self.audioComplete:
            raise ValueError("Audio is already complete.")
        self.audioPath.unlink(missing_ok=True)
        self.audioBytes = 0

    def finishBackup(self, audioFormat: str):
        # A phone export already contains its container header, including for PCM.
        with self.audioPath.open("rb") as file:
            header = file.read(wavHeader.size)
        if self.audioBytes <= wavHeader.size:
            raise ValueError("The audio file is too short.")
        if audioFormat == "pcm" or header.startswith(b"RIFF"):
            if header != pcmHeader(self.audioBytes - wavHeader.size):
                raise ValueError("Select the original WAV exported by the recorder.")
            extension = "wav"
        elif header.startswith(b"\x1aE\xdf\xa3"):
            extension = "webm" if b"webm" in header else "mka"
        elif header[4:8] == b"ftyp":
            extension = "m4a"
        elif header.startswith(b"OggS"):
            extension = "ogg"
        elif header.startswith((b"\xff\xf1", b"\xff\xf9")):
            extension = "aac"
        else:
            raise ValueError("Select a supported audio file exported by the recorder.")
        self.audioPath = self.audioPath.replace(self.path / f"audio.{extension}")
        self.audioComplete = True

    def finishAudio(self, totalBytes: int, mimeType: str):
        if totalBytes <= 0 or totalBytes != self.audioBytes:
            raise ValueError("Audio upload is incomplete.")
        if self.audioComplete:
            return
        if self.audioHeaderBytes:
            if mimeType != "audio/wav":
                raise ValueError("Invalid PCM data for a WAV file.")
            with self.audioPath.open("r+b") as file:
                file.write(pcmHeader(totalBytes))
                file.flush()
                os.fsync(file.fileno())
        extension = {"audio/webm": "webm", "video/webm": "webm",
                     "audio/mp4": "m4a", "video/mp4": "mp4",
                     "audio/ogg": "ogg", "audio/wav": "wav", "audio/aac": "aac"}.get(mimeType.split(";")[0], "audio")
        self.audioPath = self.audioPath.replace(self.path / f"audio.{extension}")
        self.audioComplete = True

    def saveSession(self, data: dict):
        path = self.path / "session.json"
        temporaryPath = path.with_suffix(".tmp")
        with temporaryPath.open("w", encoding="utf-8") as file:
            json.dump(data, file, indent=2, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        temporaryPath.replace(path)
        directoryFd = os.open(self.path, os.O_RDONLY)
        try:
            os.fsync(directoryFd)
        finally:
            os.close(directoryFd)

    def appendReport(self, row: dict):
        stream = io.StringIO(newline="")
        csv.DictWriter(stream, self.reportFields).writerow(row)
        with self.reportsPath.open("r+b") as file:
            offset = file.seek(0, os.SEEK_END)
            try:
                file.write(stream.getvalue().encode("utf-8"))
                file.flush()
                os.fsync(file.fileno())
            except OSError:
                file.seek(offset)
                file.truncate()
                raise
