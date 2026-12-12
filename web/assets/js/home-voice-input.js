// Raw mic samples stay on this device until speech activity starts a turn.
class HomeVoiceInput extends AudioWorkletProcessor {
    constructor(options) {
        super();
        this.clock = options?.processorOptions?.clock;
        this.frames = new Float32Array(1024);
        this.used = 0;
    }
    process(inputs) {
        const input = inputs[0]?.[0];
        if (input) for (let i=0; i<input.length; i++) {
            if (!this.used) this.at = (currentFrame + i) / sampleRate;
            this.frames[this.used++] = input[i];
            if (this.used === this.frames.length) {
                // Keep unversioned callers working during a rolling update.
                const message = this.clock ? {samples:this.frames, at:this.at} : this.frames;
                this.port.postMessage(message, [this.frames.buffer]);
                this.frames = new Float32Array(1024);
                this.used = 0;
            }
        }
        return true;
    }
}
registerProcessor('home-voice-input', HomeVoiceInput);
