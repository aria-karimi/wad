import {audioChecksum, byId, duration, mb, post} from "./connection.js";

function recordingButton(label, onClick) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.addEventListener("click", onClick);
    return button;
}

async function changeRecording(action, message, change) {
    if (!confirm(message)) return;
    action.textContent = "Working…";
    try {
        await change();
        await loadRecordings();
    } catch (error) {
        await loadRecordings();
        byId("recordingsStatus").textContent = error.message;
    }
}

async function uploadBackup(recording, file, status, action) {
    const path = `/recordings/${encodeURIComponent(recording.sessionId)}`;
    const name = file.name.match(/^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_[a-f0-9]{8}/)?.[0];
    if (name && name !== recording.sessionId) throw new Error("This backup belongs to a different lecture.");
    const {uploadId, blockBytes} = await post(path + "/upload", {totalBytes: file.size});
    const controller = new AbortController();
    action.replaceChildren(recordingButton("Cancel upload", () => {
        if (confirm("Cancel this upload and discard the partial file?")) controller.abort();
    }));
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
        const message = `Cancel the upload for ${recording.sessionId}? Partial audio will be removed. Keep the phone backup.`;
        action.append(recordingButton("Cancel upload", () => changeRecording(action, message,
            () => post(path + "/cancel-upload", {uploadId: recording.uploadId}))));
    }
    if (recording.uploadStatus === "failed") {
        action.append(recordingButton("Upload audio", () => {
            const input = document.createElement("input");
            input.type = "file";
            input.accept = "audio/*,.webm,.mp4,.mka,.audio";
            input.addEventListener("change", () => {
                const file = input.files[0];
                if (!file) return;
                const message = `Use ${file.name} as the audio for ${recording.sessionId}?`;
                void changeRecording(action, message, () => uploadBackup(recording, file, status, action));
            });
            input.click();
        }));
    }
    if (recording.canDelete) {
        const message = `Permanently delete recording ${recording.sessionId}?\n\n` +
            "This removes all audio and lecture data from the server and stops late reports. This cannot be undone.";
        const remove = recordingButton("Delete", () => changeRecording(action, message,
            () => post(path + "/delete", {confirmed: true})));
        remove.className = "danger";
        action.append(remove);
    }
    return row;
}

export async function loadRecordings() {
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

byId("refreshRecordings").addEventListener("click", loadRecordings);
