const aheadSeconds = 0.035;
const bufferedChunks = 3;
const seekDelayMs = 55;
const requestTimeoutMs = 12000;

// All positions are source PCM frames, even when the output device resamples.
export class ReviewPlayback {
  constructor(pcm, chunkUrl, changed) {
    if (![pcm.sampleRate, pcm.chunkFrames, pcm.frames, pcm.channels].every((value) => Number.isSafeInteger(value) && value > 0)) {
      throw new Error("리뷰 오디오 형식이 올바르지 않습니다.");
    }
    this.pcm = pcm;
    this.chunkUrl = chunkUrl;
    this.changed = changed;
    this.chunks = new Map();
    this.requests = new Map();
    this.errors = new Set();
    this.nodes = new Map();
    this.frame = 0;
    this.playEnd = pcm.frames;
    this.scheduledEnd = 0;
    this.status = "paused";
    this.playAttempt = 0;
    this.listening = Array(pcm.channels).fill(true);
    this.ranges = Array.from({ length: pcm.channels }, () => []);
    this.previewPatches = [];
  }

  get active() {
    return this.status === "playing" || this.status === "buffering";
  }

  get position() {
    if (!this.anchor) return this.frame;
    const elapsed = Math.max(0, this.context.currentTime - this.anchor.when);
    return Math.min(this.scheduledEnd, this.anchor.frame + Math.floor(elapsed * this.pcm.sampleRate + 1e-6));
  }

  get time() {
    return this.position / this.pcm.sampleRate;
  }

  frameAt(seconds) {
    return Math.max(0, Math.min(this.pcm.frames, Math.round(seconds * this.pcm.sampleRate)));
  }

  when(frame) {
    return this.anchor.when + (frame - this.anchor.frame) / this.pcm.sampleRate;
  }

  setStatus(status, reason = "") {
    if (this.status === status && this.reason === reason) return;
    this.status = status;
    this.reason = reason;
    this.changed(status, reason);
  }

  openContext() {
    const Context = window.AudioContext || window.webkitAudioContext;
    if (!Context) throw new Error("Web Audio is unavailable");
    try {
      this.context = new Context({ sampleRate: this.pcm.sampleRate, latencyHint: "interactive" });
    } catch {
      this.context = new Context();
    }
    this.splitter = this.context.createChannelSplitter(this.pcm.channels);
    this.mix = this.listening.map((enabled, index) => {
      const gate = this.context.createGain();
      const listen = this.context.createGain();
      gate.gain.value = 0;
      listen.gain.value = Number(enabled);
      this.splitter.connect(gate, index, 0);
      gate.connect(listen);
      listen.connect(this.context.destination);
      return { gate: gate.gain, listen: listen.gain, listenNode: listen, preview: null };
    });
    this.connectPreview();
    this.context.onstatechange = () => {
      if (this.active && this.anchor && this.context.state !== "running") this.fail("interrupted");
      else this.pump();
    };
  }

  play(endSeconds) {
    if (this.active || this.closed) return;
    if (this.frame === this.pcm.frames) this.hold(0);
    this.playEnd = endSeconds === undefined ? this.pcm.frames : this.frameAt(endSeconds);
    if (this.frame >= this.playEnd) return;
    this.errors.clear();
    const attempt = ++this.playAttempt;
    try {
      if (!this.context) this.openContext();
      // Call resume in the original Play/cue gesture, before any network await.
      const resumed = this.context.resume();
      this.contextDeadline = performance.now() + requestTimeoutMs;
      this.setStatus("buffering", "start");
      Promise.resolve(resumed).then(() => this.pump(), () => {
        if (attempt === this.playAttempt && this.active && this.context.state !== "running") this.fail("context");
      });
      this.pump();
    } catch {
      this.fail("context");
    }
  }

  seek(seconds) {
    const frame = this.frameAt(seconds);
    const resume = this.active && frame < this.playEnd;
    this.hold(frame);
    this.errors.clear();
    this.prune(frame);
    if (!resume) {
      this.prune(frame, false);
      this.setStatus("paused");
      return;
    }
    this.contextDeadline = performance.now() + requestTimeoutMs;
    this.seekTimer = setTimeout(() => {
      this.seekTimer = null;
      this.pump();
    }, seekDelayMs);
    this.setStatus("buffering", "seek");
  }

