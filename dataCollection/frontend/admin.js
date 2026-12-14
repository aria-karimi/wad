import {audioChecksum, byId, Connection, duration} from "./connection.js";

const connection = new Connection("admin");
let activeTab = connection.sessionId ? "dashboard" : "sessions";
let ownedSessionId;
let loadingSessions = false;
let session;
let receivedMs;
let command;
let creatingSession = false;
let recorderQrUrl;
let observerBusy = false;
const observerSelect = byId("observerId");

function pairs(id, items) {
    const container = byId(id);
    container.replaceChildren(...items.flatMap(([label, value]) => {
        const term = document.createElement("dt");
        const description = document.createElement("dd");
        term.textContent = label;
        description.textContent = value;
        return [term, description];
    }));
}

function quality(sync) {
    if (!sync) return "Awaiting sync";
    return `±${sync.uncertaintyMs.toFixed(1)} ms estimate · RTT ${sync.rttMs.toFixed(1)} ms`;
}

function mb(bytes) {
    return Number.isFinite(bytes) ? `${(bytes / 1e6).toFixed(1)} MB` : "Unavailable";
}

function showProblem(message) {
    byId("problem").textContent = message;
    byId("problem").hidden = !message;
}

function showSettingsStatus(message) {
    byId("settingsStatus").textContent = message;
    byId("settingsStatus").hidden = !message;
}

async function post(path, data = {}) {
    const response = await fetch(path, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(data)
    });
    if (response.status === 401) location.replace("/login");
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Request failed.");
    return result;
}

async function uploadBackup(recording, file, status, action) {
    const path = `/recordings/${encodeURIComponent(recording.sessionId)}`;
    const name = file.name.match(/^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_[a-f0-9]{8}/)?.[0];
    if (name && name !== recording.sessionId) throw new Error("This backup belongs to a different lecture.");
    const {uploadId, blockBytes} = await post(path + "/upload", {totalBytes: file.size});
    const controller = new AbortController();
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.textContent = "Cancel upload";
    cancel.addEventListener("click", () => {
        if (confirm("Cancel this upload and discard the partial file?")) controller.abort();
    });
    action.replaceChildren(cancel);
    try {
        for (let offset = 0; offset < file.size; offset += blockBytes) {
            const block = file.slice(offset, offset + blockBytes);
            status.textContent = `Uploading audio · ${Math.floor(100 * offset / file.size)}%`;
            const response = await fetch(`${path}/upload?offset=${offset}`, {
                method: "PUT", body: block, signal: AbortSignal.any([controller.signal, AbortSignal.timeout(60000)]),
                headers: {"X-Upload-Id": uploadId, "X-Audio-Sha256": await audioChecksum(block)}
            });
            if (!response.ok) throw new Error((await response.json()).detail || "Audio upload failed.");
        }
    } catch (error) {
        await post(path + "/cancel-upload", {uploadId}).catch(() => {});
        if (!controller.signal.aborted) throw error;
    }
}

