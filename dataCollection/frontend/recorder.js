import {audioChecksum, byId, Connection, download, duration} from "./connection.js";
import {Clock} from "./clock.js";
import {PcmRecorder, pcmSampleRate, pcmBitDepth, maxPcmBytes, wavHeader} from "./pcm.js";

const connection = new Connection("recorder");
const clock = new Clock(connection);
const database = new Promise((resolve, reject) => {
    const request = indexedDB.open("wad-recordings", 1);
    request.onupgradeneeded = () => {
        const db = request.result;
        db.createObjectStore("recordings", {keyPath: "sessionId"});
        db.createObjectStore("chunks", {keyPath: ["sessionId", "index"]});
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
    request.onblocked = () => reject(new Error("Recording storage is blocked by another tab."));
});

let view;
let phase = "idle";
let stream;
let audioContext;
let pcmSource;
let recorder;
let wakeLock;
let wakeLockPending = false;

let startedClientMs;
let endedClientMs;
let stopReason;
let finalizing = false;
let recordingError;

let storageInfo;
let localRecording;
let archives = [];
let chunkIndex = 0;
let capturedBytes = 0;
let savedBytes = 0;
let savedChunks = 0;
let chunkWrites = Promise.resolve();
const failedChunks = new Map();

const upload = {state: "pending", progress: null, index: -1, controller: null, timer: null};

function showProblem(message) {
    byId("problem").textContent = message;
    byId("problem").hidden = !message;
}

async function transaction(stores, mode, action) {
    const db = await database;
    return new Promise((resolve, reject) => {
        const tx = mode === "readwrite" ? db.transaction(stores, mode, {durability: "strict"}) : db.transaction(stores);
        let result;
        tx.oncomplete = () => resolve(result?.result);
        tx.onabort = () => reject(tx.error || new Error("Recording storage transaction aborted."));
        try {
            result = action(tx);
        } catch (error) {
            reject(error);
            try {
                tx.abort();
            } catch {
                // A failed request may already have aborted the transaction.
            }
        }
    });
}

const sessionRange = sessionId => IDBKeyRange.bound([sessionId], [sessionId, []]);

function bytes(value) {
    if (!Number.isFinite(value)) return "Unavailable";
    return value < 1e6 ? `${value.toLocaleString()} bytes` : `${(value / 1e6).toFixed(1)} MB`;
}

function canUpload() {
    return upload.state === "pending" || upload.state === "uploading";
}

function setUploadState(state, message, retry = false) {
    upload.state = state;
    if (!canUpload()) {
        upload.controller?.abort();
        upload.progress = null;
    }
    const paused = state === "paused";
    byId("upload").textContent = message;
    byId("uploadControls").hidden = state === "failed" || state === "complete";
    byId("pauseUpload").hidden = !paused && state !== "uploading";
    byId("pauseUpload").textContent = paused ? "Resume upload" : "Pause upload";
    byId("retryUpload").hidden = !retry;
    byId("backupNotice").hidden = !retry && state !== "failed";
}

function syncUpload(progress) {
    if (progress.complete) return setUploadState("complete", "Complete");
    if (progress.source === "manual" || progress.status === "failed") {
        return setUploadState("failed", "Recorder upload ended · use the phone backup");
    }
    if (progress.status === "paused") return setUploadState("paused", "Paused · audio stays on this device");
    setUploadState(progress.status, `${bytes(progress.bytes)} saved on server`);
}

function updateUploadPanel() {
    if (!view.assigned || view.state === "waiting") return;
    byId("uploadPanel").hidden = false;
    const queued = connection.pending().findLast(item =>
        !item.rejected && (item.kind === "pauseUpload" || item.kind === "cancelUpload"));
    if (queued) {
        if (queued.kind === "cancelUpload") setUploadState("failed", "Upload stopped · waiting for server confirmation");
        else if (queued.data.paused) setUploadState("paused", "Paused · audio stays on this device");
        else setUploadState("resuming", "Waiting to resume upload…");
        return;
    }
    // During transfer the HTTP response has the latest offset and retry status.
    const transferring = view.upload.source === "recorder" && ["pending", "uploading"].includes(view.upload.status);
    if (canUpload() && transferring) return;
    syncUpload(view.upload);
}

async function audioRequest(method, query = "", body) {
    const headers = {Authorization: `Bearer ${connection.token}`, "X-Recorder-Id": connection.clientId};
    if (body) headers["X-Audio-Sha256"] = await audioChecksum(body);
    const timeout = AbortSignal.timeout(Math.ceil(connection.config.connection.heartbeatIntervalSec * 3000));
    const response = await fetch(`/recording/${connection.sessionId}/audio${query}`, {
        method, body, headers, signal: AbortSignal.any([timeout, upload.controller.signal])
    });
    if (!response.ok) throw new Error(`Audio upload returned HTTP ${response.status}.`);
    const progress = await response.json();
    upload.controller.signal.throwIfAborted();
    upload.progress = progress;
    syncUpload(progress);
}

async function uploadRecording() {
    if (upload.controller || !canUpload() || !view?.assigned || connection.sessionChanged || view.state === "waiting") return;
    upload.controller = new AbortController();
    const sessionId = connection.sessionId;
    try {
        if (!upload.progress) await audioRequest("GET");
        while (canUpload()) {
            const range = IDBKeyRange.bound([sessionId, upload.index], [sessionId, []], true);
            const [chunk] = await transaction(["chunks"], "readonly", tx => tx.objectStore("chunks").getAll(range, 1));
            if (!chunk || !canUpload()) break;
            const end = chunk.offset + chunk.blob.size;
            while (canUpload() && upload.progress.bytes < end) {
                if (upload.progress.bytes < chunk.offset) {
                    setUploadState(upload.state, "Earlier audio is missing from phone storage", true);
                    return;
                }
                const start = upload.progress.bytes - chunk.offset;
                const block = chunk.blob.slice(start, start + connection.config.recording.uploadBlockBytes);
                await audioRequest("PUT", `?offset=${upload.progress.bytes}`, block);
            }
            if (canUpload()) upload.index = chunk.index;
        }
        if (canUpload() && view.state === "finished") {
            const record = await transaction(["recordings"], "readonly", tx => tx.objectStore("recordings").get(sessionId));
            if (!canUpload()) return;
            if (record?.uploadBytes > 0 && upload.progress.bytes === record.uploadBytes) {
                const params = new URLSearchParams({totalBytes: record.uploadBytes, mimeType: record.mimeType});
                await audioRequest("POST", `?${params}`);
            } else if (!record?.uploadBytes) {
                setUploadState(upload.state, "Cannot finalize the upload · check the local recording", true);
            }
        }
    } catch {
        upload.progress = null;
        if (canUpload()) setUploadState(upload.state, "Waiting to retry · audio stays on this device", true);
    } finally {
        upload.controller = null;
    }
}

async function estimateStorage() {
    const estimate = await navigator.storage?.estimate?.();
    const availableBytes = estimate && Math.max(0, estimate.quota - estimate.usage);
    if (!Number.isFinite(availableBytes)) throw new Error("This browser could not estimate available recording storage.");
    const {format, audioBitrate, expectedDurationMin} = connection.config.recording;
    const bitrate = format === "pcm" ? pcmSampleRate * pcmBitDepth : audioBitrate;
    const minimumBytes = Math.ceil(bitrate / 8 * expectedDurationMin * 60 * 2);
    return {availableBytes, minimumBytes, persistent: await navigator.storage.persisted?.() || false};
}

function elapsedMs() {
    return startedClientMs === undefined ? 0 : (endedClientMs ?? performance.now()) - startedClientMs;
}

function progress() {
    return {elapsedMs: elapsedMs(), bytes: savedBytes, chunks: savedChunks};
}

function sendProgress() {
    connection.send({type: "recorderProgress", ...progress()});
}

function recordIssue(reason) {
    if (!localRecording?.start || phase !== "recording") return;
    const issue = {reason, timing: clock.stamp()};
    localRecording.issues ??= [];
    localRecording.issues.push(issue);
    chunkWrites = chunkWrites.then(() => { connection.event("recorderIssue", issue); });
}

function render() {
    byId("sessionId").textContent = connection.sessionId || "—";
    const format = connection.config?.recording.format;
    byId("audioFormat").textContent = format === "pcm" ? "48 kHz mono float PCM" : format ? "Compressed" : "—";
    const labels = {
        idle: !view ? "Waiting for connection" : view.state === "waiting" ? "Enable the microphone to prepare" :
            view.state === "finished" ? "Recording finished" : "Check the original recorder page",
        preparing: "Preparing microphone and storage",
        ready: "Microphone ready · waiting for administrator",
        starting: "Starting recording",
        recording: "Recording",
        stopping: "Saving final audio",
        finished: "Recording finished",
        error: "Recording needs attention"
    };
    byId("recorderStatus").textContent = labels[phase];
    byId("prepare").hidden = view?.state !== "waiting" || !["idle", "error"].includes(phase);
    byId("prepare").disabled = !connection.connected || !clock.estimate;
    byId("emergency").hidden = !["starting", "recording"].includes(phase);
    byId("recover").hidden = !view?.assigned || view.originalPage ||
        !["starting", "recording", "stopping"].includes(view.state) || !!recorder;
    byId("elapsed").textContent = duration(elapsedMs());
    byId("saved").textContent = `${bytes(savedBytes)} · ${savedChunks} chunks`;
    if (storageInfo) {
        byId("storage").textContent = `${bytes(storageInfo.availableBytes)} available · ${storageInfo.persistent
            ? "persistent storage granted" : "browser may reclaim storage"}`;
    }
    byId("screen").textContent = wakeLock && !wakeLock.released ? "Active" :
        navigator.wakeLock ? "Inactive" : "Unavailable";
}

async function lockScreen() {
    if (wakeLockPending || document.hidden || !navigator.wakeLock || (wakeLock && !wakeLock.released)) return;
    wakeLockPending = true;
    try {
        wakeLock = await navigator.wakeLock.request("screen");
        if (["finished", "error", "idle"].includes(phase)) await wakeLock.release();
        wakeLock.addEventListener("release", () => {
            render();
        });
    } catch {
        // Capture can continue without a screen wake lock.
    } finally {
        wakeLockPending = false;
        render();
    }
}

function releaseMicrophone() {
    for (const track of stream?.getTracks() ?? []) track.stop();
    if (audioContext) {
        void audioContext.close().catch(() => {});
        audioContext = null;
        pcmSource = null;
    }
    stream = null;
    if (wakeLock && !wakeLock.released) void wakeLock.release().catch(() => {});
}

async function prepare() {
    if (byId("prepare").disabled) return;
    phase = "preparing";
    render();
    showProblem("");
    const sessionId = connection.sessionId;
    try {
        const pcm = connection.config.recording.format === "pcm";
        if (!navigator.mediaDevices?.getUserMedia || (!pcm && !window.MediaRecorder)) {
            throw new Error("This browser needs a secure origin and microphone recording support.");
        }
        if (pcm) {
            if (!window.AudioContext || !window.AudioWorkletNode) {
                throw new Error("This browser cannot record 48 kHz mono float PCM. Use a supported browser or select compressed mode.");
            }
            audioContext = new AudioContext({sampleRate: pcmSampleRate});
            if (audioContext.sampleRate !== pcmSampleRate) throw new Error("The browser could not open a 48 kHz audio context.");
            void audioContext.resume().catch(() => {});
        }
        const requested = {channelCount: 1, autoGainControl: false, echoCancellation: false, noiseSuppression: false};
        const supported = navigator.mediaDevices.getSupportedConstraints();
        const audio = Object.fromEntries(Object.entries(requested).filter(([key]) => supported[key]));
        if (supported.channelCount) audio.channelCount = {exact: 1};
        try {
            stream = await navigator.mediaDevices.getUserMedia({audio, video: false});
        } catch (error) {
            if (!supported.channelCount || error.name !== "OverconstrainedError") throw error;
            audio.channelCount = 1;
            stream = await navigator.mediaDevices.getUserMedia({audio, video: false});
        }
        if (connection.sessionChanged) return releaseMicrophone();
        const track = stream.getAudioTracks()[0];
        await database;
        await navigator.storage?.persist?.().catch(() => false);
        storageInfo = await estimateStorage();
        if (storageInfo.availableBytes < storageInfo.minimumBytes) {
            throw new Error(`Free at least ${bytes(storageInfo.minimumBytes)} of browser storage and try again.`);
        }
        if (track.readyState !== "live" || track.muted || connection.sessionChanged || sessionId !== connection.sessionId) {
            throw new Error("Microphone or session changed during setup.");
        }
        track.addEventListener("mute", () => recordIssue("Microphone muted"));
        track.addEventListener("unmute", () => recordIssue("Microphone unmuted"));
        track.addEventListener("ended", () => {
            if (["starting", "recording", "stopping"].includes(phase)) {
                failRecording("The microphone track ended unexpectedly.");
            } else if (phase === "ready") {
                preparationFailed("The microphone track ended. Enable the microphone again.");
            }
        });
        if (pcm) await preparePcm();
        else chooseRecorder();
        const probeId = crypto.randomUUID();
        await transaction(["recordings"], "readwrite", tx => {
            const store = tx.objectStore("recordings");
            store.add({sessionId: probeId});
            store.delete(probeId);
        });
        if (track.readyState !== "live" || track.muted) throw new Error("Microphone is no longer available.");
        phase = "ready";
        connection.event("recorderReady", {clockId: connection.clockId, storage: storageInfo});
        void lockScreen();
    } catch (error) {
        if (connection.sessionChanged) return releaseMicrophone();
        preparationFailed(error.message);
    }
    render();
}

function preparationFailed(reason) {
    phase = "error";
    showProblem(reason);
    releaseMicrophone();
    connection.event("recorderUnavailable", {reason, clockId: connection.clockId});
    render();
}

function chooseRecorder() {
    if (connection.config.recording.format === "pcm") {
        return new PcmRecorder(audioContext, pcmSource, connection.config.connection.heartbeatIntervalSec * 1000);
    }
    const candidates = ["audio/webm;codecs=opus", "audio/mp4;codecs=mp4a.40.2", "audio/mp4", "audio/ogg;codecs=opus"];
    const audioBitsPerSecond = connection.config.recording.audioBitrate;
    for (const mimeType of candidates.filter(type => MediaRecorder.isTypeSupported(type))) {
        try {
            return new MediaRecorder(stream, {mimeType, audioBitsPerSecond});
        } catch {
            // Some browsers advertise a format that cannot be used with this stream.
        }
    }
    return new MediaRecorder(stream, {audioBitsPerSecond});
}

async function preparePcm() {
    const context = audioContext;
    pcmSource = context.createMediaStreamSource(stream);
    await context.audioWorklet.addModule(new URL("./pcmWorklet.js", import.meta.url));
    void context.resume().catch(() => {});
    context.addEventListener("statechange", () => recordIssue(`PCM audio processing: ${context.state}`));

    const probe = chooseRecorder();
    let probeTimeout;
    try {
        await new Promise((resolve, reject) => {
            probe.addEventListener("dataavailable", () => probe.stop(), {once: true});
            probe.addEventListener("stop", resolve, {once: true});
            probe.addEventListener("error", event => reject(event.error), {once: true});
            probe.start(100);
            probeTimeout = setTimeout(() => reject(new Error("The PCM microphone test did not finish.")),
                connection.config.connection.heartbeatIntervalSec * 2000);
        });
    } finally {
        clearTimeout(probeTimeout);
    }
}

async function beginRecording() {
    if (phase !== "ready") return;
    phase = "starting";
    render();
    try {
        storageInfo = await estimateStorage();
        if (storageInfo.availableBytes < storageInfo.minimumBytes) throw new Error("Insufficient storage to start recording.");
        if (stopReason || view.state === "stopping") {
            await finishRecording(null, stopReason || "administrator");
            return;
        }
        if (!stream?.getAudioTracks().some(track => track.readyState === "live")) {
            throw new Error("Microphone is no longer available.");
        }
        if (audioContext && audioContext.state !== "running") throw new Error("PCM audio processing was interrupted.");
        recorder = chooseRecorder();
        const {deviceId, groupId, ...microphoneSettings} = stream.getAudioTracks()[0].getSettings();
        const record = {
            sessionId: connection.sessionId, status: "starting", mimeType: recorder.mimeType, microphoneSettings
        };
        if (audioContext) record.rawPcm = true;
        await transaction(["recordings"], "readwrite", tx => tx.objectStore("recordings").add(record));
        localRecording = record;
        if (stopReason || view.state === "stopping") {
            await finishRecording(null, stopReason || "administrator");
            return;
        }

        let callBeforeMs;
        let callAfterMs;
        recorder.addEventListener("start", event => {
            const handlerMs = performance.now();
            const eventMs = event.timeStamp >= callBeforeMs && event.timeStamp <= handlerMs ? event.timeStamp : handlerMs;
            const startUpperMs = Math.max(callAfterMs, eventMs);
            startedClientMs = (callBeforeMs + startUpperMs) / 2;
            if (phase !== "stopping") phase = "recording";
            const timing = clock.stamp(startedClientMs);
            timing.uncertaintyMs += (startUpperMs - callBeforeMs) / 2;
            localRecording.start = timing;
            localRecording.status = "recording";
            localRecording.mimeType = recorder.mimeType;
            chunkWrites = chunkWrites.then(async () => {
                try {
                    await transaction(["recordings"], "readwrite", tx => tx.objectStore("recordings").put(localRecording));
                    connection.event("recorderStarted", {timing, microphoneSettings});
                } catch (error) {
                    failRecording(`Could not save recording start metadata. ${error.message}`);
                }
            });
            render();
        }, {once: true});
        recorder.addEventListener("dataavailable", storeChunk);
        recorder.addEventListener("stop", event => {
            const handlerMs = performance.now();
            endedClientMs = event.timeStamp >= (startedClientMs ?? callBeforeMs) && event.timeStamp <= handlerMs
                ? event.timeStamp : handlerMs;
            phase = "stopping";
            void finishRecording(clock.stamp(endedClientMs), stopReason || "unexpectedStop");
        }, {once: true});
        recorder.addEventListener("error", event => failRecording(event.error?.message || "MediaRecorder reported an error."));
        recorder.addEventListener("pause", () => recordIssue("Recording paused"));
        recorder.addEventListener("resume", () => recordIssue("Recording resumed"));
        callBeforeMs = performance.now();
        recorder.start(connection.config.recording.chunkIntervalSec * 1000);
        callAfterMs = performance.now();
        void lockScreen();
    } catch (error) {
        recordingError = error.message;
        await finishRecording(null, "startFailed");
    }
}

function storeChunk(event) {
    let blob = event.data;
    if (localRecording.rawPcm && capturedBytes + blob.size > maxPcmBytes) {
        blob = blob.slice(0, maxPcmBytes - capturedBytes, blob.type);
        failRecording("Recording reached the WAV size limit. The audio up to that point was kept.");
    }
    if (!blob.size) return;
    const chunk = {sessionId: connection.sessionId, index: chunkIndex++, offset: capturedBytes, blob};
    capturedBytes += chunk.blob.size;
    chunkWrites = chunkWrites.then(async () => {
        try {
            await transaction(["chunks"], "readwrite", tx => tx.objectStore("chunks").add(chunk));
            savedBytes += chunk.blob.size;
            savedChunks++;
            sendProgress();
            void uploadRecording();
        } catch (error) {
            failedChunks.set(chunk.index, chunk);
            failRecording(`Could not save an audio chunk. Keep this page open and download the audio. ${error.message}`);
        }
        render();
    });
}

function failRecording(message) {
    if (!recordingError) {
        recordingError = message;
        showProblem(message);
    }
    requestStop("recordingError");
}

function requestStop(reason) {
    stopReason ||= reason;
    if (recorder && recorder.state !== "inactive") {
        phase = "stopping";
        recorder.stop();
    } else if (phase === "ready") {
        void finishRecording(null, reason);
    }
    render();
}

async function finishRecording(timing, reason) {
    if (finalizing) return;
    finalizing = true;
    phase = "stopping";
    releaseMicrophone();
    await chunkWrites;
    if (reason === "unexpectedStop") recordingError ||= "Recording stopped unexpectedly.";
    if (localRecording) {
        Object.assign(localRecording, {
            status: recordingError ? "interrupted" : "finished", end: timing,
            reason: recordingError || reason, uploadBytes: failedChunks.size ? null : savedBytes
        });
        try {
            await transaction(["recordings"], "readwrite", tx => tx.objectStore("recordings").put(localRecording));
        } catch (error) {
            recordingError ||= `Final metadata could not be saved. Download the audio and timing JSON. ${error.message}`;
            Object.assign(localRecording, {status: "interrupted", reason: recordingError});
        }
    }
    phase = recordingError ? "error" : "finished";
    connection.event("recorderStopped", {
        status: recordingError ? "interrupted" : "finished", reason: recordingError || reason, timing, ...progress(),
        canUpload: !!localRecording?.uploadBytes
    });
    if (recordingError) showProblem(recordingError);
    await refreshArchives(connection.sessionId);
    render();
}

async function refreshArchives(preferredId = byId("archive").value) {
    try {
        archives = await transaction(["recordings"], "readonly", tx => tx.objectStore("recordings").getAll());
        if (localRecording) {
            archives = archives.filter(item => item.sessionId !== localRecording.sessionId);
            archives.push(localRecording);
        }
        archives.reverse();
        byId("archive").replaceChildren(...archives.map(record => new Option(record.sessionId, record.sessionId)));
        if (archives.some(record => record.sessionId === preferredId)) byId("archive").value = preferredId;
        updateArchive();
    } catch (error) {
        byId("archiveStatus").textContent = `Recording storage could not be opened. ${error.message}`;
    }
}

function canClear(sessionId) {
    if (sessionId !== connection.sessionId) return true;
    if (["starting", "recording", "stopping"].includes(phase)) return false;
    return view?.state === "finished" && ["complete", "failed"].includes(view.upload.status);
}

function updateArchive() {
    const record = archives.find(item => item.sessionId === byId("archive").value);
    const active = record?.sessionId === connection.sessionId && ["starting", "recording", "stopping"].includes(phase);
    const incomplete = record && ["starting", "recording"].includes(record.status);
    let status = "Save both files before clearing browser storage.";
    if (!record) status = localRecording ? "Downloads will be available when recording stops." : "No local recordings.";
    else if (active) status = "Recording is still in progress.";
    else if (incomplete) status = "This recording was interrupted. You can download the saved audio.";
    else if (!canClear(record.sessionId)) status = "Keep this backup until the upload finishes or is cancelled.";
    byId("archiveStatus").textContent = status;
    for (const id of ["archive", "archiveLabel"]) byId(id).hidden = !record;
    for (const id of ["audio", "metadata"]) byId(id).hidden = !record || active;
    byId("clear").hidden = !record || !canClear(record.sessionId);
}

async function readChunks(sessionId) {
    const range = sessionRange(sessionId);
    const chunks = await transaction(["chunks"], "readonly", tx => tx.objectStore("chunks").getAll(range));
    const chunkMap = new Map(chunks.map(chunk => [chunk.index, chunk]));
    for (const chunk of failedChunks.values()) {
        if (chunk.sessionId === sessionId) chunkMap.set(chunk.index, chunk);
    }
    return [...chunkMap.values()].sort((a, b) => a.index - b.index);
}

async function exportArchive(type) {
    try {
        const record = archives.find(item => item.sessionId === byId("archive").value);
        if (!record) throw new Error("Select a saved recording.");
        if (type === "metadata") {
            const {uploadBytes, ...data} = record;
            download(new Blob([JSON.stringify(data, null, 2)], {type: "application/json"}),
                `${record.sessionId}-recording.json`);
        } else {
            const chunks = await readChunks(record.sessionId);
            if (!chunks.length) throw new Error("No saved audio chunks are available.");
            const mimeType = chunks[0].blob.type || record.mimeType;
            const extension = {"audio/webm": "webm", "audio/x-matroska": "mka", "audio/mp4": "m4a", "video/mp4": "mp4",
                "audio/ogg": "ogg", "audio/wav": "wav", "audio/aac": "aac"}[mimeType.split(";")[0]] || "audio";
            const blobs = chunks.map(chunk => chunk.blob);
            if (record.rawPcm) {
                blobs.unshift(wavHeader(blobs.reduce((total, blob) => total + blob.size, 0)));
            }
            download(new Blob(blobs, {type: mimeType}), `${record.sessionId}.${extension}`);
        }
    } catch (error) {
        showProblem(error.message);
    }
}

connection.addEventListener("problem", ({detail}) => showProblem(detail));
connection.addEventListener("rejected", ({detail}) => {
    if (detail.kind === "pauseUpload" || detail.kind === "cancelUpload") updateUploadPanel();
    if (detail.kind === "recorderReady" && phase === "ready") {
        phase = "error";
        releaseMicrophone();
        render();
    }
});
connection.addEventListener("state", ({detail}) => {
    view = detail;
    updateUploadPanel();
    if (view.assigned && view.originalPage) {
        if (view.state === "starting" && phase === "ready") void beginRecording();
        if (["starting", "stopping"].includes(view.state) && phase === "error" && !localRecording) {
            recordingError = byId("problem").textContent || "Microphone unavailable.";
            void finishRecording(null, "startFailed");
        }
        const finalizedOffline = view.state === "finished" && ["starting", "recording", "ready"].includes(phase);
        if (view.state === "stopping" || finalizedOffline) requestStop("administrator");
    }
    if (view.state === "finished") void uploadRecording();
    updateArchive();
    render();
});
connection.addEventListener("ended", () => {
    clearInterval(upload.timer);
    if (view?.assigned && upload.state !== "complete" && view.state !== "waiting") {
        setUploadState("failed", "Upload no longer available");
    }
    if (["preparing", "ready"].includes(phase)) {
        phase = "idle";
        releaseMicrophone();
    }
    if (["starting", "recording"].includes(phase)) {
        showProblem("The server session ended. Use Emergency stop when done and download the phone backup.");
    } else {
        view = null;
    }
    render();
});
connection.addEventListener("disconnect", render);
connection.addEventListener("welcome", () => {
    sendProgress();
    clearInterval(upload.timer);
    upload.timer = setInterval(uploadRecording, connection.config.connection.reconnectIntervalSec * 1000);
});
window.addEventListener("online", uploadRecording);
clock.addEventListener("estimate", ({detail}) => {
    const {rttMs, uncertaintyMs} = detail;
    byId("clockStatus").textContent = `±${uncertaintyMs.toFixed(1)} ms estimate · RTT ${rttMs.toFixed(1)} ms`;
    render();
});
document.addEventListener("visibilitychange", () => {
    if (!document.hidden && ["ready", "recording", "starting"].includes(phase)) void lockScreen();
});
byId("prepare").addEventListener("click", prepare);
byId("retryUpload").addEventListener("click", uploadRecording);
byId("pauseUpload").addEventListener("click", () => {
    if (!["paused", "uploading"].includes(upload.state)) return;
    connection.event("pauseUpload", {paused: upload.state === "uploading"});
    updateUploadPanel();
});
byId("cancelUpload").addEventListener("click", () => {
    if (!confirm("Permanently cancel this upload and discard partial audio on the server? This leaves local recording and saved audio untouched.")) return;
    connection.event("cancelUpload");
    updateUploadPanel();
});
byId("emergency").addEventListener("click", () => requestStop("emergencyLocalStop"));
byId("recover").addEventListener("click", () => {
    if (!window.confirm("Confirm that the original recorder page has stopped. Saved chunks will remain available.")) return;
    const reason = "The original recorder page was interrupted. The audio end time is unknown.";
    connection.event("recorderStopped", {status: "interrupted", reason, canUpload: false});
});
byId("archive").addEventListener("change", updateArchive);
for (const type of ["audio", "metadata"]) {
    byId(type).addEventListener("click", () => exportArchive(type));
}
byId("clear").addEventListener("click", async () => {
    const sessionId = byId("archive").value;
    if (!sessionId || !canClear(sessionId)) return;
    if (!window.confirm(`Permanently clear ${sessionId} from this phone? Save both files first.`)) return;
    try {
        await transaction(["recordings", "chunks"], "readwrite", tx => {
            tx.objectStore("recordings").delete(sessionId);
            tx.objectStore("chunks").delete(sessionRange(sessionId));
        });
        if (localRecording?.sessionId === sessionId) localRecording = null;
        for (const [index, chunk] of failedChunks) {
            if (chunk.sessionId === sessionId) failedChunks.delete(index);
        }
        await refreshArchives();
    } catch (error) {
        showProblem(error.message);
    }
});
void refreshArchives();
setInterval(render, 500);