  hold(frame = this.position) {
    clearTimeout(this.timer);
    clearTimeout(this.seekTimer);
    this.seekTimer = null;
    this.frame = frame;
    this.anchor = null;
    this.scheduledEnd = frame;
    if (!this.context || !this.mix) return;
    const now = this.context.currentTime;
    for (const track of this.mix) {
      track.gate.cancelScheduledValues(now);
      track.gate.setValueAtTime(0, now);
      track.preview?.gain.cancelScheduledValues(now);
    }
    for (const node of this.nodes.values()) {
      node.onended = null;
      node.stop();
      node.disconnect();
    }
    this.nodes.clear();
  }

  pause() {
    this.hold();
    this.prune(this.frame, false);
    this.setStatus("paused");
  }

  close() {
    this.closed = true;
    this.pause();
    this.chunks.clear();
    if (this.context) {
      this.context.onstatechange = null;
      this.context.close().catch(() => {});
    }
  }

  fail(reason) {
    this.hold();
    this.prune(this.frame, false);
    this.setStatus("error", reason);
  }

  setListening(index, enabled) {
    this.listening[index] = enabled;
    if (this.mix) this.mix[index].listen.setValueAtTime(Number(enabled), this.context.currentTime);
  }

  setPreview(patches) {
    this.previewPatches = patches.map((patch) => {
      if (!patch) return null;
      const start = this.frameAt(patch.start);
      const end = this.frameAt(patch.end);
      const fade = Math.round((patch.edgeFadeMs || 0) * this.pcm.sampleRate / 1000);
      return { start, end, fade: Math.min(Math.max(0, fade), Math.floor((end - start) / 2)) };
    });
    if (this.mix) this.connectPreview();
  }

  connectPreview() {
    for (const [index, track] of this.mix.entries()) {
      if (Boolean(this.previewPatches[index]) === Boolean(track.preview)) continue;
      track.listenNode.disconnect();
      if (this.previewPatches[index]) {
        track.preview = this.context.createGain();
        track.listenNode.connect(track.preview);
        track.preview.connect(this.context.destination);
      } else {
        track.preview.disconnect();
        track.preview = null;
        track.listenNode.connect(this.context.destination);
      }
    }
  }

  schedulePreview(frame) {
    for (const [index, track] of this.mix.entries()) {
      const patch = this.previewPatches[index];
      if (!track.preview || !patch) continue;
      const { start, end, fade } = patch;
      const gain = track.preview.gain;
      const now = this.context.currentTime;
      gain.cancelScheduledValues(now);
      const initial = frame < start || frame >= end ? 1 : fade > 0
        ? Math.max(0, 1 - (frame - start) / fade, 1 - (end - frame) / fade) : 0;
      gain.setValueAtTime(initial, this.when(frame));
      if (frame >= end) continue;
      if (!fade) {
        if (frame < start) gain.setValueAtTime(0, this.when(start));
        gain.setValueAtTime(1, this.when(end));
        continue;
      }
      if (frame < start) gain.setValueAtTime(1, this.when(start));
      if (frame < start + fade) gain.linearRampToValueAtTime(0, this.when(start + fade));
      if (frame < end - fade) gain.setValueAtTime(0, this.when(end - fade));
      gain.linearRampToValueAtTime(1, this.when(end));
    }
  }

  setGate(ranges, enabled) {
    this.ranges = ranges.map((track) => track.map(({ start, end }) => [this.frameAt(start), this.frameAt(end)])
      .filter(([start, end]) => end > start));
    this.gateEnabled = enabled;
    if (!this.anchor) return;
    const now = this.context.currentTime;
    for (const track of this.mix) track.gate.cancelScheduledValues(now);
    this.scheduleGates(this.position, this.scheduledEnd);
  }

  scheduleGates(from, to) {
    const now = this.context.currentTime;
    for (const [index, track] of this.mix.entries()) {
      const ranges = this.ranges[index];
      let first = 0;
      let last = ranges.length;
      while (first < last) {
        const middle = (first + last) >>> 1;
        if (ranges[middle][1] <= from) first = middle + 1;
        else last = middle;
      }
      const gate = track.gate;
      gate.setValueAtTime(Number(!this.gateEnabled || ranges[first]?.[0] <= from), Math.max(now, this.when(from)));
      if (!this.gateEnabled) continue;
      for (let i = first; i < ranges.length; i++) {
        const [start, end] = ranges[i];
        if (start >= to) break;
        if (start > from) gate.setValueAtTime(1, Math.max(now, this.when(start)));
        if (end < to) gate.setValueAtTime(0, Math.max(now, this.when(end)));
      }
    }
  }

