import {byId, Connection} from "./connection.js";
import {Clock} from "./clock.js";

const observer = location.pathname === "/observer";
const connection = new Connection(observer ? "observer" : "participant");
if (observer) {
    byId("identityInfo").textContent = "You are joining as an observer. The administrator keeps a separate " +
        "registry linking your name to your identifier across lectures. The lecture files use only your identifier.";
}
const clock = new Clock(connection);
const codeForm = byId("codeForm");
codeForm.hidden = observer || !!connection.clientId;
byId("connection").hidden = !codeForm.hidden;
let view;
let finishing = false;
let consentPending = false;
let lastTap;
let tapTimer;
let activePrompt;
let lastPromptId;
let lastDisplayClientMs;
let expiryTimer;
let cueTimer;
let wakeLock;
let displayScheduled = false;

function readLocal(name) {
    try {
        return localStorage.getItem(connection.key(name));
    } catch {
        return null;
    }
}

function saveLocal(name, value) {
    try {
        localStorage.setItem(connection.key(name), value);
    } catch {
        showProblem("Browser storage is unavailable. Keep this page open while participating.");
    }
}

function showProblem(message) {
    byId("problem").textContent = message;
    byId("problem").hidden = false;
    updateBackup();
}

async function finishParticipation() {
    const {sessionId, clientId} = connection;
    finishing = true;
    try {
        await fetch("/participant/finish", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({sessionId, clientId}), signal: AbortSignal.timeout(5000)
        });
    } catch {
        // An unreachable server will expire the credential with the session.
    }
    if (connection.sessionId === sessionId) {
        connection.endSession("");
        byId("message").hidden = false;
    }
    finishing = false;
}

function updateBackup() {
    const pending = connection.pending(false);
    const needsRecovery = pending.some(item => item.rejected || item.sessionId !== connection.sessionId);
    const deliveryProblem = !connection.connected || !byId("problem").hidden;
    byId("backup").hidden = !needsRecovery && !(pending.length && deliveryProblem);
}

function checkDelivery() {
    const closed = ["stopping", "finished"].includes(view?.state);
    const sending = closed && connection.pending().some(item => !item.rejected);
    byId("delivery").hidden = !sending;
    if (!observer && closed && !sending && connection.connected && !finishing) void finishParticipation();
}

function remainingTapMs(timing) {
    if (!lastTap) return 0;
    const field = timing.clockId === lastTap.clockId ? "clientMs" : "serverMs";
    return lastTap.cooldownMs - (timing[field] - lastTap[field]);
}

function renderTap() {
    clearTimeout(tapTimer);
    if (byId("selfCaught").hidden) return;
    const remaining = remainingTapMs(clock.stamp());
    byId("reportDistraction").disabled = remaining > 0;
    const pending = lastTap && connection.pending().find(item => item.eventId === lastTap.eventId);
    let message = "";
    if (pending?.rejected) message = "The server could not accept this tap.";
    else if (pending) message = "Tap queued for upload.";
    else if (lastTap && remaining > 0) message = "Tap recorded.";
    if (remaining > 0) {
        message += " Wait before tapping again.";
        tapTimer = setTimeout(renderTap, Math.min(Math.ceil(remaining), 2147483647));
    } else if (lastTap) {
        message = message ? `${message} You can tap again.` : "You can tap again.";
    }
    const status = byId("tapStatus");
    if (status.textContent !== message) status.textContent = message;
}

function hidePrompt() {
    clearTimeout(expiryTimer);
    if (activePrompt?.preview) clearPromptCue();
    activePrompt = null;
    byId("prompt").hidden = true;
}

function clearPromptCue() {
    clearTimeout(cueTimer);
    document.documentElement.classList.remove("promptCue");
}

function showPrompt(timeoutMs, promptId = null) {
    byId("prompt").hidden = false;
    const displayed = promptId ? clock.stamp() : null;
    activePrompt = {promptId, preview: !promptId, displayed, timeoutMs, wallDeadlineMs: Date.now() + timeoutMs};
    clearTimeout(cueTimer);
    document.documentElement.classList.add("promptCue");
    cueTimer = setTimeout(clearPromptCue, 1200);
    expiryTimer = setTimeout(() => {
        hidePrompt();
        render();
    }, timeoutMs);
    byId("question").focus({preventScroll: true});
    if (view.settings.vibrateOnPrompt) navigator.vibrate?.(150);
}

function presentPrompt() {
    const prompt = view?.prompt;
    if (!prompt || prompt.display || prompt.promptId === lastPromptId || activePrompt || displayScheduled ||
        document.hidden || !connection.connected || view.state !== "recording" ||
        clock.synchronizedSocket !== connection.socket) return;

    displayScheduled = true;
    requestAnimationFrame(() => {
        displayScheduled = false;
        if (!view) return;
        const timing = clock.stamp();
        const minimumMs = view.settings.minimumIntervalSec * 1000;
        if ((lastDisplayClientMs !== undefined && timing.clientMs - lastDisplayClientMs < minimumMs) ||
            !connection.connected || document.hidden || view.state !== "recording" ||
            view.prompt?.promptId !== prompt.promptId || view.prompt.display || activePrompt ||
            timing.serverMs + timing.uncertaintyMs >= prompt.displayDeadlineServerMs) return;

        showPrompt(prompt.responseTimeoutMs, prompt.promptId);
        lastDisplayClientMs = activePrompt.displayed.clientMs;
        lastPromptId = prompt.promptId;
        connection.event("promptDisplayed", {promptId: prompt.promptId, timing: activePrompt.displayed});
        saveLocal("lastPromptId", lastPromptId);
    });
}

