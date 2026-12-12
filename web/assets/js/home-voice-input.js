// A second, read-only input carries actual playback on the same sample clock.
// Old callers still receive raw mic frames during a rolling cache update.
class HomeVoiceInput extends AudioWorkletProcessor {
    constructor(options) {
        super();
        this.frames = new Float32Array(1024);
        this.output = options?.processorOptions?.paired ? new Float32Array(1024) : null;
        this.used = 0;
    }
    process(inputs) {
        const mic = inputs[0]?.[0], output = inputs[1]?.[0];
        if (mic) for (let i=0; i<mic.length; i++) {
            if (!this.used) this.at = (currentFrame + i) / sampleRate;
            if (this.output) this.output[this.used] = output?.[i] || 0;
            this.frames[this.used++] = mic[i];
            if (this.used === this.frames.length) {
                if (this.output) {
                    this.port.postMessage({samples:this.frames, output:this.output, at:this.at},
                        [this.frames.buffer, this.output.buffer]);
                    this.output = new Float32Array(1024);
                } else this.port.postMessage(this.frames, [this.frames.buffer]);
                this.frames = new Float32Array(1024);
                this.used = 0;
            }
        }
        return true;
    }
}
registerProcessor('home-voice-input', HomeVoiceInput);
