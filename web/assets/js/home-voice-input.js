// Raw mic samples stay on this device until speech activity starts a turn.
class HomeVoiceInput extends AudioWorkletProcessor {
    constructor() { super(); this.frames = new Float32Array(1024); this.used = 0; }
    process(inputs) {
        const input = inputs[0]?.[0];
        if (input) for (const sample of input) {
            this.frames[this.used++] = sample;
            if (this.used === this.frames.length) {
                this.port.postMessage(this.frames, [this.frames.buffer]);
                this.frames = new Float32Array(1024);
                this.used = 0;
            }
        }
        return true;
    }
}
registerProcessor('home-voice-input', HomeVoiceInput);
