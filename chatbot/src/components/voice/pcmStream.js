// Streamed speech from /voice/tts-stream: headerless 16-bit little-endian mono PCM ("audio/l16"),
// read from the fetch response and played through Web Audio while it is still arriving, so the
// first words are heard before the whole sentence has been generated.

const DEFAULT_SAMPLE_RATE = 24000;

export const parseSampleRate = (contentType, header) => {
  const fromHeader = Number(header);
  if (Number.isFinite(fromHeader) && fromHeader > 0) return fromHeader;
  const match = /rate=(\d+)/i.exec(contentType || "");
  return match ? Number(match[1]) : DEFAULT_SAMPLE_RATE;
};

export const isPcmResponse = (response) =>
  /^audio\/l16\b/i.test(response?.headers?.get?.("Content-Type") || "");

// Starts reading at once, so a look-ahead sentence downloads while the current one plays.
// Chunks are kept as Uint8Arrays of an even length (whole 16-bit samples).
export const createPcmStream = (response) => {
  const sampleRate = parseSampleRate(
    response.headers.get("Content-Type"),
    response.headers.get("X-Audio-Sample-Rate")
  );
  const stream = { kind: "pcm", sampleRate, chunks: [], bytes: 0, done: false, error: null };
  let listener = null;
  stream.onUpdate = (fn) => {
    listener = fn;
  };
  const notify = () => listener?.();
  stream.finished = (async () => {
    const reader = response.body.getReader();
    let carry = null; // an odd trailing byte waits for the next piece
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        let bytes = value;
        if (carry) {
          const merged = new Uint8Array(carry.length + bytes.length);
          merged.set(carry);
          merged.set(bytes, carry.length);
          bytes = merged;
          carry = null;
        }
        const even = bytes.length - (bytes.length % 2);
        if (even < bytes.length) carry = bytes.slice(even);
        if (even) {
          stream.chunks.push(bytes.slice(0, even));
          stream.bytes += even;
          notify();
        }
      }
    } catch (err) {
      stream.error = err;
    } finally {
      stream.done = true;
      notify();
    }
  })();
  return stream;
};

export const pcm16ToFloat32 = (bytes) => {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const samples = new Float32Array(bytes.byteLength / 2);
  for (let index = 0; index < samples.length; index += 1) {
    samples[index] = view.getInt16(index * 2, true) / 32768;
  }
  return samples;
};

// The whole stream as a WAV file, for browsers without Web Audio (waits for the end).
export const pcmStreamToWavBlob = (stream) => {
  const dataLength = stream.chunks.reduce((total, chunk) => total + chunk.length, 0);
  const buffer = new ArrayBuffer(44 + dataLength);
  const view = new DataView(buffer);
  const ascii = (offset, text) => [...text].forEach((char, i) => view.setUint8(offset + i, char.charCodeAt(0)));
  ascii(0, "RIFF");
  view.setUint32(4, 36 + dataLength, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, stream.sampleRate, true);
  view.setUint32(28, stream.sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  ascii(36, "data");
  view.setUint32(40, dataLength, true);
  let offset = 44;
  stream.chunks.forEach((chunk) => {
    new Uint8Array(buffer, offset, chunk.length).set(chunk);
    offset += chunk.length;
  });
  return new Blob([buffer], { type: "audio/wav" });
};

/**
 * Plays a PCM stream gap-free through `destination` (e.g. the avatar's analyser), scheduling each
 * piece right after the previous one as it arrives. Resolves when the last piece has finished
 * playing; rejects with an AbortError when `signal` aborts (all playback stops at once).
 */
export const playPcmStream = ({ stream, context, destination, signal, leadSeconds = 0.05 }) =>
  new Promise((resolve, reject) => {
    const sources = new Set();
    let nextTime = 0;
    let index = 0;
    let settled = false;

    const settle = (error) => {
      if (settled) return;
      settled = true;
      stream.onUpdate(null);
      signal?.removeEventListener("abort", onAbort);
      if (error) {
        sources.forEach((source) => {
          try {
            source.stop();
          } catch {
            /* already stopped */
          }
        });
        sources.clear();
        reject(error);
      } else {
        resolve();
      }
    };
    const onAbort = () => settle(new DOMException("The operation was aborted.", "AbortError"));
    if (signal?.aborted) {
      onAbort();
      return;
    }
    signal?.addEventListener("abort", onAbort, { once: true });

    const finishIfDone = () => {
      if (!stream.done || index < stream.chunks.length || sources.size) return;
      // A stream that failed before any audio is an error; one cut short keeps what was said.
      settle(stream.error && !stream.bytes ? stream.error : null);
    };

    const schedule = () => {
      if (settled) return;
      while (index < stream.chunks.length) {
        const samples = pcm16ToFloat32(stream.chunks[index]);
        index += 1;
        if (!samples.length) continue;
        const buffer = context.createBuffer(1, samples.length, stream.sampleRate);
        buffer.getChannelData(0).set(samples);
        const source = context.createBufferSource();
        source.buffer = buffer;
        source.connect(destination);
        // Right after the previous piece; after an underrun, start again just ahead of now.
        const startAt = Math.max(nextTime, context.currentTime + leadSeconds);
        source.onended = () => {
          sources.delete(source);
          finishIfDone();
        };
        sources.add(source);
        source.start(startAt);
        nextTime = startAt + buffer.duration;
      }
      finishIfDone();
    };

    stream.onUpdate(schedule);
    schedule();
  });