async function keepScreenAwake() {
    if (view?.mode !== "prompted" || !view.registered || view.state !== "recording" ||
        document.hidden || !navigator.wakeLock || (wakeLock && !wakeLock.released)) return;
    try {
        wakeLock = await navigator.wakeLock.request("screen");
        if (view?.state !== "recording") await wakeLock.release();
    } catch {
        // Prompts can still appear while the page is visible.
    }
}

function render() {
    if (!view) return;
    const active = view.state === "recording" && view.registered && !connection.superseded && !connection.sessionChanged;
    if (activePrompt && (Date.now() >= activePrompt.wallDeadlineMs ||
        (activePrompt.preview ? view.state !== "waiting" : !active))) hidePrompt();
    const participating = active || !!activePrompt?.preview;
    const closed = ["stopping", "finished"].includes(view.state);
    byId("consent").hidden = view.registered || closed;
    byId("join").disabled = consentPending || !connection.connected;
    byId("selfCaught").hidden = !(active && view.mode === "selfCaught" && clock.estimate);
    byId("title").hidden = participating;
    let message = "";
    if (closed) message = "This session has ended. Thank you for taking part." +
        (observer ? " Scan your new observer QR code for the next lecture." : "");
    else if (view.registered && !participating) message = "You’re ready. Please wait for the session to begin.";
    else if (active && !clock.estimate) message = "Synchronizing clocks…";
    else if (participating && view.mode === "prompted") message = "Leave this page visible to receive questions.";
    byId("message").textContent = message;
    byId("message").hidden = !message;
    renderTap();
    if (closed && wakeLock && !wakeLock.released) void wakeLock.release();
    if (active && view.mode === "prompted") {
        presentPrompt();
        void keepScreenAwake();
    }
    updateBackup();
}

function interactionTime(event) {
    const now = performance.now();
    return event.timeStamp > 0 && event.timeStamp <= now ? event.timeStamp : now;
}

connection.addEventListener("welcome", ({detail}) => {
    codeForm.hidden = true;
    codeForm.reset();
    const pending = connection.pending();
    const queuedTap = pending.findLast(item => item.kind === "attentionLapse" && !item.rejected);
    lastTap = queuedTap ? {...queuedTap.data.timing, eventId: queuedTap.eventId,
        cooldownMs: queuedTap.data.cooldownMs ?? detail.view.settings.minimumIntervalSec * 1000} : detail.view.lastTap;
    lastPromptId = pending.findLast(item => item.kind === "promptDisplayed")?.data.promptId ?? readLocal("lastPromptId");
    consentPending = pending.some(item => item.kind === "consent" && !item.rejected);
});
connection.addEventListener("state", ({detail}) => {
    view = detail;
    render();
    checkDelivery();
});
connection.addEventListener("previewPrompt", () => {
    if (!view?.registered || view.mode !== "prompted" || view.state !== "waiting") return;
    hidePrompt();
    showPrompt(view.settings.responseTimeoutSec * 1000);
    render();
});
connection.addEventListener("ended", ({detail}) => {
    view = null;
    byId("delivery").hidden = true;
    clearPromptCue();
    hidePrompt();
    byId("title").hidden = false;
    for (const id of ["consent", "selfCaught", "message"]) byId(id).hidden = true;
    if (!observer) {
        lastDisplayClientMs = undefined;
        clock.estimate = null;
        codeForm.hidden = false;
        byId("submitCode").disabled = false;
        byId("connection").hidden = true;
        byId("problem").hidden = !detail;
        if (detail) showProblem(detail);
        byId("joinCode").select();
    }
    if (wakeLock && !wakeLock.released) void wakeLock.release();
    updateBackup();
});
connection.addEventListener("disconnect", render);
connection.addEventListener("pending", () => {
    updateBackup();
    checkDelivery();
    renderTap();
});
connection.addEventListener("problem", ({detail}) => showProblem(detail));
connection.addEventListener("rejected", ({detail}) => {
    if (detail.kind === "consent") {
        consentPending = false;
        render();
    }
});
clock.addEventListener("estimate", render);
document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearPromptCue();
    render();
});
codeForm.addEventListener("submit", event => {
    event.preventDefault();
    if (observer || byId("submitCode").disabled) return;
    byId("submitCode").disabled = true;
    byId("message").hidden = true;
    byId("problem").hidden = true;
    byId("connection").hidden = false;
    void connection.join(byId("joinCode").value);
});
updateBackup();
byId("backup").addEventListener("click", () => connection.exportPending());
byId("join").addEventListener("click", () => {
    if (!connection.connected || consentPending) return;
    consentPending = true;
    connection.event("consent");
    render();
});
byId("reportDistraction").addEventListener("click", event => {
    if (byId("selfCaught").hidden || event.currentTarget.disabled) return;
    const timing = clock.stamp(interactionTime(event));
    if (!timing || remainingTapMs(timing) > 0) return;
    const cooldownMs = view.settings.minimumIntervalSec * 1000;
    const data = {timing, cooldownMs, settingsRevision: view.settingsRevision};
    lastTap = {...timing, cooldownMs, eventId: connection.event("attentionLapse", data)};
    renderTap();
});
byId("responses").addEventListener("click", event => {
    const button = event.target.closest("button[data-value]");
    if (!button || !activePrompt || document.hidden) return;
    if (activePrompt.preview) {
        hidePrompt();
        render();
        return;
    }
    if (view.state !== "recording") return;
    const at = interactionTime(event);
    const {promptId, displayed, timeoutMs, wallDeadlineMs} = activePrompt;
    if (Date.now() <= wallDeadlineMs && at >= displayed.clientMs && at - displayed.clientMs <= timeoutMs) {
        connection.event("promptAnswered", {promptId, value: Number(button.dataset.value), timing: clock.stamp(at)});
    }
    hidePrompt();
});