function recordingRow(recording) {
    const row = document.createElement("tr");
    const [date, time, id] = recording.sessionId.split("_");
    const label = row.insertCell();
    label.textContent = date;
    const details = document.createElement("small");
    details.textContent = time && id ? `${time.replaceAll("-", ":")} · ${id}` : "";
    label.append(details);
    row.insertCell().textContent = recording.owner || "—";
    row.insertCell().textContent = recording.lecturerID || "—";
    row.insertCell().textContent = Number.isFinite(recording.durationMs) ? duration(recording.durationMs) : "—";
    row.insertCell().textContent = recording.registered ??
        (recording.reporters === null ? "—" : `${recording.reporters} reporters`);
    row.insertCell().textContent = recording.reports ?? "—";
    const status = row.insertCell();
    status.textContent = recording.status;
    if (recording.status !== "Complete") status.className = "warnings";
    const pending = ["pending", "uploading", "paused"].includes(recording.uploadStatus);
    if (pending) status.append(` · Audio ${recording.uploadStatus}`);
    if (recording.uploadStatus === "failed") status.append(" · Upload failed. Download the audio and timing JSON from the phone.");
    if (recording.uploadSource === "manual" && recording.audioBytes) status.append(" · Audio restored manually");
    const downloads = row.insertCell();
    const action = row.insertCell();
    if (!recording.finished) {
        downloads.textContent = "Available after stop";
        return row;
    }
    const path = `/recordings/${encodeURIComponent(recording.sessionId)}`;
    if (recording.audioBytes) {
        const full = document.createElement("a");
        full.href = path + "/download";
        full.textContent = "Full ZIP";
        const size = document.createElement("small");
        size.textContent = `${mb(recording.audioBytes)} audio`;
        downloads.append(full, size);
    }
    const data = document.createElement("a");
    data.href = path + "/download?audio=false";
    data.textContent = "Data only";
    downloads.append(data);
    if (!recording.canManage) return row;
    if (pending) {
        const cancel = document.createElement("button");
        cancel.type = "button";
        cancel.textContent = "Cancel upload";
        cancel.addEventListener("click", async () => {
            if (!confirm(`Cancel the upload for ${recording.sessionId}? Partial audio will be removed. Keep the phone backup.`)) return;
            try {
                await post(path + "/cancel-upload", {uploadId: recording.uploadId});
                await loadRecordings();
            } catch (error) {
                byId("recordingsStatus").textContent = error.message;
            }
        });
        action.append(cancel);
    }
    if (recording.uploadStatus === "failed") {
        const upload = document.createElement("button");
        upload.type = "button";
        upload.textContent = "Upload audio";
        upload.addEventListener("click", () => {
            const input = document.createElement("input");
            input.type = "file";
            input.accept = "audio/*,.webm,.mp4,.mka,.audio";
            input.addEventListener("change", async () => {
                const file = input.files[0];
                if (!file || !confirm(`Use ${file.name} as the audio for ${recording.sessionId}?`)) return;
                action.textContent = "Starting…";
                try {
                    await uploadBackup(recording, file, status, action);
                    await loadRecordings();
                } catch (error) {
                    await loadRecordings();
                    byId("recordingsStatus").textContent = error.message;
                }
            });
            input.click();
        });
        action.append(upload);
    }
    if (recording.canDelete) {
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "danger";
        remove.textContent = "Delete";
        remove.addEventListener("click", async () => {
            if (!confirm(`Permanently delete recording ${recording.sessionId}?\n\n` +
                "This removes all audio and lecture data from the server and stops late reports. This cannot be undone.")) return;
            remove.disabled = true;
            try {
                await post(path + "/delete", {confirmed: true});
                await loadRecordings();
            } catch (error) {
                byId("recordingsStatus").textContent = error.message;
                remove.disabled = false;
            }
        });
        action.append(remove);
    }
    return row;
}

async function loadRecordings() {
    const refresh = byId("refreshRecordings");
    const status = byId("recordingsStatus");
    refresh.disabled = true;
    status.textContent = "Loading recordings…";
    byId("recordingsTable").hidden = true;
    try {
        const response = await fetch("/recordings");
        if (response.status === 401) return location.replace("/login");
        if (!response.ok) throw new Error("Could not load recordings.");
        const recordings = await response.json();
        byId("recordingsList").replaceChildren(...recordings.map(recordingRow));
        status.textContent = recordings.length ? "" : "No recordings yet.";
        byId("recordingsTable").hidden = !recordings.length;
    } catch (error) {
        status.textContent = error.message;
    } finally {
        refresh.disabled = false;
    }
}

function sessionRow(item) {
    const row = document.createElement("tr");
    for (const value of [item.lecturerID || "—", item.mode === "prompted" ? "Prompted" : "Self-caught",
        item.owner, item.state, item.connectedCount, item.reportCount]) {
        row.insertCell().textContent = value;
    }
    const action = row.insertCell();
    if (item.sessionId === ownedSessionId) {
        const manage = document.createElement("button");
        manage.type = "button";
        manage.textContent = "Manage";
        manage.addEventListener("click", () => showTab("dashboard"));
        action.append(manage);
    } else {
        action.textContent = "—";
    }
    return row;
}

async function loadSessions() {
    if (loadingSessions) return;
    loadingSessions = true;
    const status = byId("sessionsStatus");
    try {
        const response = await fetch("/sessions");
        if (response.status === 401) return location.replace("/login");
        if (!response.ok) throw new Error("Could not load sessions.");
        const {username, sessions} = await response.json();
        byId("account").textContent = `Signed in as ${username}`;
        ownedSessionId = sessions.find(item => item.owner === username)?.sessionId;
        byId("sessionsList").replaceChildren(...sessions.map(sessionRow));
        byId("sessionsTable").hidden = !sessions.length;
        status.textContent = sessions.length ? "" : "No active session.";
        byId("newSession").hidden = activeTab !== "sessions" || !!ownedSessionId;
        updateControls();
    } catch (error) {
        status.textContent = error.message;
    } finally {
        loadingSessions = false;
    }
}

