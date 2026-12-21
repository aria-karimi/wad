export const pcmSampleRate = 48000;
export const pcmBitDepth = 32;
const wavHeaderBytes = 58;
export const maxPcmBytes = Math.floor((0xffffffff - wavHeaderBytes + 8) / 4) * 4;

export function wavHeader(dataBytes) {
    if (dataBytes % 4 || dataBytes > maxPcmBytes) throw new Error("Invalid WAV recording length.");
    const header = new DataView(new ArrayBuffer(wavHeaderBytes));
    const text = (offset, value) => new Uint8Array(header.buffer, offset, value.length).set(new TextEncoder().encode(value));
    text(0, "RIFF");
    header.setUint32(4, wavHeaderBytes - 8 + dataBytes, true);
    text(8, "WAVEfmt ");
    header.setUint32(16, 18, true);
    header.setUint16(20, 3, true); // IEEE float
    header.setUint16(22, 1, true);
    header.setUint32(24, pcmSampleRate, true);
    header.setUint32(28, pcmSampleRate * 4, true);
    header.setUint16(32, 4, true);
    header.setUint16(34, pcmBitDepth, true);
    text(38, "fact");
    header.setUint32(42, 4, true);
    header.setUint32(46, dataBytes / 4, true);
    text(50, "data");
    header.setUint32(54, dataBytes, true);
    return header.buffer;
}

export class PcmRecorder extends EventTarget {
    mimeType = "audio/wav";
    state = "inactive";

    constructor(context, source, timeoutMs) {
        super();
        this.context = context;
        this.source = source;
        this.timeoutMs = timeoutMs;
    }

    start(chunkMs) {
        const chunkFrames = Math.max(1, Math.round(chunkMs / 1000 * pcmSampleRate));
        this.node = new AudioWorkletNode(this.context, "pcm-capture", {
            channelCount: 1, channelCountMode: "explicit", outputChannelCount: [1], processorOptions: {chunkFrames}
        });
        this.node.port.onmessage = ({data}) => {
            if (data.type === "start") {
                if (this.state === "recording") clearTimeout(this.timeout);
                this.dispatchEvent(new Event("start"));
            } else if (data.type === "data") {
                const blob = new Blob([data.buffer], {type: this.mimeType});
                this.dispatchEvent(new BlobEvent("dataavailable", {data: blob}));
            } else if (data.type === "stop") {
                this.finish(data.error);
            }
        };
        this.node.onprocessorerror = () => this.finish("PCM audio processing failed.");
        this.source.connect(this.node);
        this.node.connect(this.context.destination); // The worklet outputs silence.
        this.state = "recording";
        this.timeout = setTimeout(() => this.finish("No microphone audio reached the PCM recorder."), this.timeoutMs);
        this.node.port.postMessage("start");
    }

    stop() {
        if (this.state !== "recording") return;
        this.state = "stopping";
        clearTimeout(this.timeout);
        this.timeout = setTimeout(() => this.finish("The PCM recorder could not flush its final chunk."), this.timeoutMs);
        this.node.port.postMessage("stop");
    }

    finish(error) {
        clearTimeout(this.timeout);
        this.node.port.close();
        this.source.disconnect(this.node);
        this.node.disconnect();
        this.state = "inactive";
        if (error) this.dispatchEvent(new ErrorEvent("error", {error: new Error(error)}));
        this.dispatchEvent(new Event("stop"));
    }
}
