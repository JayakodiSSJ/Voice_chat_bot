import { createLiveSession } from "./liveSession";
import { base64ToBytes, downsampleToInt16, int16ToBase64 } from "./liveAudio";

const tick = () => new Promise((resolve) => setTimeout(resolve, 5));

const makeFakeSocket = (sockets) =>
  class FakeSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 0;
      this.sent = [];
      sockets.push(this);
      setTimeout(() => {
        this.readyState = 1;
        if (this.onopen) this.onopen();
      }, 1);
    }
    send(text) {
      this.sent.push(JSON.parse(text));
    }
    close(code) {
      this.readyState = 3;
      this.closedWith = code;
      setTimeout(() => this.onclose && this.onclose({ code }), 1);
    }
    server(message) {
      this.onmessage({ data: JSON.stringify(message) });
    }
  };

test("runs a live call: setup, audio, transcripts, tool calls and resumption", async () => {
  const sockets = [];
  const starts = [];
  const seen = { audio: 0, input: [], output: [], turns: 0, interrupted: 0, queries: [] };
  const session = createLiveSession({
    WebSocketImpl: makeFakeSocket(sockets),
    startSession: async (handle) => {
      starts.push(handle);
      return { token: `tok${starts.length}`, ws_url: "wss://example/live", setup: { model: "models/gemini-3.8-live" } };
    },
    onAudio: () => {
      seen.audio += 1;
    },
    onInputText: (text) => seen.input.push(text),
    onOutputText: (text) => seen.output.push(text),
    onTurnComplete: () => {
      seen.turns += 1;
    },
    onInterrupted: () => {
      seen.interrupted += 1;
    },
    onToolCall: async (call) => {
      seen.queries.push(call.args.query);
      return { results: [{ title: "Packages", text: "Fiber 30 Mbps" }] };
    },
  });

  const connecting = session.connect();
  await tick();
  const first = sockets[0];
  expect(first.url).toBe("wss://example/live?access_token=tok1");
  expect(first.sent[0]).toEqual({ setup: { model: "models/gemini-3.8-live" } });
  first.server({ setupComplete: {} });
  await connecting;
  expect(session.ready).toBe(true);

  session.sendAudio(new Int16Array([1, -1]));
  const audio = first.sent[1].realtimeInput.audio;
  expect(audio.mimeType).toBe("audio/pcm;rate=16000");
  expect(Array.from(new Int16Array(base64ToBytes(audio.data).buffer))).toEqual([1, -1]);

  first.server({ serverContent: { inputTranscription: { text: "මට package එකක් ඕනෙ" } } });
  first.server({
    serverContent: {
      modelTurn: { parts: [{ inlineData: { mimeType: "audio/pcm;rate=24000", data: int16ToBase64(new Int16Array([5])) } }] },
      outputTranscription: { text: "හරි" },
    },
  });
  first.server({ serverContent: { interrupted: true } });
  first.server({ serverContent: { turnComplete: true } });
  first.server({ toolCall: { functionCalls: [{ id: "c1", name: "search_documents", args: { query: "fiber" } }] } });
  await tick();
  await tick();
  expect(seen.input).toEqual(["මට package එකක් ඕනෙ"]);
  expect(seen.output).toEqual(["හරි"]);
  expect(seen.audio).toBe(1);
  expect(seen.interrupted).toBe(1);
  expect(seen.turns).toBe(1);
  expect(seen.queries).toEqual(["fiber"]);
  const reply = first.sent.find((message) => message.toolResponse);
  expect(reply.toolResponse.functionResponses[0].id).toBe("c1");

  first.server({ sessionResumptionUpdate: { newHandle: "h-1", resumable: true } });
  first.server({ goAway: { timeLeft: "10s" } });
  await tick();
  await tick();
  expect(starts[1]).toBe("h-1");
  const second = sockets[1];
  expect(second.sent[0].setup.sessionResumption).toEqual({ handle: "h-1" });
  second.server({ setupComplete: {} });
  await tick();
  expect(first.closedWith).toBe(1000);

  session.close();
  expect(second.sent.some((message) => message.realtimeInput && message.realtimeInput.audioStreamEnd)).toBe(true);
});

test("downsamples microphone audio to 16 kHz", () => {
  expect(downsampleToInt16(new Float32Array(4800).fill(0.5), 48000).length).toBe(1600);
});
