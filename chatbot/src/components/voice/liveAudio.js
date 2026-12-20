// Audio for Gemini Live: the microphone streamed as 16 kHz 16-bit PCM in short chunks, and the
// model's 24 kHz PCM played back gap-free through Web Audio (and the avatar's analyser).

import { pcm16ToFloat32 } from "./pcmStream";

export const LIVE_INPUT_SAMPLE_RATE = 16000;
export const LIVE_OUTPUT_SAMPLE_RATE = 24000;

// Averages source samples into 16 kHz 16-bit PCM (simple low-pass + decimation).
export const downsampleToInt16 = (input, sourceRate, targetRate = LIVE_INPUT_SAMPLE_RATE) => {
  if (!input.length || sourceRate <= 0) return new Int16Array(0);
  const ratio = sourceRate / targetRate;
  const outputLength = Math.floor(input.length / ratio);
  const output = new Int16Array(outputLength);
  for (let index = 0; index < outputLength; index += 1) {
    const start = Math.floor(index * ratio);
    const end = Math.min(input.length, Math.max(start + 1, Math.floor((index + 1) * ratio)));
    let sum = 0;
    for (let source = start; source < end; source += 1) sum += input[source];
    const sample = Math.max(-1, Math.min(1, sum / (end - start)));
    output[index] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
  }
  return output;
};

export const bytesToBase64 = (bytes) => {
  let binary = "";
  const step = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += step) {
    binary += String.fromCharCode.apply(null, bytes.subarray(offset, offset + step));
  }
  return btoa(binary);
};

export const int16ToBase64 = (samples) =>
  bytesToBase64(new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength));

export const base64ToBytes = (base64) => {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
};

/**
 * Streams the microphone to `onChunk(int16Samples)` about every `chunkMs` milliseconds as 16 kHz
 * PCM. Returns { stop() }. Uses its own AudioContext so the playback context is never affected.
 */
export const createMicStreamer = async (stream, onChunk, { chunkMs = 100 } = {}) => {
  const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
  if (!AudioContextCtor) throw new Error("Live voice needs Web Audio, which this browser doesn't support.");
  const context = new AudioContextCtor();
  if (typeof context.createScriptProcessor !== "function") {
    await context.close();
    throw new Error("Live voice needs Web Audio, which this browser doesn't support.");
  }
  const source = context.createMediaStreamSource(stream);
  const processor = context.createScriptProcessor(2048, 1, 1);
  const mute = context.createGain();
  mute.gain.value = 0;
  const samplesPerChunk = Math.round((context.sampleRate * chunkMs) / 1000);
  let pending = [];
  let pendingLength = 0;
  let stopped = false;

  processor.onaudioprocess = (event) => {
    if (stopped) return;
    const input = event.inputBuffer;
    if (!input.numberOfChannels || !input.length) return;
    const samples = new Float32Array(input.length);
    for (let channel = 0; channel < input.numberOfChannels; channel += 1) {
      const data = input.getChannelData(channel);
      for (let index = 0; index < input.length; index += 1) samples[index] += data[index] / input.numberOfChannels;
    }
    pending.push(samples);
    pendingLength += samples.length;
    if (pendingLength < samplesPerChunk) return;
    const joined = new Float32Array(pendingLength);
    let offset = 0;
    pending.forEach((part) => {
      joined.set(part, offset);
      offset += part.length;
    });
    pending = [];
    pendingLength = 0;
    const pcm = downsampleToInt16(joined, context.sampleRate);
    if (pcm.length) onChunk(pcm);
  };
  source.connect(processor);
  processor.connect(mute);
  mute.connect(context.destination);
  if (context.state === "suspended") await context.resume().catch(() => {});

  return {
    stop() {
      if (stopped) return;
      stopped = true;
      processor.onaudioprocess = null;
      try {
        source.disconnect();
        processor.disconnect();
        mute.disconnect();
      } catch {
        /* already disconnected */
      }
      context.close().catch(() => {});
    },
  };
};

/**
 * Plays streamed 16-bit mono PCM pieces back to back. clear() stops at once (the person
 * interrupted); onIdle() runs when the last scheduled piece has finished playing.
 */
export const createPcmPlayer = ({ context, destination, sampleRate = LIVE_OUTPUT_SAMPLE_RATE, onIdle = null, leadSeconds = 0.05 }) => {
  const sources = new Set();
  let nextTime = 0;
  let generation = 0;

  return {
    push(bytes) {
      const usable = bytes.length - (bytes.length % 2);
      if (!usable) return;
      const samples = pcm16ToFloat32(usable === bytes.length ? bytes : bytes.subarray(0, usable));
      const buffer = context.createBuffer(1, samples.length, sampleRate);
      buffer.getChannelData(0).set(samples);
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(destination);
      const startAt = Math.max(nextTime, context.currentTime + leadSeconds);
      const playingGeneration = generation;
      source.onended = () => {
        sources.delete(source);
        if (!sources.size && playingGeneration === generation) onIdle?.();
      };
      sources.add(source);
      source.start(startAt);
      nextTime = startAt + buffer.duration;
    },
    clear() {
      generation += 1;
      sources.forEach((source) => {
        try {
          source.stop();
        } catch {
          /* already stopped */
        }
      });
      sources.clear();
      nextTime = 0;
    },
    isPlaying: () => sources.size > 0,
  };
};
