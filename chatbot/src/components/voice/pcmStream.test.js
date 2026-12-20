import { createPcmStream, isPcmResponse, parseSampleRate, pcm16ToFloat32, pcmStreamToWavBlob, playPcmStream } from "./pcmStream";

const fakeResponse = (pieces, { contentType = "audio/l16; rate=24000; channels=1", fail = false } = {}) => {
  const queue = pieces.map((piece) => new Uint8Array(piece));
  return {
    headers: { get: (name) => (name.toLowerCase() === "content-type" ? contentType : null) },
    body: {
      getReader: () => ({
        read: async () => {
          await new Promise((resolve) => setTimeout(resolve, 1));
          if (queue.length) return { value: queue.shift(), done: false };
          if (fail) throw new Error("network");
          return { value: undefined, done: true };
        },
      }),
    },
  };
};

const fakeContext = () => {
  const started = [];
  return {
    currentTime: 0,
    started,
    createBuffer: (channels, length, rate) => {
      const data = new Float32Array(length);
      return { duration: length / rate, getChannelData: () => data };
    },
    createBufferSource: () => {
      const source = {
        connect: () => {},
        stop: () => {
          source.stopped = true;
        },
        start: (at) => {
          started.push(at);
          setTimeout(() => source.onended && source.onended(), 1);
        },
      };
      return source;
    },
  };
};

test("recognises streamed speech responses and their sample rate", () => {
  expect(isPcmResponse(fakeResponse([]))).toBe(true);
  expect(isPcmResponse({ headers: { get: () => "audio/wav" } })).toBe(false);
  expect(parseSampleRate("audio/l16; rate=16000", null)).toBe(16000);
  expect(parseSampleRate("audio/l16", "22050")).toBe(22050);
  expect(parseSampleRate("audio/l16", null)).toBe(24000);
});

test("rejoins samples split across network pieces", async () => {
  const stream = createPcmStream(fakeResponse([[0x00, 0x40, 0x00], [0xc0]]));
  await stream.finished;
  expect(stream.bytes).toBe(4);
  const samples = stream.chunks.flatMap((chunk) => Array.from(pcm16ToFloat32(chunk)));
  expect(samples).toEqual([0.5, -0.5]);
  expect(pcmStreamToWavBlob(stream).size).toBe(44 + 4);
});

test("plays pieces back to back as they arrive", async () => {
  const context = fakeContext();
  const stream = createPcmStream(fakeResponse([new Array(4800).fill(0), new Array(4800).fill(0)]));
  await playPcmStream({ stream, context, destination: {} });
  expect(context.started.length).toBe(2);
  expect(context.started[1]).toBeCloseTo(context.started[0] + 0.1, 6);
});

test("stops at once when aborted", async () => {
  const controller = new AbortController();
  const stream = createPcmStream(fakeResponse([new Array(4800).fill(0), new Array(4800).fill(0)]));
  const playing = playPcmStream({ stream, context: fakeContext(), destination: {}, signal: controller.signal });
  controller.abort();
  await expect(playing).rejects.toMatchObject({ name: "AbortError" });
});

test("keeps what was said when the stream is cut short, fails when nothing arrived", async () => {
  await playPcmStream({ stream: createPcmStream(fakeResponse([[1, 0]], { fail: true })), context: fakeContext(), destination: {} });
  await expect(
    playPcmStream({ stream: createPcmStream(fakeResponse([], { fail: true })), context: fakeContext(), destination: {} })
  ).rejects.toThrow("network");
});
