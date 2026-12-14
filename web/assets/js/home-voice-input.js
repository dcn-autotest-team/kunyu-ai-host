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
        const mic = inputs[0]?.[0], micRight = this.output && inputs[0]?.[1];
        const left = inputs[1]?.[0], right = inputs[1]?.[1];
        // Keep the normal mono mix unless it cancels the speaker signal.
        // Anti-phase stereo still echoes from either physical speaker. Use
        // the side component then, on the reference branch only.
        let side = false;
        if (right) {
            let midPower = 0, sidePower = 0;
            for (let i=0; i<left.length; i++) {
                midPower += (left[i]+right[i])**2;
                sidePower += (left[i]-right[i])**2;
            }
            side = sidePower > 4*midPower;
        }
        if (mic) for (let i=0; i<mic.length; i++) {
            if (!this.used) this.at = (currentFrame + i) / sampleRate;
            if (this.output) this.output[this.used] = right
                ? (left[i] + (side ? -right[i] : right[i])) / 2 : left?.[i] || 0;
            this.frames[this.used++] = micRight ? (mic[i]+micRight[i])/2 : mic[i];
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
