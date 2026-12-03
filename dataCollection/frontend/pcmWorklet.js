class PcmCapture extends AudioWorkletProcessor {
    constructor({processorOptions: {chunkFrames}}) {
        super();
        this.chunkFrames = chunkFrames;
        this.buffer = new Float32Array(chunkFrames);
        this.frames = 0;
        this.recording = false;
        this.started = false;
        this.port.onmessage = ({data}) => {
            if (data === "start") this.recording = true;
            if (data === "stop") this.stop();
        };
    }

    flush() {
        if (!this.frames) return;
        const samples = this.frames === this.chunkFrames ? this.buffer : this.buffer.slice(0, this.frames);
        if (new Uint8Array(new Uint32Array([1]).buffer)[0] !== 1) {
            const view = new DataView(samples.buffer);
            for (let offset = 0; offset < view.byteLength; offset += 4) {
                view.setUint32(offset, view.getUint32(offset), true);
            }
        }
        this.port.postMessage({type: "data", buffer: samples.buffer}, [samples.buffer]);
        this.buffer = new Float32Array(this.chunkFrames);
        this.frames = 0;
    }

    stop(error) {
        this.recording = false;
        this.flush();
        this.port.postMessage({type: "stop", error});
    }

    process(inputs) {
        if (!this.recording) return true;
        const samples = inputs[0]?.[0];
        if (!samples?.length) {
            if (this.started) this.stop("The PCM recorder stopped receiving microphone audio.");
            return true;
        }
        if (!this.started) {
            this.started = true;
            this.port.postMessage({type: "start"});
        }
        for (let offset = 0; offset < samples.length;) {
            const count = Math.min(samples.length - offset, this.chunkFrames - this.frames);
            this.buffer.set(samples.subarray(offset, offset + count), this.frames);
            this.frames += count;
            offset += count;
            if (this.frames === this.chunkFrames) this.flush();
        }
        return true;
    }
}

registerProcessor("pcm-capture", PcmCapture);
