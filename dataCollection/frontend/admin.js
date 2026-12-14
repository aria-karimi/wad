import {byId, Connection, duration} from "./connection.js";

const connection = new Connection("admin");
let session;
let receivedMs;
let command;
let creatingSession = false;
let qrUrls = [];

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

function updateControls() {
    byId("newSession").hidden = !connection.waitingForSession && session?.state !== "finished";
    byId("createSession").disabled = creatingSession || (!connection.connected && !connection.waitingForSession);
    const lecturerInput = byId("lecturerID");
    lecturerInput.disabled = !connection.connected || !!command || session?.state !== "waiting";
    byId("start").disabled = lecturerInput.disabled || !lecturerInput.value.trim() || !session.recorder.ready;
    byId("stop").disabled = !connection.connected || !!command || !["starting", "recording"].includes(session?.state);
    byId("generate").disabled = !connection.connected;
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
    byId("dashboard").hidden = false;
    const recorder = session.recorder;
    if (session.lecturerID) byId("lecturerID").value = session.lecturerID;
    pairs("sessionSummary", [
        ["Session ID", session.sessionId],
        ["Mode", session.mode === "selfCaught" ? "Self-caught" : "Prompted"],
        ["State", session.state], ["Elapsed", ""], ["Reports", session.reportCount]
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
        const response = await fetch("/sessions", {
            method: "POST",
            headers: {Authorization: `Bearer ${connection.token}`, "Content-Type": "application/json"},
            body: JSON.stringify({mode: byId("collectionMode").value, sessionId: session?.sessionId ?? null})
        });
        if (!response.ok) {
            const result = await response.json();
            throw new Error(result.detail || "Could not create a session.");
        }
        location.reload();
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
        const data = kind === "start" ? {lecturerID: byId("lecturerID").value.trim()} : {};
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
    const input = byId("publicUrl");
    if (!input.value) input.value = detail.publicUrl || location.origin;
});
byId("linksForm").addEventListener("submit", async event => {
    event.preventDefault();
    byId("generate").disabled = true;
    showProblem("");
    try {
        const links = await Promise.all(["participant", "recorder"].map(async role => {
            const response = await fetch(`/qr/${role}`, {
                method: "POST",
                headers: {Authorization: `Bearer ${connection.token}`, "Content-Type": "application/json"},
                body: JSON.stringify({url: byId("publicUrl").value.trim()})
            });
            const result = await response.json();
            if (!response.ok) throw new Error(result.detail || "QR code generation failed.");
            return {role, ...result};
        }));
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
setInterval(updateElapsed, 500);