const tabs = ["sessions", "dashboard", "recordings"];

function showTab(tab) {
    if (tab === "dashboard" && ownedSessionId && ownedSessionId !== connection.sessionId) {
        location.assign(`/admin?sessionId=${encodeURIComponent(ownedSessionId)}`);
        return;
    }
    activeTab = tab;
    for (const name of tabs) byId(name + "Tab").setAttribute("aria-pressed", String(name === tab));
    byId("sessionsPanel").hidden = tab !== "sessions";
    byId("newSession").hidden = true;
    byId("recordingsPanel").hidden = tab !== "recordings";
    byId("connection").hidden = tab !== "dashboard";
    updateControls();
    if (tab === "sessions") void loadSessions();
    if (tab === "recordings") void loadRecordings();
}

for (const tab of tabs) byId(tab + "Tab").addEventListener("click", () => showTab(tab));
setInterval(() => {
    if (activeTab === "sessions" && !document.hidden) void loadSessions();
}, 5000);
byId("refreshRecordings").addEventListener("click", loadRecordings);

byId("logout").addEventListener("click", async () => {
    try {
        await post("/logout");
        location.replace("/login");
    } catch (error) {
        showProblem(error.message);
    }
});

byId("cancel").addEventListener("click", async () => {
    if (!confirm("Cancel this waiting session and disconnect everyone?")) return;
    try {
        await post(`/sessions/${session.sessionId}/cancel`);
        location.replace("/admin");
    } catch (error) {
        showProblem(error.message);
    }
});

function updateControls() {
    byId("dashboard").hidden = activeTab !== "dashboard" || !session;
    byId("dashboardTab").disabled = !ownedSessionId && !connection.sessionId;
    byId("createSession").disabled = creatingSession || !!ownedSessionId;
    byId("participantAccess").hidden = !connection.connected || !session?.joinCode;
    byId("joinCode").textContent = session?.joinCode || "";
    const lecturerInput = byId("lecturerID");
    lecturerInput.disabled = !connection.connected || !!command || session?.state !== "waiting";
    byId("lectureInfo").disabled = lecturerInput.disabled;
    byId("start").disabled = lecturerInput.disabled || !lecturerInput.value.trim() || !session.recorder.ready;
    byId("stop").disabled = !connection.connected || !!command || !["starting", "recording"].includes(session?.state);
    byId("cancel").hidden = session?.state !== "waiting";
    byId("cancel").disabled = !connection.connected || !!command;
    byId("stop").hidden = session?.state === "waiting";
    byId("generate").disabled = !connection.connected || ["stopping", "finished"].includes(session?.state);
    if (["stopping", "finished"].includes(session?.state)) byId("links").hidden = true;
    observerSelect.disabled = observerBusy || !observerSelect.value;
    byId("newObserver").disabled = observerBusy || !connection.connected;
    byId("generateObserver").disabled = observerSelect.disabled || !connection.connected ||
        !["waiting", "starting", "recording"].includes(session?.state);
    byId("previewCue").disabled = !connection.connected || !!command ||
        session?.state !== "waiting" || !session.connectedCount;
    byId("settingsControls").disabled = !connection.connected || !!command ||
        !["waiting", "starting", "recording"].includes(session?.state);
}

function updateElapsed() {
    if (!session) return;
    const ticking = connection.connected && ["recording", "stopping"].includes(session.state) && session.elapsedMs > 0;
    byId("elapsed").textContent = duration(session.elapsedMs + (ticking ? performance.now() - receivedMs : 0));
}