  prune(frame, keepRequests = true) {
    const first = Math.floor(frame / this.pcm.chunkFrames);
    const pastWindow = (index) => index < first || index >= first + bufferedChunks;
    for (const index of this.chunks.keys()) if (pastWindow(index)) this.chunks.delete(index);
    for (const index of this.errors) if (pastWindow(index)) this.errors.delete(index);
    for (const [index, request] of this.requests) {
      if (keepRequests && !pastWindow(index)) continue;
      this.requests.delete(index);
      request.abort();
    }
  }

  async fetchChunk(index) {
    const request = new AbortController();
    this.requests.set(index, request);
    const timeout = setTimeout(() => request.abort(), requestTimeoutMs);
    try {
      let response;
      for (let attempt = 0; ; attempt++) {
        response = await fetch(this.chunkUrl(index), { signal: request.signal });
        if (response.ok || response.status < 500 || attempt === 3) break;
        // A previous decode or another reviewer may briefly exhaust the server's PCM workers.
        await new Promise((resolve) => setTimeout(resolve, 150 * 2 ** attempt));
        if (this.requests.get(index) !== request) return;
        if (request.signal.aborted) throw new Error("PCM download timed out");
      }
      if (!response.ok) throw new Error("PCM download failed");
      const pcm = await response.arrayBuffer();
      if (this.requests.get(index) !== request) return;
      const { channels, frames, chunkFrames, sampleRate } = this.pcm;
      const count = Math.min(chunkFrames, frames - index * chunkFrames);
      if (pcm.byteLength !== count * channels * 2) throw new Error("Incomplete PCM chunk");
      const buffer = this.context.createBuffer(channels, count, sampleRate);
      const samples = new DataView(pcm);
      for (let channel = 0; channel < channels; channel++) {
        const values = buffer.getChannelData(channel);
        for (let frame = 0; frame < count; frame++) {
          values[frame] = samples.getInt16((frame * channels + channel) * 2, true) / 32768;
        }
      }
      this.chunks.set(index, buffer);
    } catch {
      if (this.requests.get(index) === request) this.errors.add(index);
    } finally {
      clearTimeout(timeout);
      if (this.requests.get(index) === request) {
        this.requests.delete(index);
        this.pump();
      }
    }
  }

  schedule(index, buffer) {
    const from = this.scheduledEnd;
    const offset = from - index * this.pcm.chunkFrames;
    const bufferEnd = from + buffer.length - offset;
    const end = Math.min(bufferEnd, this.playEnd);
    this.scheduleGates(from, end);
    const source = this.context.createBufferSource();
    source.buffer = buffer;
    source.connect(this.splitter);
    source.onended = () => {
      if (this.nodes.get(index) !== source) return;
      this.nodes.delete(index);
      source.disconnect();
      this.pump();
    };
    const at = this.when(from);
    const offsetSeconds = offset / this.pcm.sampleRate;
    if (end === bufferEnd) source.start(at, offsetSeconds);
    else source.start(at, offsetSeconds, (end - from) / this.pcm.sampleRate);
    this.nodes.set(index, source);
    this.scheduledEnd = end;
  }

  pump() {
    clearTimeout(this.timer);
    if (this.closed || !this.active || this.seekTimer) return;
    try {
      if (this.context.state === "running") this.fill();
      else if (performance.now() >= this.contextDeadline) this.fail("context");
    } catch {
      this.fail("audio");
    }
    if (this.active) this.timer = setTimeout(() => this.pump(), 80);
  }

  fill() {
    let frame = this.position;
    if (this.anchor && this.context.currentTime >= this.when(this.scheduledEnd)) {
      frame = this.scheduledEnd;
      this.hold(frame);
      if (frame === this.playEnd) {
        this.prune(frame, false);
        this.setStatus("ended");
        return;
      }
      this.setStatus("buffering", "network");
    }
    this.prune(frame);
    const first = Math.floor(frame / this.pcm.chunkFrames);
    for (let index = first; index < first + bufferedChunks && index * this.pcm.chunkFrames < this.playEnd; index++) {
      if (!this.chunks.has(index) && !this.requests.has(index) && !this.errors.has(index)) this.fetchChunk(index);
    }
    if (!this.anchor) {
      if (this.errors.has(first)) return this.fail("network");
      if (!this.chunks.has(first)) return;
      this.anchor = { frame, when: this.context.currentTime + aheadSeconds };
      this.schedulePreview(frame);
    }
    while (this.scheduledEnd < this.playEnd) {
      const index = Math.floor(this.scheduledEnd / this.pcm.chunkFrames);
      const buffer = this.chunks.get(index);
      if (!buffer) break;
      this.schedule(index, buffer);
    }
    this.setStatus("playing");
  }
}
