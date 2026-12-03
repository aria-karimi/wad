export function estimateClock(samples) {
    const ranked = [...samples].sort((a, b) => a.rttMs - b.rttMs);
    const best = ranked.slice(0, Math.min(3, ranked.length));
    const offsets = best.map(sample => sample.offsetMs).sort((a, b) => a - b);
    const middle = Math.floor(offsets.length / 2);
    const offsetMs = offsets.length % 2 ? offsets[middle] : (offsets[middle - 1] + offsets[middle]) / 2;
    const uncertaintyMs = Math.max(...best.map(sample => sample.rttMs / 2 + Math.abs(sample.offsetMs - offsetMs)));
    return {offsetMs, rttMs: ranked[0].rttMs, uncertaintyMs};
}

export class Clock extends EventTarget {
    constructor(connection) {
        super();
        this.connection = connection;
        connection.addEventListener("welcome", () => this.synchronize());
        connection.addEventListener("disconnect", () => {
            clearTimeout(this.timer);
            this.exchange?.finish(null);
        });
        connection.addEventListener("clock", ({detail}) => {
            if (this.exchange?.requestId === detail.requestId) this.exchange.finish(detail);
        });
    }

    stamp(clientMs = performance.now()) {
        if (!this.estimate) return null;
        const {offsetMs, uncertaintyMs} = this.estimate;
        return {clockId: this.connection.clockId, clientMs, serverMs: clientMs + offsetMs, uncertaintyMs};
    }

    sample() {
        return new Promise(resolve => {
            const requestId = crypto.randomUUID();
            const finish = reply => {
                clearTimeout(timeout);
                this.exchange = null;
                if (!reply) {
                    resolve(null);
                    return;
                }
                const {serverReceiveMs, serverSendMs, clientReceiveMs} = reply;
                const rttMs = Math.max(0, (clientReceiveMs - clientSendMs) - (serverSendMs - serverReceiveMs));
                const offsetMs = ((serverReceiveMs - clientSendMs) + (serverSendMs - clientReceiveMs)) / 2;
                resolve({rttMs, offsetMs});
            };
            const timeout = setTimeout(() => finish(null), this.connection.config.connection.heartbeatIntervalSec * 1000);
            this.exchange = {requestId, finish};
            const clientSendMs = performance.now();
            if (!this.connection.send({type: "clock", requestId, clientSendMs})) finish(null);
        });
    }

    async synchronize() {
        const socket = this.connection.socket;
        const config = this.connection.config;
        const samples = [];
        for (let index = 0; index < config.synchronization.samples; index++) {
            if (!this.connection.connected || socket !== this.connection.socket) break;
            const sample = await this.sample();
            if (sample) samples.push(sample);
            else break;
        }
        if (!this.connection.connected || socket !== this.connection.socket) return;
        if (samples.length) {
            this.synchronizedSocket = socket;
            this.estimate = estimateClock(samples);
            const {rttMs, uncertaintyMs} = this.estimate;
            this.connection.send({type: "clockEstimate", rttMs, uncertaintyMs});
            this.dispatchEvent(new CustomEvent("estimate", {detail: this.estimate}));
        }
        this.timer = setTimeout(() => this.synchronize(), 1000 * (samples.length
            ? config.synchronization.intervalSec : config.connection.reconnectIntervalSec));
    }
}
