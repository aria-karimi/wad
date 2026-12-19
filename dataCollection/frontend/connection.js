export const byId = id => document.getElementById(id);

export async function audioChecksum(block) {
    const digest = await crypto.subtle.digest("SHA-256", await block.arrayBuffer());
    return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
}

export function download(blob, name) {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
}

export function duration(ms) {
    const seconds = Math.floor(Math.max(0, ms) / 1000);
    return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
        .map(value => String(value).padStart(2, "0")).join(":");
}

export function mb(bytes) {
    return Number.isFinite(bytes) ? `${(bytes / 1e6).toFixed(1)} MB` : "Unavailable";
}

export async function post(path, data = {}) {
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

export class Connection extends EventTarget {
    constructor(role) {
        super();
        this.role = role;
        this.clockId = crypto.randomUUID();
        this.prefix = `wad:outbox:${role}:`;
        this.volatile = new Map();
        this.acknowledged = new Set();
        this.connected = false;
        this.order = Date.now();
        if (role === "participant") {
            if (location.search || location.hash) history.replaceState(null, "", "/");
            try {
                this.clientId = localStorage.getItem("wad:identity:participant");
            } catch {
                return;
            }
            if (!this.clientId) return;
        } else {
            this.sessionId = new URLSearchParams(location.search).get("sessionId");
            if (role === "admin" && !this.sessionId) return;
            if (role !== "admin") this.readInvitation();
        }
        setTimeout(() => this.connect(), 0);
    }

    readInvitation() {
        this.accessKey = `wad:access:${this.role}:${this.sessionId}`;
        this.token = location.hash.slice(1);
        if (this.token) history.replaceState(null, "", location.pathname + location.search);
        try {
            if (this.token) sessionStorage.setItem(this.accessKey, this.token);
            else this.token = sessionStorage.getItem(this.accessKey);
        } catch {
            // The link still works until this tab is reloaded.
        }
    }

    emit(type, detail) {
        this.dispatchEvent(new CustomEvent(type, {detail}));
    }

    setStatus(message) {
        if (byId("connection")) byId("connection").textContent = message;
        this.emit("status", message);
    }

    key(name) {
        return `wad:${this.role}:${this.sessionId}:${this.clientId}:${name}`;
    }

    identify(key) {
        try {
            this.clientId = localStorage.getItem(key) || this.clientId || crypto.randomUUID();
            localStorage.setItem(key, this.clientId);
        } catch {
            this.clientId ||= crypto.randomUUID();
            this.emit("problem", "Browser storage is unavailable. Identity and pending data may not survive reload.");
        }
    }

    async join(code) {
        this.sessionChanged = false;
        this.superseded = false;
        this.identify("wad:identity:participant");
        this.setStatus("Joining…");
        try {
            const response = await fetch("/participant/join", {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({code, clientId: this.clientId}), signal: AbortSignal.timeout(15000)
            });
            const result = await response.json();
            if (!response.ok) return this.endSession(result.detail);
            this.sessionId = result.sessionId;
        } catch {
            return this.endSession("Could not join. Check your connection and try again.");
        }
        this.connect();
    }

    sendHello() {
        if (this.role === "admin" || this.role === "recorder") {
            this.identify(`wad:identity:${this.role}:${this.sessionId}`);
        }
        const access = this.role === "participant" ? {sessionId: this.sessionId} : {token: this.token};
        this.send({type: "hello", role: this.role, clockId: this.clockId, clientId: this.clientId, ...access});
    }

    welcome(message) {
        if (message.reconnectToken) {
            this.clientId = message.clientId;
            this.token = message.reconnectToken;
            try {
                sessionStorage.setItem(this.accessKey, this.token);
            } catch {
                this.emit("problem", "Keep this tab open. Reloading may require you to join again.");
            }
        }
        this.sessionId = message.sessionId;
        this.config = message.config;
        this.connected = true;
        this.setStatus("Connected");
        this.emit("welcome", message);
        this.emit("state", message.view);
        this.flush();
    }

    connect() {
        if (["observer", "recorder"].includes(this.role) && !this.token) {
            this.setStatus("Open the protected link to connect.");
            return;
        }
        this.setStatus("Connecting…");
        const scheme = location.protocol === "https:" ? "wss:" : "ws:";
        const query = new URLSearchParams({role: this.role});
        if (this.role !== "participant" && this.sessionId) query.set("sessionId", this.sessionId);
        const socket = new WebSocket(`${scheme}//${location.host}/ws?${query}`);
        this.socket = socket;
        socket.onopen = () => {
            if (this.socket === socket) this.sendHello();
        };
        this.lastMessageMs = performance.now();
        const heartbeatMs = (this.config?.connection.heartbeatIntervalSec ?? 10) * 1000;
        this.watchdog = setInterval(() => {
            if (performance.now() - this.lastMessageMs > heartbeatMs * 3) {
                socket.close();
                this.disconnected(socket);
            } else if (this.connected) {
                this.send({type: "heartbeat"});
                this.flush();
            }
        }, heartbeatMs);
        socket.onmessage = event => {
            const receivedMs = performance.now();
            if (socket !== this.socket) return;
            this.lastMessageMs = receivedMs;
            const message = JSON.parse(event.data);
            if (message.type === "expired" && this.role === "participant" && !this.sessionId) {
                this.endSession("");
            } else if (["cancelled", "expired"].includes(message.type)) {
                this.endSession(message.type === "cancelled" ? "This session has been cancelled." :
                    "This session is no longer available.");
            } else if (message.type === "welcome") {
                this.welcome(message);
            } else if (message.type === "state") {
                this.emit("state", message);
            } else if (message.type === "clock") {
                this.emit("clock", {...message, clientReceiveMs: receivedMs});
            } else if (message.type === "previewPrompt") {
                this.emit("previewPrompt", message);
            } else if (message.type === "error") {
                this.emit("problem", message.reason);
            } else if (["ack", "rejected", "retry"].includes(message.type)) {
                this.receipt(message);
            } else if (message.type === "superseded") {
                this.superseded = true;
                this.connected = false;
                this.setStatus("This client is open in another tab. Reload to use this tab.");
            }
        };
        socket.onclose = event => this.disconnected(socket, event.code);
    }

    endSession(message) {
        if (this.role === "admin") {
            location.replace("/admin");
            return;
        }
        this.sessionChanged = true;
        clearTimeout(this.reconnectTimer);
        this.connected = false;
        if (this.accessKey) {
            try {
                sessionStorage.removeItem(this.accessKey);
            } catch {
                // Storage was unavailable.
            }
        }
        if (this.role === "participant") {
            if (this.socket) {
                this.socket.close();
                this.disconnected(this.socket);
            }
            this.sessionId = null;
        }
        this.setStatus(message);
        this.emit("ended", message);
    }

    disconnected(socket, code) {
        if (this.socket !== socket) return;
        this.socket = null;
        this.connected = false;
        this.inFlight = null;
        clearInterval(this.watchdog);
        clearTimeout(this.retryTimer);
        this.retryTimer = null;
        this.emit("disconnect");
        if (code === 4001 || this.superseded || this.sessionChanged) return;
        if (code === 4003 && this.role === "admin") {
            location.replace("/login");
            return;
        }
        if (this.role === "participant" && code === 1008) {
            this.endSession("Could not join this session. Check your connection and try again.");
            return;
        }
        if (code === 1008) {
            this.endSession(`Scan the ${this.role} QR code for the current lecture.`);
            return;
        }
        this.setStatus(code === 4002 ? "Original recorder page connected · waiting" : "Disconnected · reconnecting");
        this.reconnectTimer = setTimeout(() => this.connect(), (this.config?.connection.reconnectIntervalSec ?? 2) * 1000);
    }

    send(message) {
        if (this.socket?.readyState !== WebSocket.OPEN) return false;
        this.socket.send(JSON.stringify(message));
        return true;
    }

    pending(currentOnly = true) {
        const items = new Map(this.volatile);
        try {
            for (let index = 0; index < localStorage.length; index++) {
                const key = localStorage.key(index);
                if (key?.startsWith(this.prefix)) {
                    const item = JSON.parse(localStorage.getItem(key));
                    if (item && !items.has(item.eventId)) items.set(item.eventId, item);
                }
            }
        } catch {
            // In-memory items still remain available for retry and export.
        }
        return [...items.values()].filter(item => !currentOnly ||
            (item.sessionId === this.sessionId && item.clientId === this.clientId))
            .filter(item => !this.acknowledged.has(item.eventId))
            .sort((a, b) => a.order - b.order);
    }

    save(item) {
        try {
            localStorage.setItem(this.prefix + item.eventId, JSON.stringify(item));
            this.volatile.delete(item.eventId);
        } catch {
            this.volatile.set(item.eventId, item);
            this.emit("problem", "Browser storage is full or unavailable. Keep this page open and save pending data.");
        }
    }

    event(kind, data = {}) {
        if (!this.sessionId) return null;
        const order = Math.max(this.order, ...this.pending().map(item => item.order)) + 1;
        this.order = order;
        const item = {type: "event", kind, data, order, eventId: crypto.randomUUID(),
            sessionId: this.sessionId, clientId: this.clientId};
        this.save(item);
        this.emit("pending");
        this.flush();
        return item.eventId;
    }

    receipt(message) {
        const item = this.pending().find(item => item.eventId === message.eventId);
        if (!item) return;
        this.inFlight = null;
        if (message.type === "retry") {
            this.retryTimer = setTimeout(() => {
                this.retryTimer = null;
                this.flush();
            }, this.config.connection.reconnectIntervalSec * 1000);
            this.emit("problem", "The server could not save an event. Retrying.");
            return;
        }
        if (message.type === "rejected") {
            item.rejected = message.reason;
            this.save(item);
            this.emit("problem", message.reason);
        } else {
            try {
                localStorage.removeItem(this.prefix + item.eventId);
            } catch {
                this.acknowledged.add(item.eventId);
            }
            this.volatile.delete(item.eventId);
        }
        this.emit(message.type, {...message, kind: item.kind});
        this.emit("pending");
        this.flush();
    }

    flush() {
        if (!this.connected || this.retryTimer) return;
        const heartbeatMs = this.config.connection.heartbeatIntervalSec * 1000;
        if (this.inFlight && performance.now() - this.inFlight < heartbeatMs * 2) return;
        const item = this.pending().find(item => !item.rejected);
        if (item && this.send({type: "event", kind: item.kind, data: item.data, eventId: item.eventId})) {
            this.inFlight = performance.now();
        }
    }

    exportPending() {
        download(new Blob([JSON.stringify(this.pending(false), null, 2)], {type: "application/json"}),
            `${this.sessionId || "wad"}-${this.role}-pending.json`);
    }
}
