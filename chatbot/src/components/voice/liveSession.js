// A Gemini Live conversation over a WebSocket, opened directly from the browser with a single-use
// token from our backend (/api/auth/voice/live/session). The backend also supplies the "setup"
// message: model, male voice, the agent's instructions and the document-search tool.
//
// Handles: setup, streaming microphone audio, the model's audio and transcripts, interruptions
// (barge-in), tool calls (answered through `onToolCall`), and reconnecting with session
// resumption when Google closes a connection (about every 10 minutes).

import { base64ToBytes, int16ToBase64, LIVE_INPUT_SAMPLE_RATE } from "./liveAudio";

const parseMessage = async (data) => {
  if (typeof data === "string") return JSON.parse(data);
  if (typeof Blob !== "undefined" && data instanceof Blob) return JSON.parse(await data.text());
  return JSON.parse(new TextDecoder("utf-8").decode(data));
};

export const createLiveSession = ({
  startSession, // async (resumeHandle) => { token, ws_url, setup }
  onReady,
  onAudio, // (Uint8Array pcm16 @ 24 kHz)
  onInterrupted,
  onInputText,
  onOutputText,
  onTurnComplete,
  onToolCall, // async ({ id, name, args }) => response object
  onToolActivity, // (active: boolean)
  onUsage,
  onClose, // (event) the call ended and could not be resumed
  onError,
  WebSocketImpl = typeof WebSocket !== "undefined" ? WebSocket : null,
}) => {
  let socket = null;
  let ready = false;
  let closedByUser = false;
  let resumeHandle = null;
  let reconnecting = false;
  let messageQueue = Promise.resolve();
  const cancelledCalls = new Set();

  const send = (target, message) => {
    if (target && target.readyState === 1) target.send(JSON.stringify(message));
  };

  const handleToolCall = async (target, toolCall) => {
    const calls = Array.isArray(toolCall?.functionCalls) ? toolCall.functionCalls : [];
    if (!calls.length) return;
    onToolActivity?.(true);
    try {
      const functionResponses = await Promise.all(
        calls.map(async (call) => {
          let response;
          try {
            response = await onToolCall(call);
          } catch (err) {
            response = { error: err?.message || "The tool failed." };
          }
          return { id: call.id, name: call.name, response: response || {} };
        })
      );
      const live = functionResponses.filter((item) => !cancelledCalls.has(item.id));
      if (live.length) send(target, { toolResponse: { functionResponses: live } });
    } finally {
      onToolActivity?.(false);
    }
  };

  const handleMessage = (target, message) => {
    if (message.usageMetadata) onUsage?.(message.usageMetadata);
    const content = message.serverContent;
    if (content) {
      if (content.interrupted) onInterrupted?.();
      if (content.inputTranscription?.text) onInputText?.(content.inputTranscription.text);
      if (content.outputTranscription?.text) onOutputText?.(content.outputTranscription.text);
      const parts = content.modelTurn?.parts || [];
      parts.forEach((part) => {
        const blob = part.inlineData;
        if (blob?.data && String(blob.mimeType || "audio/pcm").startsWith("audio/")) {
          onAudio?.(base64ToBytes(blob.data));
        }
      });
      if (content.turnComplete) onTurnComplete?.();
    }
    if (message.toolCall) void handleToolCall(target, message.toolCall);
    if (message.toolCallCancellation?.ids) message.toolCallCancellation.ids.forEach((id) => cancelledCalls.add(id));
    if (message.sessionResumptionUpdate) {
      const update = message.sessionResumptionUpdate;
      resumeHandle = update.resumable && update.newHandle ? update.newHandle : resumeHandle;
    }
    if (message.goAway) void reconnect(); // Google is about to close this connection
  };

  const open = async (handle) => {
    const info = await startSession(handle);
    const setup = { ...info.setup };
    if (handle) setup.sessionResumption = { handle };
    const url = `${info.ws_url}?access_token=${encodeURIComponent(info.token)}`;
    return new Promise((resolve, reject) => {
      const ws = new WebSocketImpl(url);
      let settled = false;
      ws.onopen = () => send(ws, { setup });
      ws.onmessage = (event) => {
        messageQueue = messageQueue
          .then(() => parseMessage(event.data))
          .then((message) => {
            if (message.setupComplete !== undefined) {
              const previous = socket;
              socket = ws;
              ready = true;
              if (previous && previous !== ws) previous.close(1000, "resumed");
              if (!settled) {
                settled = true;
                resolve();
              }
              onReady?.();
              return;
            }
            if (ws === socket) handleMessage(ws, message);
          })
          .catch((err) => console.warn("Ignored a Gemini Live message:", err));
      };
      ws.onerror = () => {
        if (!settled) {
          settled = true;
          reject(new Error("Could not connect to Gemini Live."));
        }
      };
      ws.onclose = (event) => {
        if (!settled) {
          settled = true;
          reject(new Error(event.reason || `Gemini Live closed the connection (code ${event.code}).`));
          return;
        }
        if (ws !== socket) return; // an old connection replaced by a resumed one
        ready = false;
        if (closedByUser) return;
        if (resumeHandle && !reconnecting) void reconnect();
        else onClose?.(event);
      };
    });
  };

  const reconnect = async () => {
    if (reconnecting || closedByUser || !resumeHandle) return;
    reconnecting = true;
    try {
      await open(resumeHandle);
    } catch (err) {
      if (!closedByUser) onError?.(err);
    } finally {
      reconnecting = false;
    }
  };

  return {
    connect: () => {
      if (!WebSocketImpl) return Promise.reject(new Error("This browser can't open a live voice connection."));
      closedByUser = false;
      return open(null);
    },
    sendAudio(samples) {
      if (!ready || !samples?.length) return;
      send(socket, {
        realtimeInput: { audio: { data: int16ToBase64(samples), mimeType: `audio/pcm;rate=${LIVE_INPUT_SAMPLE_RATE}` } },
      });
    },
    close() {
      closedByUser = true;
      ready = false;
      send(socket, { realtimeInput: { audioStreamEnd: true } });
      try {
        socket?.close(1000, "stopped");
      } catch {
        /* already closed */
      }
      socket = null;
    },
    get ready() {
      return ready;
    },
  };
};
