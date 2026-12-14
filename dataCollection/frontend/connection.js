export const byId = id => document.getElementById(id);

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
        const fragment = location.hash.slice(1);
        try {
            if (fragment && role !== "participant") {
                sessionStorage.setItem(`wad:token:${role}`, fragment);
                history.replaceState(null, "", location.pathname);
            }
            this.token = fragment || sessionStorage.getItem(`wad:token:${role}`);
        } catch {
            this.token = fragment;
        }
        setTimeout(() => this.connect(), 0);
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

    connect() {
        if (this.role !== "participant" && !this.token) {
            this.setStatus("Open the protected link to connect.");
            return;
        }
        if (!this.waitingForSession) this.setStatus("Connecting…");
        const scheme = location.protocol === "https:" ? "wss:" : "ws:";
        const query = this.sessionId ? `?sessionId=${encodeURIComponent(this.sessionId)}` : "";
        const socket = new WebSocket(`${scheme}//${location.host}/ws${query}`);
        this.socket = socket;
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
            if (message.type === "noSession") {
                this.waitingForSession = true;
                this.setStatus("Waiting for a session");
            } else if (message.type === "session") {
                this.waitingForSession = false;
                if (this.sessionId && this.sessionId !== message.sessionId) {
                    this.sessionChanged = true;
                    this.setStatus("A new session is running. Reload this page to join it.");
                    socket.close();
                    return;
                }
                const sessionKey = `wad:identity:${this.role}:${message.sessionId}`;
                const key = this.role === "participant" ? "wad:identity:participant" : sessionKey;
                try {
                    this.clientId = localStorage.getItem(key) || localStorage.getItem(sessionKey) || crypto.randomUUID();
                    localStorage.setItem(key, this.clientId);
                } catch {
                    this.clientId ||= crypto.randomUUID();
                    this.emit("problem", "Browser storage is unavailable. Identity and pending data may not survive reload.");
                }
                this.send({type: "hello", role: this.role, clientId: this.clientId,
                    clockId: this.clockId, token: this.token});
            } else if (message.type === "welcome") {
                this.sessionId = message.sessionId;
                this.config = message.config;
                this.connected = true;
                this.setStatus("Connected");
                this.emit("welcome", message);
                this.emit("state", message.view);
                this.flush();
            } else if (message.type === "state") {
                this.emit("state", message);
            } else if (message.type === "clock") {
                this.emit("clock", {...message, clientReceiveMs: receivedMs});
            } else if (message.type === "promptCuePreview") {
                this.emit("promptCuePreview", message);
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
        if (code === 1008) {
            this.setStatus("Access denied. Open the current protected link.");
            return;
        }
        if (!this.waitingForSession) {
            this.setStatus(code === 4002 ? "Original recorder page connected · waiting" : "Disconnected · reconnecting");
        }
        setTimeout(() => this.connect(), (this.config?.connection.reconnectIntervalSec ?? 2) * 1000);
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
