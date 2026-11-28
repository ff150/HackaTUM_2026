class QuestionPcmProcessor extends AudioWorkletProcessor {
  constructor({ processorOptions: { frameSamples } }) {
    super();
    this.frame = new Float32Array(frameSamples);
    this.offset = 0;
  }

  process(inputs) {
    const channel = inputs[0]?.[0];
    if (!channel) return false;

    for (const sample of channel) {
      this.frame[this.offset++] = sample;
      if (this.offset === this.frame.length) {
        const frame = this.frame;
        this.frame = new Float32Array(frame.length);
        this.offset = 0;
        this.port.postMessage(frame, [frame.buffer]);
      }
    }
    return false;
  }
}

registerProcessor("question-pcm", QuestionPcmProcessor);