function render() {
    const recorder = session.recorder;
    if (session.lecturerID) byId("lecturerID").value = session.lecturerID;
    if (session.lectureInfo) {
        for (const field of byId("lectureInfo").elements) {
            field.value = session.lectureInfo[field.id] ?? "";
        }
    }
    pairs("sessionSummary", [
        ["Session ID", session.sessionId],
        ["Mode", session.mode === "selfCaught" ? "Self-caught" : "Prompted"],
        ["State", session.state], ["Elapsed", ""], ["Reports", session.reportCount],
        ["Owner", session.owner], ["Server storage available", mb(session.freeBytes)]
    ]);
    byId("sessionSummary").children[7].id = "elapsed";
    updateElapsed();
    pairs("recorderSummary", [
        ["Connection", recorder.connected ? "Connected" : "Disconnected"],
        ["Status", recorder.status || "Waiting for microphone"],
        ["Ready to start", recorder.ready ? "Yes" : "No"],
        ["Clock", recorder.connected ? quality(recorder.synchronization) : "—"],
        ["Recorder elapsed", duration(recorder.elapsedMs || 0)],
        ["Audio saved on phone", mb(recorder.bytes)], ["Chunks saved", recorder.chunks ?? 0],
        ["Audio saved on server", recorder.upload.complete ? `${recorder.upload.file} · Complete` :
            recorder.upload.status === "failed" ? "Upload failed · download the phone backup" :
            recorder.upload.status === "paused" ? `${mb(recorder.upload.bytes)} · Paused` : mb(recorder.upload.bytes)],
        ["Free storage at setup", mb(recorder.storage?.availableBytes)]
    ]);
    byId("participantCount").textContent = `${session.connectedCount} connected · ${session.participants.length} registered`;
    updateObserverStatus();
    byId("participants").replaceChildren(...session.participants.map(participant => {
        const row = document.createElement("tr");
        for (const value of [
            participant.participantId, participant.connected ? "Connected" : "Disconnected",
            participant.connected ? quality(participant.synchronization) : "—"
        ]) row.insertCell().textContent = value;
        return row;
    }));
    const prompted = session.mode === "prompted";
    byId("promptPanel").hidden = !prompted;
    if (session.state !== "waiting") byId("previewStatus").textContent = "";
    byId("minimumIntervalLabel").textContent = prompted ? "Minimum time between prompts per person (seconds)" :
        "Minimum time between taps (seconds)";
    for (const field of document.querySelectorAll("[data-prompt-setting]")) {
        field.hidden = !prompted;
        field.querySelector("input").disabled = !prompted;
    }
    for (const [key, value] of Object.entries(session.settings)) {
        const input = byId(key);
        if (input.dataset.effective === String(value)) continue;
        if (input.type === "checkbox") input.checked = value;
        else input.value = value;
        input.dataset.effective = String(value);
    }
    pairs("promptSummary", [
        ["Participants needed for target rate", session.minimumParticipants],
        ...Object.entries(session.promptStats)
    ]);
    byId("warnings").replaceChildren(...session.warnings.map(message => {
        const item = document.createElement("li");
        item.textContent = message;
        return item;
    }));
    updateControls();
}

connection.addEventListener("state", ({detail}) => {
    session = detail;
    receivedMs = performance.now();
    render();
});
connection.addEventListener("status", updateControls);
connection.addEventListener("problem", ({detail}) => showProblem(detail));
for (const type of ["ack", "rejected"]) {
    connection.addEventListener(type, ({detail}) => {
        if (detail.kind === "settings") showSettingsStatus(type === "ack" ? "Settings applied." : "");
        if (detail.eventId === command) command = null;
        updateControls();
    });
}

byId("newSessionForm").addEventListener("submit", async event => {
    event.preventDefault();
    if (byId("createSession").disabled) return;
    creatingSession = true;
    updateControls();
    showProblem("");
    try {
        const {sessionId} = await post("/sessions", {mode: byId("collectionMode").value});
        location.assign(`/admin?sessionId=${encodeURIComponent(sessionId)}`);
    } catch (error) {
        showProblem(error.message);
        creatingSession = false;
        updateControls();
    }
});

byId("lecturerID").addEventListener("input", updateControls);
for (const kind of ["start", "stop"]) {
    byId(kind).addEventListener("click", () => {
        showProblem("");
        const data = {};
        if (kind === "start") {
            const attendance = byId("estimatedAttendance");
            if (!attendance.checkValidity()) {
                byId("lectureDetails").open = true;
                attendance.reportValidity();
                return;
            }
            data.lecturerID = byId("lecturerID").value.trim();
            data.lectureInfo = {};
            for (const field of byId("lectureInfo").elements) {
                data.lectureInfo[field.id] = field.type === "number"
                    ? (field.value ? field.valueAsNumber : null) : field.value.trim() || null;
            }
        }
        command = connection.event(kind, data);
        updateControls();
    });
}
byId("settingsForm").addEventListener("submit", event => {
    event.preventDefault();
    showProblem("");
    showSettingsStatus("");
    const settings = {};
    for (const key of Object.keys(session.settings)) {
        const input = byId(key);
        settings[key] = input.type === "checkbox" ? input.checked : input.valueAsNumber;
    }
    command = connection.event("settings", settings);
    updateControls();
});
byId("previewCue").addEventListener("click", () => {
    showProblem("");
    byId("previewStatus").textContent = "";
    connection.send({type: "promptCuePreview"});
});
connection.addEventListener("promptCuePreview", ({detail: {count}}) => {
    byId("previewStatus").textContent = count
        ? `Preview sent to ${count} connected ${count === 1 ? "participant" : "participants"}.`
        : "No connected participants received the preview.";
});
connection.addEventListener("welcome", ({detail}) => {
    byId("account").textContent = `Signed in as ${detail.view.owner}`;
    byId("participantLink").href = detail.participantUrl;
    byId("participantLink").textContent = detail.participantUrl;
    const input = byId("publicUrl");
    if (!input.value) input.value = detail.publicUrl || location.origin;
    listObservers(detail.observers);
});

