import {byId, Connection, duration} from "./connection.js";

const connection = new Connection("admin");
let activeTab = connection.sessionId ? "dashboard" : "sessions";
let ownedSessionId;
let loadingSessions = false;
let session;
let receivedMs;
let command;
let creatingSession = false;
let qrUrls = [];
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
    if (recording.uploadPending) status.append(" · Audio upload pending. Check the phone and refresh.");
    if (recording.partial) status.append(" · Partial audio only");
    const downloads = row.insertCell();
    if (!recording.finished) {
        downloads.textContent = "Available after stop";
        return row;
    }
    const url = `/recordings/${encodeURIComponent(recording.sessionId)}/download`;
    if (recording.audioBytes) {
        const full = document.createElement("a");
        full.href = url;
        full.textContent = recording.partial ? "Recovery ZIP" : "Full ZIP";
        const size = document.createElement("small");
        size.textContent = `${mb(recording.audioBytes)} audio`;
        downloads.append(full, size);
    }
    const data = document.createElement("a");
    data.href = url + "?audio=false";
    data.textContent = "Data only";
    downloads.append(data);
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
        ["Audio saved on server", recorder.upload.complete ? `${recorder.upload.file} · Complete` : mb(recorder.upload.bytes)],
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
    const result = await post(`/qr/${role}`, {sessionId: session.sessionId, url: byId("publicUrl").value.trim(), ...details});
    return {role, ...result};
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
        const links = await Promise.all([requestQr("participant"), requestQr("recorder")]);
        if (["stopping", "finished"].includes(session.state)) return;
        qrUrls.forEach(url => URL.revokeObjectURL(url));
        qrUrls = links.map(({role, url, svg}) => {
            const imageUrl = URL.createObjectURL(new Blob([svg], {type: "image/svg+xml"}));
            byId(`${role}Qr`).src = imageUrl;
            byId(`${role}Link`).href = url;
            if (role === "participant") byId("participantLink").textContent = url;
            return imageUrl;
        });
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
