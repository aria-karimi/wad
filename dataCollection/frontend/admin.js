import {byId, Connection, duration, mb, post} from "./connection.js";
import {loadRecordings} from "./recordings.js";

const connection = new Connection("admin");
let activeTab = connection.sessionId ? "dashboard" : "sessions";
let ownedSessionId;
let loadingSessions = false;
let session;
let receivedMs;
let command;
let creatingSession = false;
let finalizing = false;
let observerBusy = false;
const observerSelect = byId("observerId");

function pairs(id, items) {
    const container = byId(id);
    container.replaceChildren(...items.flatMap(([label, value, fieldId]) => {
        const term = document.createElement("dt");
        const description = document.createElement("dd");
        term.textContent = label;
        description.textContent = value;
        if (fieldId) description.id = fieldId;
        return [term, description];
    }));
}

function quality(sync) {
    if (!sync) return "Awaiting sync";
    return `±${sync.uncertaintyMs.toFixed(1)} ms estimate · RTT ${sync.rttMs.toFixed(1)} ms`;
}

function showProblem(message) {
    byId("problem").textContent = message;
    byId("problem").hidden = !message;
}

function showSettingsStatus(message) {
    byId("settingsStatus").textContent = message;
    byId("settingsStatus").hidden = !message;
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

byId("finalize").addEventListener("click", async () => {
    if (!confirm("Finalize this interrupted session? This discards partial audio on the server and keeps the reports. " +
        "An offline phone may still be recording. Check it and save the backup for manual upload.")) return;
    finalizing = true;
    updateControls();
    showProblem("");
    try {
        await post(`/sessions/${session.sessionId}/finalize`, {confirmed: true});
    } catch (error) {
        showProblem(error.message);
    } finally {
        finalizing = false;
        updateControls();
    }
});

function updateControls() {
    byId("dashboard").hidden = activeTab !== "dashboard" || !session;
    byId("dashboardTab").disabled = !ownedSessionId && !connection.sessionId;
    byId("createSession").disabled = creatingSession || !!ownedSessionId;
    if (!session) return;

    const waiting = session.state === "waiting";
    const running = ["starting", "recording"].includes(session.state);
    const stopping = session.state === "stopping";
    const closed = stopping || session.state === "finished";
    const busy = !connection.connected || !!command || finalizing;
    byId("participantAccess").hidden = !connection.connected || !session.joinCode;
    byId("joinCode").textContent = session.joinCode || "";
    const lecturerInput = byId("lecturerID");
    lecturerInput.disabled = busy || !waiting;
    byId("lectureInfo").disabled = lecturerInput.disabled;
    byId("start").disabled = lecturerInput.disabled || !lecturerInput.value.trim() || !session.recorder.ready;
    byId("start").hidden = !waiting;
    byId("cancel").hidden = !waiting;
    byId("cancel").disabled = busy;
    byId("stop").hidden = !running && !stopping;
    byId("stop").disabled = busy || !running;
    byId("finalize").hidden = !stopping || session.recorder.connected;
    byId("finalize").disabled = busy;
    byId("generate").disabled = !connection.connected || closed;
    if (closed) {
        hideQr("recorder");
        hideQr("observer");
    }
    observerSelect.disabled = observerBusy || !observerSelect.value;
    byId("newObserver").disabled = observerBusy || !connection.connected;
    byId("generateObserver").disabled = observerSelect.disabled || !connection.connected || closed;
    byId("previewPrompt").disabled = busy || !waiting || !session.connectedCount;
    byId("settingsControls").disabled = busy || closed;
}

function updateElapsed() {
    if (!session) return;
    const ticking = connection.connected && ["recording", "stopping"].includes(session.state) && session.elapsedMs > 0;
    byId("elapsed").textContent = duration(session.elapsedMs + (ticking ? performance.now() - receivedMs : 0));
}

function renderSession() {
    const notice = byId("emergencyNotice");
    notice.hidden = session.finishReason !== "emergencyLocalStop";
    if (!notice.hidden) {
        const next = {
            complete: "Audio uploaded. You can download the lecture from Recordings.",
            failed: "Save the phone backup and restore the audio from Recordings.",
            paused: "Resume the paused upload on the recorder."
        };
        const message = "Emergency stop on the recorder ended this session. " +
            (next[session.recorder.upload.status] || "Keep the recorder page open until the audio upload finishes.");
        if (notice.textContent !== message) notice.textContent = message;
    }
    if (session.lecturerID) byId("lecturerID").value = session.lecturerID;
    if (session.lectureInfo) {
        for (const field of byId("lectureInfo").elements) {
            field.value = session.lectureInfo[field.id] ?? "";
        }
    }
    pairs("sessionSummary", [
        ["Session ID", session.sessionId],
        ["Mode", session.mode === "selfCaught" ? "Self-caught" : "Prompted"],
        ["State", session.state], ["Elapsed", "", "elapsed"], ["Reports", session.reportCount],
        ["Owner", session.owner], ["Server storage available", mb(session.freeBytes)]
    ]);
    updateElapsed();
    byId("warnings").replaceChildren(...session.warnings.map(message => {
        const item = document.createElement("li");
        item.textContent = message;
        return item;
    }));
}

function renderRecorder() {
    const recorder = session.recorder;
    const upload = recorder.upload;
    let saved = mb(upload.bytes);
    if (upload.complete) saved = `${upload.file} · Complete`;
    else if (upload.status === "failed") saved = "Upload failed · download the phone backup";
    else if (upload.status === "paused") saved += " · Paused";
    pairs("recorderSummary", [
        ["Connection", recorder.connected ? "Connected" : "Disconnected"],
        ["Status", recorder.status || "Waiting for microphone"],
        ["Ready to start", recorder.ready ? "Yes" : "No"],
        ["Clock", recorder.connected ? quality(recorder.synchronization) : "—"],
        ["Recorder elapsed", duration(recorder.elapsedMs || 0)],
        ["Audio saved on phone", mb(recorder.bytes)], ["Chunks saved", recorder.chunks ?? 0],
        ["Audio saved on server", saved],
        ["Free storage at setup", mb(recorder.storage?.availableBytes)]
    ]);
}

function renderParticipants() {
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
}

function renderSettings() {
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
}

connection.addEventListener("state", ({detail}) => {
    session = detail;
    receivedMs = performance.now();
    renderSession();
    renderRecorder();
    renderParticipants();
    renderSettings();
    updateControls();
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
byId("previewPrompt").addEventListener("click", () => {
    showProblem("");
    byId("previewStatus").textContent = "";
    connection.send({type: "previewPrompt"});
});
connection.addEventListener("previewPrompt", ({detail: {count}}) => {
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

function hideQr(role) {
    const image = byId(role + "Qr");
    if (image.src) URL.revokeObjectURL(image.src);
    image.removeAttribute("src");
    byId(role + "Link").removeAttribute("href");
    byId(role + "Code").hidden = true;
}

function updateObserverStatus() {
    const closed = ["stopping", "finished"].includes(session.state);
    const participant = session.participants.find(person => person.participantId === observerSelect.value);
    const name = observerSelect.selectedOptions[0]?.text;
    const status = participant ? (participant.connected ? "Connected" : "Disconnected") :
        closed ? "Did not join" : "Waiting to join";
    byId("observerStatus").textContent = observerSelect.value ? `${name} · ${status}` : "";
}

async function generateQr(role, details = {}) {
    hideQr(role);
    const origin = byId("publicUrl").value.trim();
    const {url, svg} = await post(`/qr/${role}`, {sessionId: session.sessionId, url: origin, ...details});
    if (["stopping", "finished"].includes(session.state) || origin !== byId("publicUrl").value.trim()) return;
    byId(role + "Qr").src = URL.createObjectURL(new Blob([svg], {type: "image/svg+xml"}));
    byId(role + "Link").href = url;
    byId(role + "Code").hidden = false;
}

function showObserverForm(show) {
    byId("observerForm").hidden = !show;
    byId("newObserver").setAttribute("aria-expanded", String(show));
    byId("newObserver").textContent = show ? "Cancel" : "Register new";
    byId("observerError").hidden = true;
    if (show) byId("observerName").focus();
}

observerSelect.addEventListener("change", () => {
    hideQr("observer");
    showObserverForm(false);
    updateObserverStatus();
});
byId("publicUrl").addEventListener("input", () => {
    hideQr("observer");
    hideQr("recorder");
});
byId("newObserver").addEventListener("click", () => {
    hideQr("observer");
    showObserverForm(byId("observerForm").hidden);
});
byId("observerForm").addEventListener("submit", async event => {
    event.preventDefault();
    if (observerBusy) return;
    observerBusy = true;
    updateControls();
    try {
        const result = await post("/observers", {name: byId("observerName").value.trim()});
        hideQr("observer");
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
    showObserverForm(false);
    updateControls();
    try {
        await generateQr("observer", {observerId: observerSelect.value});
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
        await generateQr("recorder");
    } catch (error) {
        showProblem(error.message);
    } finally {
        updateControls();
    }
});
showTab(activeTab);
setInterval(updateElapsed, 500);