function listObservers(observers, selected = observerSelect.value) {
    const options = Object.entries(observers).sort(([a], [b]) => a.localeCompare(b))
        .map(([name, id]) => new Option(name, id));
    observerSelect.replaceChildren(...options);
    if (!options.length) observerSelect.add(new Option("No observers registered", ""));
    if (options.some(option => option.value === selected)) observerSelect.value = selected;
}

function hideObserverCode() {
    if (!byId("observerCode").hidden) {
        URL.revokeObjectURL(byId("observerQr").src);
        byId("observerLink").removeAttribute("href");
        byId("observerCode").hidden = true;
    }
}

function updateObserverStatus() {
    const closed = ["stopping", "finished"].includes(session.state);
    if (closed) hideObserverCode();
    const participant = session.participants.find(person => person.participantId === observerSelect.value);
    const name = observerSelect.selectedOptions[0]?.text;
    const status = participant ? (participant.connected ? "Connected" : "Disconnected") :
        closed ? "Did not join" : "Waiting to join";
    byId("observerStatus").textContent = observerSelect.value ? `${name} · ${status}` : "";
}

async function requestQr(role, details = {}) {
    return post(`/qr/${role}`, {sessionId: session.sessionId, url: byId("publicUrl").value.trim(), ...details});
}

function showObserverForm(show) {
    byId("observerForm").hidden = !show;
    byId("newObserver").setAttribute("aria-expanded", String(show));
    byId("newObserver").textContent = show ? "Cancel" : "Register new";
    byId("observerError").hidden = true;
    if (show) byId("observerName").focus();
}

observerSelect.addEventListener("change", () => {
    hideObserverCode();
    showObserverForm(false);
    updateObserverStatus();
});
byId("publicUrl").addEventListener("input", hideObserverCode);
byId("newObserver").addEventListener("click", () => {
    hideObserverCode();
    showObserverForm(byId("observerForm").hidden);
});
byId("observerForm").addEventListener("submit", async event => {
    event.preventDefault();
    if (observerBusy) return;
    observerBusy = true;
    updateControls();
    try {
        const result = await post("/observers", {name: byId("observerName").value.trim()});
        hideObserverCode();
        listObservers(result.observers, result.observerId);
        byId("observerForm").reset();
        showObserverForm(false);
        updateObserverStatus();
    } catch (error) {
        byId("observerError").textContent = error.message;
        byId("observerError").hidden = false;
    } finally {
        observerBusy = false;
        updateControls();
    }
});
byId("generateObserver").addEventListener("click", async () => {
    observerBusy = true;
    hideObserverCode();
    showObserverForm(false);
    updateControls();
    try {
        const {url, svg} = await requestQr("observer", {observerId: observerSelect.value});
        if (["stopping", "finished"].includes(session.state)) return;
        byId("observerQr").src = URL.createObjectURL(new Blob([svg], {type: "image/svg+xml"}));
        byId("observerLink").href = url;
        byId("observerCode").hidden = false;
    } catch (error) {
        byId("observerError").textContent = error.message;
        byId("observerError").hidden = false;
    } finally {
        observerBusy = false;
        updateControls();
    }
});
byId("linksForm").addEventListener("submit", async event => {
    event.preventDefault();
    byId("generate").disabled = true;
    showProblem("");
    try {
        const {url, svg} = await requestQr("recorder");
        if (["stopping", "finished"].includes(session.state)) return;
        if (recorderQrUrl) URL.revokeObjectURL(recorderQrUrl);
        recorderQrUrl = URL.createObjectURL(new Blob([svg], {type: "image/svg+xml"}));
        byId("recorderQr").src = recorderQrUrl;
        byId("recorderLink").href = url;
        byId("links").hidden = false;
    } catch (error) {
        byId("links").hidden = true;
        showProblem(error.message);
    } finally {
        updateControls();
    }
});
showTab(activeTab);
setInterval(updateElapsed, 500);
