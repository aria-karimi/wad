import csv
import io
import json
import os
from pathlib import Path
from struct import Struct

reportFields = ["eventId", "participantId", "value", "audioRelativeMs", "timingUncertaintyMs"]
wavHeader = Struct("<4sI4s4sIHHIIHHH4sII4sI")

class Storage:
    def __init__(self, root: Path, sessionId: str, pcm: bool = False):
        self.path = root / sessionId
        self.path.mkdir(mode=0o700, parents=True)
        self.audioPath = self.path / "audio.partial"
        self.audioHeaderBytes = wavHeader.size if pcm else 0
        self.audioBytes = 0
        self.audioComplete = False
        self.reportsPath = self.path / "reports.csv"
        with self.reportsPath.open("w", newline="", encoding="utf-8") as file:
            csv.writer(file).writerow(reportFields)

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

    def finishAudio(self, totalBytes: int, mimeType: str):
        if totalBytes <= 0 or totalBytes != self.audioBytes:
            raise ValueError("Audio upload is incomplete.")
        if self.audioComplete:
            return
        if self.audioHeaderBytes:
            if mimeType != "audio/wav" or totalBytes % 4 or totalBytes + wavHeader.size - 8 > 0xffffffff:
                raise ValueError("Invalid PCM data for a WAV file.")
            header = wavHeader.pack(b"RIFF", totalBytes + wavHeader.size - 8, b"WAVE", b"fmt ", 18,
                                    3, 1, 48000, 192000, 4, 32, 0, b"fact", 4, totalBytes // 4, b"data", totalBytes)
            with self.audioPath.open("r+b") as file:
                file.write(header)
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
        csv.DictWriter(stream, reportFields).writerow(row)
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
