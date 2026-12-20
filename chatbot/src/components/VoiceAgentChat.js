import React, { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { FiMic, FiSquare, FiVolume2, FiVolumeX } from "react-icons/fi";
import AgentChatShell from "./AgentChatShell";
import AvatarStage from "./voice/AvatarStage";
import { VOICE_LANGUAGES } from "./voice/languages";
import { createPcmWavRecorder, stopAudioPlayback } from "./voice/audioUtils";
import { createVoiceActivityDetector } from "./voice/voiceActivity";
import { fetchTtsWithRetry, quotaErrorMessage } from "./voice/voiceRequests";
import { splitIntoSpeechChunks } from "./voice/speechChunks";
import { readSseEvents } from "./voice/sseEvents";
import { createPcmStream, isPcmResponse, pcmStreamToWavBlob, playPcmStream } from "./voice/pcmStream";
import { createLiveSession } from "./voice/liveSession";
import { createMicStreamer, createPcmPlayer } from "./voice/liveAudio";
import { URL } from "../urls";
import { getToken } from "../auth/authClient";
import "./VoiceAgentChat.css";

const apiErrorMessage = (data, status) => data?.message || data?.error || `HTTP ${status}`;

const logVoiceDiagnostic = (event, details = {}) => {
  if (process.env.NODE_ENV === "development") {
    console.info("[voice]", { event, ...details });
  }
};

const getWavMetadata = async (blob) => {
  if (!blob || blob.size < 44) return null;
  const buffer = await blob.arrayBuffer();
  const view = new DataView(buffer);
  if (view.getUint32(0, false) !== 0x52494646 || view.getUint32(8, false) !== 0x57415645) {
    return null;
  }
  const sampleRate = view.getUint32(24, true);
  const channels = view.getUint16(22, true);
  const bitsPerSample = view.getUint16(34, true);
  const dataBytes = view.getUint32(40, true);
  const bytesPerSecond = sampleRate * channels * (bitsPerSample / 8);
  return {
    sampleRate,
    channels,
    durationSeconds: bytesPerSecond ? Number((dataBytes / bytesPerSecond).toFixed(2)) : null,
  };
};

const isAgentExpired = (agent) => {
  if (!agent) return false;
  if (agent.expire_date) {
    return new Date() > new Date(agent.expire_date);
  }
  if (!agent.created_at) return false;
  const createdAt = new Date(agent.created_at);
  const expiryDate = new Date(createdAt.getTime() + 30 * 24 * 60 * 60 * 1000);
  return new Date() > expiryDate;
};

// Auto-stop tuning: how loud counts as speech, how long a silence has to last
// before we treat it as "done talking", and a hard cap so listening can never
// hang open forever if the mic picks up constant background noise.
const SPEECH_RMS_THRESHOLD = 0.015;
const SPEECH_START_MS = 180;
const SILENCE_STOP_MS = 700;
const NO_SPEECH_STOP_MS = 8000;
const MAX_RECORDING_MS = 20000;
// Spoken when speech recognition returns nothing, so the agent never looks frozen.
const NOT_HEARD_ENGLISH = "Sorry, I didn't catch that. Could you say it again?";
const NOT_HEARD_SINHALA = "සමාවෙන්න, මට ඒක හරියට ඇහුණේ නැහැ. කරුණාකර නැවත කියන්න.";
const NO_ANSWER_ENGLISH = "Sorry, I don't have an answer for that.";
const NO_ANSWER_SINHALA = "සමාවෙන්න, ඒකට මට පිළිතුරක් නැහැ.";
// "auto" (default), "en" or "si". A new key, so everyone starts on Auto after this change.
const VOICE_LANGUAGE_KEY = "voiceLanguageMode";
const LANGUAGE_MODES = ["auto", "en", "si"];
// "true" when the person turned on Live mode (Gemini Live speech-to-speech).
const LIVE_MODE_KEY = "voiceLiveMode";
const computeRms = (dataArray) => {
  let sumSquares = 0;
  for (let i = 0; i < dataArray.length; i += 1) {
    const normalized = (dataArray[i] - 128) / 128;
    sumSquares += normalized * normalized;
  }
  return Math.sqrt(sumSquares / dataArray.length);
};

const YES_WORDS = ["yes", "yeah", "yep", "yup", "correct", "right", "confirm", "confirmed", "ok", "okay", "sure", "go ahead", "submit", "sounds good"];
const NO_WORDS = ["no", "nope", "not right", "wrong", "incorrect", "change", "edit", "redo", "cancel", "hold on", "wait"];

const parseYesNo = (text) => {
  const normalized = String(text || "").toLowerCase();
  if (YES_WORDS.some((word) => normalized.includes(word))) return "yes";
  if (NO_WORDS.some((word) => normalized.includes(word))) return "no";
  return null;
};

const matchesFieldLabel = (text, label) => {
  const normalizedText = String(text || "").toLowerCase().trim();
  const normalizedLabel = String(label || "").toLowerCase().trim();
  if (!normalizedText || !normalizedLabel) return false;
  return normalizedText.includes(normalizedLabel) || normalizedLabel.includes(normalizedText);
};

const matchOption = (text, options) => {
  const normalizedText = String(text || "").toLowerCase();
  return (
    options.find((option) => {
      const normalizedOption = String(option || "").toLowerCase();
      return normalizedOption && (normalizedText.includes(normalizedOption) || normalizedOption.includes(normalizedText));
    }) || null
  );
};

// Mirrors controlTypeForField/inputTypeForField in CustomAgentChat.js's InlineAgentForm.
const validateFieldAnswer = (field, rawText) => {
  const text = String(rawText || "").trim();
  const controlType = String(field?.inputType || field?.type || "text").toLowerCase();
  const options = Array.isArray(field?.options) ? field.options : [];

  if (!text) {
    return field?.required ? { ok: false, reason: "empty" } : { ok: true, value: "" };
  }

  if (options.length && (controlType.includes("dropdown") || controlType.includes("select") || controlType.includes("radio"))) {
    const matched = matchOption(text, options);
    return matched ? { ok: true, value: matched } : { ok: false, reason: "no_match" };
  }

  if (controlType.includes("checkbox")) {
    const yn = parseYesNo(text);
    return yn ? { ok: true, value: yn === "yes" } : { ok: false, reason: "unclear" };
  }

  return { ok: true, value: text };
};

const VoiceAgentChat = ({ userRole }) => {
  const { agentId } = useParams();
  const [agent, setAgent] = useState(null);
  const [agentState, setAgentState] = useState("idle");
  const [conversationActive, setConversationActive] = useState(false);
  const [serviceDisconnected, setServiceDisconnected] = useState(false);
  const [language, setLanguage] = useState(() => {
    try {
      const saved = window.localStorage.getItem(VOICE_LANGUAGE_KEY);
      return LANGUAGE_MODES.includes(saved) ? saved : "auto";
    } catch {
      return "auto";
    }
  });
  // Language of the current conversation turn ("en" or "si"). On Auto it follows what the
  // person last spoke, as reported by speech recognition; otherwise it is the chosen language.
  const turnLanguageRef = useRef(language === "auto" ? null : language);
  const replyLanguage = () => (language === "auto" ? turnLanguageRef.current : language);
  const chooseLanguage = (code) => {
    if (code !== "auto") turnLanguageRef.current = code;
    setLanguage(code);
    try {
      window.localStorage.setItem(VOICE_LANGUAGE_KEY, code);
    } catch {
      /* the choice just is not remembered */
    }
  };
  const [turns, setTurns] = useState([]);
  const [error, setError] = useState("");
  const [formSession, setFormSession] = useState(null);
  const [manualFieldValue, setManualFieldValue] = useState("");
  const [micSupported] = useState(() => Boolean(
    navigator.mediaDevices?.getUserMedia &&
    (window.AudioContext || window.webkitAudioContext)?.prototype?.createScriptProcessor
  ));

  const activeChatIdRef = useRef(null);
  const continuousSessionRef = useRef(false);
  const voiceSessionIdRef = useRef(0);
  const stopConversationRef = useRef(null);
  const chatRequestControllerRef = useRef(null);
  const transcriptionRequestControllerRef = useRef(null);
  const speechRequestControllerRef = useRef(null);
  const resumeListeningTimeoutRef = useRef(null);
  const emptyTranscriptStreakRef = useRef(0);
  const streamSupportedRef = useRef(true);
  const turnsRef = useRef([]);
  const agentRef = useRef(null);
  const formSessionRef = useRef(null);
  const streamRef = useRef(null);
  const pcmRecorderRef = useRef(null);
  const pcmRecorderSessionRef = useRef(null);
  const audioPlayerRef = useRef(null);
  const audioObjectUrlRef = useRef(null);
  const speechAudioContextRef = useRef(null);
  const speechAudioSourceRef = useRef(null);
  const speechAnalyserRef = useRef(null);
  const speechAnalyserDataRef = useRef(null);
  const speechAnalyserFrameRef = useRef(null);
  const speechAudioLevelRef = useRef(0);
  // Streamed Gemini speech (/voice/tts-stream); turned off for an older backend without it.
  const ttsStreamSupportedRef = useRef(true);
  const pcmPlayingRef = useRef(false);
  // Live mode: one live Gemini connection hears the microphone and speaks back (voice/liveSession.js).
  const [liveMode, setLiveMode] = useState(() => {
    try {
      return window.localStorage.getItem(LIVE_MODE_KEY) === "true";
    } catch {
      return false;
    }
  });
  const chooseLiveMode = (on) => {
    setLiveMode(on);
    try {
      window.localStorage.setItem(LIVE_MODE_KEY, on ? "true" : "false");
    } catch {
      /* the choice just is not remembered */
    }
  };
  const liveSessionRef = useRef(null);
  const liveMicRef = useRef(null);
  const livePlayerRef = useRef(null);
  const liveTurnRef = useRef({ index: 0, user: "", assistant: "", usage: null });
  const liveSearchingRef = useRef(false);
  const audioContextRef = useRef(null);
  const voiceActivityDetectorRef = useRef(null);
  const silenceRafRef = useRef(null);
  const hasSpokenRef = useRef(false);
  const recordingTimeoutRef = useRef(null);
  const recordingStartedAtRef = useRef(null);
  const speechActiveRef = useRef(false);
  const recordingSetupRef = useRef(false);

  const setConversationMode = (active, updateUi = true) => {
    continuousSessionRef.current = active;
    if (updateUi) setConversationActive(active);
    if (!active && resumeListeningTimeoutRef.current !== null) {
      window.clearTimeout(resumeListeningTimeoutRef.current);
      resumeListeningTimeoutRef.current = null;
    }
  };

  const resumeConversationListening = () => {
    if (!continuousSessionRef.current) return;
    logVoiceDiagnostic("session_recovery", { nextState: "listening" });
    if (resumeListeningTimeoutRef.current !== null) {
      window.clearTimeout(resumeListeningTimeoutRef.current);
    }
    setAgentState("recovering");
    resumeListeningTimeoutRef.current = window.setTimeout(() => {
      resumeListeningTimeoutRef.current = null;
      if (continuousSessionRef.current) {
        setAgentState("listening");
        void startRecording();
      }
    }, 500);
  };

  const prepareSpeechAnalyser = async (audioElement) => {
    const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextCtor || !audioElement) return false;
    try {
      if (!speechAudioContextRef.current) {
        speechAudioContextRef.current = new AudioContextCtor();
        speechAnalyserRef.current = speechAudioContextRef.current.createAnalyser();
        speechAnalyserRef.current.fftSize = 512;
        speechAnalyserDataRef.current = new Uint8Array(speechAnalyserRef.current.fftSize);
        speechAudioSourceRef.current = speechAudioContextRef.current.createMediaElementSource(audioElement);
        speechAudioSourceRef.current.connect(speechAnalyserRef.current);
        speechAnalyserRef.current.connect(speechAudioContextRef.current.destination);
      }
      if (speechAudioContextRef.current.state === "suspended") {
        await speechAudioContextRef.current.resume();
      }
      return true;
    } catch (err) {
      console.warn("Audio-synchronized avatar movement is unavailable:", err);
      speechAudioLevelRef.current = 0;
      return false;
    }
  };

  // Follows the speech loudness for the avatar's mouth while `audioElementOrIsPlaying` (the audio
  // element, or a function saying whether streamed speech is still playing) is playing.
  const startSpeechAnalyser = (audioElementOrIsPlaying) => {
    if (!speechAnalyserRef.current || !speechAnalyserDataRef.current) return;
    if (speechAnalyserFrameRef.current !== null) {
      cancelAnimationFrame(speechAnalyserFrameRef.current);
    }
    const isPlaying =
      typeof audioElementOrIsPlaying === "function"
        ? audioElementOrIsPlaying
        : () => !audioElementOrIsPlaying.paused && !audioElementOrIsPlaying.ended;
    const sample = () => {
      if (!isPlaying()) {
        speechAudioLevelRef.current = 0;
        speechAnalyserFrameRef.current = null;
        return;
      }
      speechAnalyserRef.current.getByteTimeDomainData(speechAnalyserDataRef.current);
      const rms = computeRms(speechAnalyserDataRef.current);
      speechAudioLevelRef.current = Math.min(rms * 5, 1);
      speechAnalyserFrameRef.current = requestAnimationFrame(sample);
    };
    speechAnalyserFrameRef.current = requestAnimationFrame(sample);
  };

  const stopSpeechAnalyser = () => {
    speechAudioLevelRef.current = 0;
    if (speechAnalyserFrameRef.current !== null) {
      cancelAnimationFrame(speechAnalyserFrameRef.current);
      speechAnalyserFrameRef.current = null;
    }
  };


  useEffect(() => {
    turnsRef.current = turns;
  }, [turns]);

  useEffect(() => {
    agentRef.current = agent;
  }, [agent]);

  useEffect(() => {
    let mounted = true;
    const stopOnPageExit = () => stopConversationRef.current?.({ updateUi: false });
    window.addEventListener("pagehide", stopOnPageExit);
    window.addEventListener("beforeunload", stopOnPageExit);
    const loadAgent = async () => {
      try {
        const jwt = getToken();
        const response = await fetch(URL.AGENT_CONFIGURATION(agentId), {
          headers: {
            "Content-Type": "application/json",
            ...(jwt ? { Authorization: `Bearer ${jwt}` } : {}),
          },
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(apiErrorMessage(data, response.status));
        if (mounted) setAgent(data.agent || null);
      } catch (err) {
        console.error("Failed to load custom agent:", err);
      }
    };
    const checkVoiceReadiness = async () => {
      try {
        const jwt = getToken();
        const response = await fetch(URL.VOICE_READY, {
          headers: {
            ...(jwt ? { Authorization: ["Bearer", jwt].join(" ") } : {}),
          },
        });
        const data = await response.json().catch(() => ({}));
        if (mounted) setServiceDisconnected(!response.ok || data.ready !== true);
      } catch (err) {
        console.error("Voice readiness check failed:", err);
        if (mounted) setServiceDisconnected(true);
      }
    };
    loadAgent();
    checkVoiceReadiness();

    return () => {
      mounted = false;
      window.removeEventListener("pagehide", stopOnPageExit);
      window.removeEventListener("beforeunload", stopOnPageExit);
      stopConversationRef.current?.({ updateUi: false });
      stopSpeechAnalyser();
      speechAudioContextRef.current?.close().catch(() => {});
      speechAudioContextRef.current = null;
      speechAudioSourceRef.current = null;
      speechAnalyserRef.current = null;
      if (silenceRafRef.current !== null) {
        cancelAnimationFrame(silenceRafRef.current);
        silenceRafRef.current = null;
      }
      if (recordingTimeoutRef.current !== null) {
        window.clearTimeout(recordingTimeoutRef.current);
        recordingTimeoutRef.current = null;
      }
      if (resumeListeningTimeoutRef.current !== null) {
        window.clearTimeout(resumeListeningTimeoutRef.current);
        resumeListeningTimeoutRef.current = null;
      }
      audioContextRef.current?.close().catch(() => {});
      audioContextRef.current = null;
      if (audioObjectUrlRef.current) {
        window.URL.revokeObjectURL(audioObjectUrlRef.current);
        audioObjectUrlRef.current = null;
      }
    };
  }, [agentId]);

  const ensureActiveChatSession = async (signal) => {
    if (activeChatIdRef.current) return activeChatIdRef.current;
    const response = await fetch(URL.CHAT_SESSIONS(agentId), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(getToken() ? { Authorization: `Bearer ${getToken()}` } : {}),
      },
      body: JSON.stringify({}),
      signal,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(apiErrorMessage(data, response.status));
    const sessionId = data.session?.id;
    if (!sessionId) throw new Error("Chat session was not created.");
    activeChatIdRef.current = sessionId;
    return sessionId;
  };

  const speakFeed = async (feed, { autoListen = false, onEnd = null } = {}) => {
    const sessionId = voiceSessionIdRef.current;
    const sessionIsCurrent = () => sessionId === voiceSessionIdRef.current;
    // Speak sentence by sentence: the first chunk plays while later chunks are synthesized.
    // `feed(push, signal)` adds chunks as they become available (a streamed answer) or all at once.
    const chunks = [];
    let feedDone = false;
    let feedError = null;
    let notify = null;
    let playIndex = 0;
    const finish = () => {
      if (!sessionIsCurrent()) return;
      speechActiveRef.current = false;
      stopSpeechAnalyser();
      if (autoListen) resumeConversationListening();
      else setAgentState("idle");
      onEnd?.();
    };
    speechActiveRef.current = true;
    const releaseAudioUrl = () => {
      if (audioObjectUrlRef.current) {
        window.URL.revokeObjectURL(audioObjectUrlRef.current);
        audioObjectUrlRef.current = null;
      }
    };
    setAgentState("processing");
    speechRequestControllerRef.current?.abort();
    const requestController = new AbortController();
    speechRequestControllerRef.current = requestController;
    const { signal } = requestController;

    const fetchChunkAudio = async (chunkText, index) => {
      const jwt = getToken();
      const requestStartedAt = performance.now();
      const useStream = ttsStreamSupportedRef.current;
      const response = await fetchTtsWithRetry(useStream ? URL.VOICE_TTS_STREAM : URL.VOICE_TTS, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(jwt ? { Authorization: `Bearer ${jwt}` } : {}),
        },
        body: JSON.stringify({ text: chunkText }),
        signal,
      });
      const provider = response.headers?.get?.("X-Speech-Provider") || "unknown";
      logVoiceDiagnostic("tts_response", {
        chunk: index,
        status: response.status,
        provider,
        waitMs: Math.round(performance.now() - requestStartedAt),
      });
      if (useStream && response.status === 404) {
        // An older backend without streamed speech: use the whole-sentence route from now on.
        ttsStreamSupportedRef.current = false;
        return fetchChunkAudio(chunkText, index);
      }
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        logVoiceDiagnostic("tts_failed", { chunk: index, status: response.status, errorCode: data.error || "unknown" });
        if (response.status === 429) {
          const error = new Error(quotaErrorMessage(data, response.headers?.get?.("Retry-After")));
          error.status = response.status;
          error.quotaExceeded = true;
          throw error;
        }
        throw new Error(apiErrorMessage(data, response.status));
      }
      // Gemini speech arrives as a stream and starts playing with its first piece.
      if (isPcmResponse(response)) return createPcmStream(response);
      const audioBlob = await response.blob();
      if (!audioBlob.size || !audioBlob.type.startsWith("audio/")) {
        throw new Error("The speech service returned an empty or unsupported audio response.");
      }
      return audioBlob;
    };

    // Each chunk's audio is requested at most once; requests run ahead of playback.
    const pendingAudio = [];
    const requestChunk = (index) => {
      if (index < chunks.length && !pendingAudio[index]) {
        pendingAudio[index] = fetchChunkAudio(chunks[index], index);
        // Errors are handled when the chunk is awaited; avoid unhandled-rejection noise.
        pendingAudio[index].catch(() => {});
      }
      return pendingAudio[index];
    };

    const playChunk = (audioEl, audioBlob) =>
      new Promise((resolve, reject) => {
        releaseAudioUrl();
        const audioUrl = window.URL.createObjectURL(audioBlob);
        audioObjectUrlRef.current = audioUrl;
        const cleanup = () => {
          audioEl.onended = null;
          audioEl.onerror = null;
          signal.removeEventListener("abort", onAbort);
        };
        // Stopping pauses the element without firing "ended", so settle on abort too.
        const onAbort = () => {
          cleanup();
          reject(new DOMException("The operation was aborted.", "AbortError"));
        };
        signal.addEventListener("abort", onAbort, { once: true });
        audioEl.onended = () => {
          cleanup();
          releaseAudioUrl();
          resolve();
        };
        audioEl.onerror = () => {
          cleanup();
          releaseAudioUrl();
          const playbackError = new Error("The generated speech audio could not be played. I'll keep listening.");
          playbackError.playbackFailed = true;
          reject(playbackError);
        };
        audioEl.src = audioUrl;
        audioEl.load();
        audioEl
          .play()
          .then(() => startSpeechAnalyser(audioEl))
          .catch((err) => {
            cleanup();
            releaseAudioUrl();
            reject(err);
          });
      });

    // Streamed speech plays through Web Audio (and the avatar's analyser) as it arrives.
    const playStreamedChunk = async (audioEl, stream) => {
      const context = speechAudioContextRef.current;
      const destination = speechAnalyserRef.current || context?.destination;
      if (context?.state === "suspended") await context.resume().catch(() => {});
      if (!context || !destination || context.state !== "running") {
        // No usable Web Audio (missing, or held suspended by the browser's autoplay rules): wait for
        // the whole sentence and play it as a normal file, so the turn never hangs in silence.
        await stream.finished;
        if (stream.error && !stream.bytes) throw stream.error;
        return playChunk(audioEl, pcmStreamToWavBlob(stream));
      }
      pcmPlayingRef.current = true;
      startSpeechAnalyser(() => pcmPlayingRef.current);
      try {
        await playPcmStream({ stream, context, destination, signal });
      } finally {
        pcmPlayingRef.current = false;
      }
    };

    try {
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
      const currentAudio = audioPlayerRef.current;
      if (currentAudio) {
        currentAudio.onended = null;
        currentAudio.onerror = null;
        currentAudio.pause();
      }
      releaseAudioUrl();

      logVoiceDiagnostic("tts_stream_started");
      const push = (chunkText) => {
        const chunk = String(chunkText || "").trim();
        if (!chunk) return;
        chunks.push(chunk);
        // Start synthesizing at once for the chunk being played and the next one.
        if (chunks.length - 1 <= playIndex + 1) requestChunk(chunks.length - 1);
        notify?.();
      };
      signal.addEventListener("abort", () => notify?.(), { once: true });
      Promise.resolve()
        .then(() => feed(push, signal))
        .catch((err) => {
          feedError = err;
        })
        .finally(() => {
          feedDone = true;
          notify?.();
        });

      for (let index = 0; ; index += 1) {
        playIndex = index;
        while (index >= chunks.length && !feedDone && !signal.aborted) {
          await new Promise((resolve) => {
            notify = resolve;
          });
          notify = null;
        }
        if (signal.aborted) throw new DOMException("The operation was aborted.", "AbortError");
        if (index >= chunks.length) break;
        const audioBlob = await requestChunk(index);
        if (!sessionIsCurrent()) return;
        // Synthesize the following chunk while this one plays.
        requestChunk(index + 1);

        const audioEl = audioPlayerRef.current;
        if (!audioEl) throw new Error("Audio playback is unavailable.");
        if (index === 0) {
          await prepareSpeechAnalyser(audioEl);
          if (!sessionIsCurrent()) return;
          setAgentState("speaking");
        }
        logVoiceDiagnostic("playback_started", { chunk: index, bytes: audioBlob.size ?? "streamed" });
        if (audioBlob?.kind === "pcm") await playStreamedChunk(audioEl, audioBlob);
        else await playChunk(audioEl, audioBlob);
        if (!sessionIsCurrent()) return;
      }
      if (feedError) throw feedError;
      logVoiceDiagnostic("playback_completed", { chunks: chunks.length });
      finish();
    } catch (err) {
      if (err.name !== "AbortError" && sessionIsCurrent()) {
        console.error("Voice playback error:", err);
        if (err.quotaExceeded) {
          stopConversation();
          setError(err.message);
          setAgentState("stopped");
        } else {
          if (err.playbackFailed) logVoiceDiagnostic("playback_failed");
          stopSpeechAnalyser();
          setError(err.message || "Speech playback is unavailable. I'll keep listening.");
          finish();
        }
      }
    } finally {
      if (!signal.aborted && speechRequestControllerRef.current === requestController) {
        // Cancel any look-ahead request that is no longer needed after an error.
        requestController.abort();
      }
      if (speechRequestControllerRef.current === requestController) {
        speechRequestControllerRef.current = null;
      }
    }
  };
  const speak = (text, options) =>
    speakFeed(async (push) => {
      splitIntoSpeechChunks(text).forEach(push);
    }, options);

  const reportError = (message, { resumeListening = true } = {}) => {
    const text = message || "Something went wrong.";
    setError(text);
    if (resumeListening && continuousSessionRef.current) {
      resumeConversationListening();
    } else {
      setAgentState("error");
    }
  };

  // Streams the answer: each sentence is spoken as soon as the server has written it.
  // Returns false (nothing spoken) when this agent has to use the standard chat call instead.
  const streamVoiceAnswer = async ({ question, chatSessionId, history, requestController, sessionId }) => {
    const jwt = getToken();
    logVoiceDiagnostic("chat_stream_started");
    const response = await fetch(URL.VOICE_CHAT_STREAM, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(jwt ? { Authorization: `Bearer ${jwt}` } : {}),
      },
      body: JSON.stringify({
        agent_id: Number(agentId),
        chat_session_id: chatSessionId,
        question,
        history,
        language: replyLanguage(),
      }),
      signal: requestController.signal,
    });
    if (sessionId !== voiceSessionIdRef.current) return true;
    if (response.status === 409 || response.status === 405 || response.status === 404) {
      // Tool-using agents (or an older server) use the standard chat call.
      if (response.status !== 404) streamSupportedRef.current = false;
      return false;
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      if (response.status >= 500) setServiceDisconnected(true);
      if (response.status === 429) {
        const error = new Error(quotaErrorMessage(data, response.headers?.get?.("Retry-After")));
        error.status = response.status;
        error.quotaExceeded = true;
        throw error;
      }
      throw new Error(apiErrorMessage(data, response.status));
    }
    setServiceDisconnected(false);

    let assembled = "";
    let turnAdded = false;
    await speakFeed(
      async (push, speechSignal) => {
        const stop = () => requestController.abort();
        speechSignal.addEventListener("abort", stop, { once: true });
        try {
          for await (const event of readSseEvents(response)) {
            if (sessionId !== voiceSessionIdRef.current) return;
            if (event.event === "sentence" && event.text) {
              assembled = assembled ? `${assembled} ${event.text}` : event.text;
              const shown = assembled;
              if (!turnAdded) {
                turnAdded = true;
                setTurns((prev) => [...prev, { role: "assistant", text: shown }]);
              } else {
                setTurns((prev) =>
                  prev.length ? [...prev.slice(0, -1), { ...prev[prev.length - 1], text: shown }] : prev
                );
              }
              push(event.text);
            } else if (event.event === "error") {
              throw new Error(event.message || "I'm having a little trouble answering that. Please try again.");
            } else if (event.event === "done" && event.chat_session_id) {
              activeChatIdRef.current = event.chat_session_id;
            }
          }
          if (!assembled) {
            const fallback = replyLanguage() === "si" ? NO_ANSWER_SINHALA : NO_ANSWER_ENGLISH;
            setTurns((prev) => [...prev, { role: "assistant", text: fallback }]);
            push(fallback);
          }
        } finally {
          speechSignal.removeEventListener("abort", stop);
        }
      },
      { autoListen: true }
    );
    return true;
  };

  const sendVoiceMessage = async (text) => {
    if (isAgentExpired(agentRef.current)) return;
    const question = (text || "").trim();
    if (!question) return;

    const sessionId = voiceSessionIdRef.current;
    chatRequestControllerRef.current?.abort();
    const requestController = new AbortController();
    chatRequestControllerRef.current = requestController;
    setAgentState("processing");
    setError("");

    try {
      const chatSessionId = await ensureActiveChatSession(requestController.signal);
      if (sessionId !== voiceSessionIdRef.current || !continuousSessionRef.current) return;
      const jwt = getToken();
      const history = turnsRef.current.slice(-10).map((turn) => ({
        role: turn.role,
        content: turn.text,
      }));

      if (streamSupportedRef.current) {
        const streamed = await streamVoiceAnswer({ question, chatSessionId, history, requestController, sessionId });
        if (streamed) return;
      }

      logVoiceDiagnostic("chat_request_started");
      const response = await fetch(URL.CHAT, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(jwt ? { Authorization: `Bearer ${jwt}` } : {}),
        },
        body: JSON.stringify({
          agent_id: Number(agentId),
          chat_session_id: chatSessionId,
          question,
          suppress_user_message: false,
          database_profile_index: null,
          database_profile_name: null,
          history,
          response_mode: "voice",
          language: replyLanguage(),
          shown_form_ids: [],
          dismissed_form_ids: [],
        }),
        signal: requestController.signal,
      });

      const data = await response.json().catch(() => ({}));
      logVoiceDiagnostic("chat_response", {
        status: response.status,
        responseType: typeof data.type === "string" ? data.type : "answer",
      });
      if (sessionId !== voiceSessionIdRef.current) return;

      if (!response.ok) {
        if (response.status >= 500) setServiceDisconnected(true);
        if (response.status === 429) {
          const error = new Error(quotaErrorMessage(data, response.headers?.get?.("Retry-After")));
          error.status = response.status;
          error.quotaExceeded = true;
          throw error;
        }
        throw new Error(apiErrorMessage(data, response.status));
      }
      setServiceDisconnected(false);

      if (data.type === "render_form" && data.form) {
        beginFormSession(data.form, data.confirmationMessage || data.message || data.answer);
        return;
      }

      const answer = data.answer || data.confirmationMessage || data.message || "Sorry, I don't have an answer for that.";

      setTurns((prev) => [...prev, { role: "assistant", text: answer }]);
      speak(answer, { autoListen: true });
    } catch (err) {
      if (sessionId !== voiceSessionIdRef.current) return;

      console.error("Voice chat error:", err);
      if (err instanceof TypeError) setServiceDisconnected(true);
      reportError(err.message || "I'm having a little trouble answering that. Please try again.");
    } finally {
      if (chatRequestControllerRef.current === requestController) {
        chatRequestControllerRef.current = null;
      }
    }
  };

  // --- Voice-driven form fill -------------------------------------------------

  const beginFormSession = (form, introText) => {
    const fields = Array.isArray(form?.fields) ? form.fields : [];
    if (!fields.length) {
      const fallback = introText || "This form has no fields configured.";
      setTurns((prev) => [...prev, { role: "assistant", text: fallback }]);
      speak(fallback, { autoListen: true });
      return;
    }
    const session = { form, fieldIndex: 0, values: {}, phase: "asking", attempts: 0 };
    formSessionRef.current = session;
    setFormSession(session);
    const intro = introText || `Let's fill in ${form.title || "this form"} together.`;
    setTurns((prev) => [...prev, { role: "assistant", text: intro }]);
    speak(intro, { onEnd: () => askField(form, 0) });
  };

  const askField = (form, index) => {
    const field = form.fields[index];
    if (!field) return;
    const options = Array.isArray(field.options) ? field.options : [];
    const optionsHint = options.length ? ` You can say: ${options.join(", ")}.` : "";
    const prompt = `${field.label}${field.required ? "" : " — this one's optional"}.${optionsHint}`;
    setTurns((prev) => [...prev, { role: "assistant", text: prompt }]);
    speak(prompt, { autoListen: true });
  };

  const applyFieldValue = (session, field, value) => {
    const values = { ...session.values, [field.name]: value };
    const nextIndex = session.fieldIndex + 1;
    if (nextIndex < session.form.fields.length) {
      const updated = { ...session, values, fieldIndex: nextIndex, attempts: 0, phase: "asking" };
      formSessionRef.current = updated;
      setFormSession(updated);
      setManualFieldValue("");
      askField(session.form, nextIndex);
    } else {
      const updated = { ...session, values, phase: "confirming" };
      formSessionRef.current = updated;
      setFormSession(updated);
      setManualFieldValue("");
      speakConfirmationSummary(session.form, values);
    }
  };

  const handleFormFieldAnswer = (rawText) => {
    const session = formSessionRef.current;
    if (!session) return;
    const field = session.form.fields[session.fieldIndex];
    const result = validateFieldAnswer(field, rawText);

    if (!result.ok) {
      const attempts = session.attempts + 1;
      if (attempts >= 3) {
        const updated = { ...session, phase: "manual-entry", attempts };
        formSessionRef.current = updated;
        setFormSession(updated);
        const msg = `Let's type the answer for ${field.label} instead — use the box below.`;
        setTurns((prev) => [...prev, { role: "assistant", text: msg }]);
        speak(msg);
        return;
      }
      const updated = { ...session, attempts };
      formSessionRef.current = updated;
      setFormSession(updated);
      const options = Array.isArray(field.options) ? field.options : [];
      const hint = options.length ? ` You can say: ${options.join(", ")}.` : "";
      speak(`Sorry, I didn't get a valid answer for ${field.label}.${hint}`, { autoListen: true });
      return;
    }

    applyFieldValue(session, field, result.value);
  };

  const submitManualFieldValue = () => {
    const session = formSessionRef.current;
    if (!session) return;
    const field = session.form.fields[session.fieldIndex];
    const trimmed = manualFieldValue.trim();
    if (field.required && !trimmed) return;
    applyFieldValue(session, field, trimmed);
  };

  const speakConfirmationSummary = (form, values) => {
    const summary = form.fields
      .map((field) => {
        const value = values[field.name];
        const formatted = typeof value === "boolean" ? (value ? "yes" : "no") : value || "not provided";
        return `${field.label}: ${formatted}`;
      })
      .join(". ");
    const prompt = `Here's what I have — ${summary}. Should I submit this?`;
    setTurns((prev) => [...prev, { role: "assistant", text: prompt }]);
    speak(prompt, { autoListen: true });
  };

  const handleConfirmationAnswer = (rawText) => {
    const session = formSessionRef.current;
    if (!session) return;
    const yn = parseYesNo(rawText);
    if (yn === "yes") {
      submitFormSession(session);
      return;
    }
    if (yn === "no") {
      const updated = { ...session, phase: "redo-select" };
      formSessionRef.current = updated;
      setFormSession(updated);
      speak("Which field would you like to change?", { autoListen: true });
      return;
    }
    speak("Sorry, was that a yes or a no?", { autoListen: true });
  };

  const handleRedoSelection = (rawText) => {
    const session = formSessionRef.current;
    if (!session) return;
    const matchIndex = session.form.fields.findIndex((field) => matchesFieldLabel(rawText, field.label));
    if (matchIndex === -1) {
      speak("I didn't catch which field — could you say its name again?", { autoListen: true });
      return;
    }
    const updated = { ...session, fieldIndex: matchIndex, phase: "asking", attempts: 0 };
    formSessionRef.current = updated;
    setFormSession(updated);
    askField(session.form, matchIndex);
  };

  const submitFormSession = async (session) => {
    setAgentState("processing");
    try {
      const jwt = getToken();
      const response = await fetch(URL.FORM_SUBMISSIONS(agentId), {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(jwt ? { Authorization: `Bearer ${jwt}` } : {}),
        },
        body: JSON.stringify({ form_id: session.form.id, values: session.values }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(apiErrorMessage(data, response.status));

      const confirmation = session.form.confirmationMessage || "Thanks — your form has been submitted.";
      formSessionRef.current = null;
      setFormSession(null);
      setTurns((prev) => [...prev, { role: "assistant", text: confirmation }]);
      speak(confirmation, { autoListen: true });
    } catch (err) {
      console.error("Voice form submit error:", err);
      reportError(err.message || "Could not submit the form. Please try again.");
    }
  };

  // --- Recording / transcription ----------------------------------------------

  const routeTranscript = (text) => {
    setTurns((prev) => [...prev, { role: "user", text }]);
    const session = formSessionRef.current;
    if (session) {
      if (session.phase === "asking") {
        handleFormFieldAnswer(text);
      } else if (session.phase === "confirming") {
        handleConfirmationAnswer(text);
      } else if (session.phase === "redo-select") {
        handleRedoSelection(text);
      }
      return Promise.resolve();
    }
    return sendVoiceMessage(text);
  };

  const transcribeRecording = async (sessionId, wavBlob) => {
    if (sessionId !== voiceSessionIdRef.current || !continuousSessionRef.current) return;
    if (!wavBlob?.size) {
      logVoiceDiagnostic("recording_empty");
      resumeConversationListening();
      return;
    }

    const wavMetadata = await getWavMetadata(wavBlob).catch(() => null);
    logVoiceDiagnostic("recording_completed", {
      bytes: wavBlob.size,
      durationSeconds: wavMetadata?.durationSeconds ?? null,
      sampleRate: wavMetadata?.sampleRate ?? null,
      channels: wavMetadata?.channels ?? null,
      validWavHeader: Boolean(wavMetadata),
    });
    setAgentState("processing");
    transcriptionRequestControllerRef.current?.abort();
    const requestController = new AbortController();
    transcriptionRequestControllerRef.current = requestController;
    try {
      const formData = new FormData();
      formData.append("audio", wavBlob, "voice-input.wav");
      formData.append("language", language);
      // On Auto, a clip too short to judge ("ok") keeps the previous turn's language.
      if (turnLanguageRef.current) formData.append("previous_language", turnLanguageRef.current);

      const jwt = getToken();
      logVoiceDiagnostic("stt_request_started");
      const response = await fetch(URL.VOICE_STT, {
        method: "POST",
        headers: {
          ...(jwt ? { Authorization: `Bearer ${jwt}` } : {}),
        },
        body: formData,
        signal: requestController.signal,
      });
      if (sessionId !== voiceSessionIdRef.current || !continuousSessionRef.current) return;
      const data = await response.json().catch(() => ({}));
      logVoiceDiagnostic("stt_response", {
        status: response.status,
        errorCode: response.ok ? null : data.error || "unknown",
      });
      if (sessionId !== voiceSessionIdRef.current || !continuousSessionRef.current) return;
      if (!response.ok) {
        if (response.status >= 500) setServiceDisconnected(true);
        if (response.status === 429) {
          const error = new Error(
            data.message || "Gemini transcription quota is temporarily unavailable."
          );
          error.status = response.status;
          error.quotaExceeded = true;
          throw error;
        }
        throw new Error(apiErrorMessage(data, response.status));
      }

      setServiceDisconnected(false);
      // Answer in the language the person spoke (Auto), or the language chosen on the screen.
      const turnLanguage = language === "auto" ? data.reply_language || turnLanguageRef.current : language;
      if (turnLanguage === "en" || turnLanguage === "si") turnLanguageRef.current = turnLanguage;
      logVoiceDiagnostic("language_selected", {
        mode: language,
        replyLanguage: turnLanguageRef.current,
        source: data.language_source || null,
      });
      const heard = (data.text || "").trim();
      logVoiceDiagnostic("stt_succeeded", { transcriptPresent: Boolean(heard) });
      if (!heard) {
        // Say so once instead of staying silent (which looked like "no response"); repeated
        // empty results, e.g. from background noise, stay quiet so the agent does not nag.
        emptyTranscriptStreakRef.current += 1;
        if (emptyTranscriptStreakRef.current === 1) {
          speak(replyLanguage() === "si" ? NOT_HEARD_SINHALA : NOT_HEARD_ENGLISH, { autoListen: true });
        } else {
          resumeConversationListening();
        }
        return;
      }
      emptyTranscriptStreakRef.current = 0;
      void routeTranscript(heard);
    } catch (err) {
      if (sessionId !== voiceSessionIdRef.current || !continuousSessionRef.current) return;
      console.error("Voice transcription error:", err);
      logVoiceDiagnostic("stt_failed", {
        status: err.status || null,
        errorType: err.name || "Error",
        quotaExceeded: Boolean(err.quotaExceeded),
      });
      if (err.quotaExceeded) {
        stopConversation();
        setError(err.message);
        setAgentState("stopped");
        return;
      }
      if (err instanceof TypeError) setServiceDisconnected(true);
      reportError(err.message || "I had trouble hearing that. I'll listen again in a moment.");
    } finally {
      if (transcriptionRequestControllerRef.current === requestController) {
        transcriptionRequestControllerRef.current = null;
      }
    }
  };

  const stopSilenceWatcher = () => {
    if (silenceRafRef.current !== null) {
      cancelAnimationFrame(silenceRafRef.current);
      silenceRafRef.current = null;
    }
    if (audioContextRef.current) {
      audioContextRef.current.close().catch(() => {});
      audioContextRef.current = null;
    }
    if (recordingTimeoutRef.current !== null) {
      window.clearTimeout(recordingTimeoutRef.current);
      recordingTimeoutRef.current = null;
    }
    hasSpokenRef.current = false;
    voiceActivityDetectorRef.current = null;
    recordingStartedAtRef.current = null;
  };

  const startSilenceWatcher = (stream) => {
    const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextCtor) return false;

    try {
      const audioContext = new AudioContextCtor();
      const source = audioContext.createMediaStreamSource(stream);
      const analyser = audioContext.createAnalyser();
      analyser.fftSize = 512;
      source.connect(analyser);

      audioContextRef.current = audioContext;
      if (audioContext.state === "suspended") {
        audioContext.resume().catch((err) => console.warn("Audio level monitoring could not start:", err));
      }
      hasSpokenRef.current = false;
      voiceActivityDetectorRef.current = createVoiceActivityDetector({
        threshold: SPEECH_RMS_THRESHOLD,
        speechStartMs: SPEECH_START_MS,
        silenceEndMs: SILENCE_STOP_MS,
      });

      const dataArray = new Uint8Array(analyser.frequencyBinCount);
      const tick = () => {
        analyser.getByteTimeDomainData(dataArray);
        const volume = computeRms(dataArray);
        const now = Date.now();
        const activity = voiceActivityDetectorRef.current?.update(volume, now);

        if (activity === "speech-start") {
          logVoiceDiagnostic("speech_detected");
          hasSpokenRef.current = true;
          setAgentState("recording");
          if (recordingTimeoutRef.current !== null) {
            window.clearTimeout(recordingTimeoutRef.current);
          }
          const elapsed = now - recordingStartedAtRef.current;
          recordingTimeoutRef.current = window.setTimeout(
            stopRecording,
            Math.max(0, MAX_RECORDING_MS - elapsed)
          );
        } else if (activity === "speech-end") {
          logVoiceDiagnostic("speech_ended");
          stopRecording();
          return;
        }

        silenceRafRef.current = requestAnimationFrame(tick);
      };

      silenceRafRef.current = requestAnimationFrame(tick);
      return true;
    } catch (err) {
      console.warn("Automatic silence detection is unavailable:", err);
      return false;
    }
  };

  const startRecording = async () => {
    const sessionId = voiceSessionIdRef.current;
    if (recordingSetupRef.current || pcmRecorderRef.current) return;
    if (isAgentExpired(agentRef.current)) return;
    if (!micSupported) {
      setConversationMode(false);
      reportError("Voice input isn't supported in this browser.", { resumeListening: false });
      return;
    }

    recordingSetupRef.current = true;
    const existingStream = streamRef.current;
    const hasLiveAudioTrack = existingStream?.getAudioTracks().some((track) => track.readyState === "live");
    setAgentState(hasLiveAudioTrack ? "listening" : "requesting_permission");
    audioPlayerRef.current?.pause?.();
    setError("");

    let acquiredStream = null;
    try {
      const stream = hasLiveAudioTrack
        ? existingStream
        : await navigator.mediaDevices.getUserMedia({ audio: true });
      acquiredStream = stream;
      if (!continuousSessionRef.current || sessionId !== voiceSessionIdRef.current) {
        if (!hasLiveAudioTrack) stream.getTracks().forEach((track) => track.stop());
        return;
      }
      streamRef.current = stream;
      logVoiceDiagnostic("microphone_stream_ready", {
        audioTrackLive: stream.getAudioTracks().some((track) => track.readyState === "live"),
      });
      const pcmRecorder = await createPcmWavRecorder(stream);
      if (!continuousSessionRef.current || sessionId !== voiceSessionIdRef.current) {
        await pcmRecorder.stop();
        return;
      }
      pcmRecorderRef.current = pcmRecorder;
      pcmRecorderSessionRef.current = sessionId;
      if (!startSilenceWatcher(stream)) {
        throw new Error("Automatic speech detection is unavailable in this browser.");
      }
      logVoiceDiagnostic("recording_started");
      recordingSetupRef.current = false;
      setAgentState("listening");
      recordingStartedAtRef.current = Date.now();
      recordingTimeoutRef.current = window.setTimeout(stopRecording, NO_SPEECH_STOP_MS);
    } catch (err) {
      if (sessionId === voiceSessionIdRef.current) recordingSetupRef.current = false;
      stopSilenceWatcher();
      if (pcmRecorderRef.current && pcmRecorderSessionRef.current === sessionId) {
        const recorder = pcmRecorderRef.current;
        pcmRecorderRef.current = null;
        pcmRecorderSessionRef.current = null;
        try {
          await recorder.stop();
        } catch (cleanupError) {
          console.warn("Microphone recorder cleanup failed:", cleanupError);
        }
      }
      acquiredStream?.getTracks().forEach((track) => track.stop());
      if (streamRef.current === acquiredStream) streamRef.current = null;
      if (sessionId !== voiceSessionIdRef.current || !continuousSessionRef.current) return;
      console.error("Microphone access failed:", err);
      logVoiceDiagnostic("recording_failed", { errorType: err.name || "Error" });
      setConversationMode(false);
      voiceSessionIdRef.current += 1;
      reportError(err.message || "Microphone access is unavailable. Check your browser permissions and try again.", {
        resumeListening: false,
      });
    }
  };

  // Stops the recording - called either automatically once the user falls
  // silent after speaking, or manually via the mic button if someone wants to
  // cut a recording short.
  const stopRecording = () => {
    const speechDetected = hasSpokenRef.current;
    const recorder = pcmRecorderRef.current;
    const sessionId = pcmRecorderSessionRef.current;
    pcmRecorderRef.current = null;
    pcmRecorderSessionRef.current = null;
    recordingSetupRef.current = false;
    stopSilenceWatcher();
    if (!recorder) return;
    if (!speechDetected) {
      void recorder.stop().catch((err) => console.warn("Silent microphone capture cleanup failed:", err));
      if (continuousSessionRef.current) resumeConversationListening();
      return;
    }
    setAgentState("processing");
    void recorder
      .stop()
      .then((wavBlob) => transcribeRecording(sessionId, wavBlob))
      .catch((err) => {
        if (!continuousSessionRef.current) return;
        console.error("Microphone audio capture failed:", err);
        logVoiceDiagnostic("recording_failed", { errorType: err.name || "Error" });
        reportError("I couldn't prepare that recording. I'll listen again in a moment.");
      });
  };

  // --- Live mode (Gemini Live) ---------------------------------------------------------
  // The browser talks to Gemini directly with a single-use token; the backend starts the session,
  // searches the agent's documents when the model asks, and saves each finished exchange.

  const jsonHeaders = () => {
    const jwt = getToken();
    return { "Content-Type": "application/json", ...(jwt ? { Authorization: `Bearer ${jwt}` } : {}) };
  };

  const requestLiveSession = async () => {
    const response = await fetch(URL.VOICE_LIVE_SESSION, {
      method: "POST",
      headers: jsonHeaders(),
      body: JSON.stringify({
        agent_id: Number(agentId),
        language,
        // Earlier turns of this chat, so a new live call remembers what was already said.
        history: turnsRef.current
          .filter((turn) => (turn.role === "user" || turn.role === "assistant") && turn.text)
          .slice(-12)
          .map((turn) => ({ role: turn.role, content: turn.text })),
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(
        response.status === 429
          ? quotaErrorMessage(data, response.headers?.get?.("Retry-After"))
          : apiErrorMessage(data, response.status)
      );
      error.status = response.status;
      throw error;
    }
    logVoiceDiagnostic("live_session_token", { model: data.model, voice: data.voice });
    return data;
  };

  // Shows what is being said as it is transcribed: one user line and one agent line per exchange.
  const showLiveText = (role, text) => {
    const id = `live-${voiceSessionIdRef.current}-${liveTurnRef.current.index}-${role}`;
    setTurns((prev) => {
      const at = prev.findIndex((turn) => turn.id === id);
      if (at < 0) return [...prev, { id, role, text }];
      const next = [...prev];
      next[at] = { ...next[at], text };
      return next;
    });
  };

  const saveLiveTurn = () => {
    const turn = liveTurnRef.current;
    liveTurnRef.current = { index: turn.index + 1, user: "", assistant: "", usage: null };
    const userText = turn.user.trim();
    const assistantText = turn.assistant.trim();
    if (!userText && !assistantText) return;
    void fetch(URL.VOICE_LIVE_TURN, {
      method: "POST",
      headers: jsonHeaders(),
      body: JSON.stringify({
        agent_id: Number(agentId),
        chat_session_id: activeChatIdRef.current,
        user_text: userText,
        assistant_text: assistantText,
        usage: turn.usage,
        turn_id: `${voiceSessionIdRef.current}-${turn.index}-${Date.now()}`,
      }),
    })
      .then((response) => response.json().catch(() => ({})))
      .then((data) => {
        if (data.chat_session_id) activeChatIdRef.current = data.chat_session_id;
      })
      .catch((err) => console.warn("Live turn was not saved:", err));
  };

  const runLiveTool = async (call) => {
    if (call?.name !== "search_documents") return { error: `Unknown tool: ${call?.name}` };
    const started = performance.now();
    const response = await fetch(URL.VOICE_LIVE_SEARCH, {
      method: "POST",
      headers: jsonHeaders(),
      body: JSON.stringify({ agent_id: Number(agentId), query: call.args?.query || "" }),
    });
    const data = await response.json().catch(() => ({}));
    logVoiceDiagnostic("live_search", {
      status: response.status,
      results: data.results?.length ?? 0,
      ms: Math.round(performance.now() - started),
    });
    return response.ok ? data : { results: [], error: "documents_unavailable" };
  };

  const stopLive = () => {
    liveMicRef.current?.stop();
    liveMicRef.current = null;
    liveSessionRef.current?.close();
    liveSessionRef.current = null;
    livePlayerRef.current?.clear();
    livePlayerRef.current = null;
    liveSearchingRef.current = false;
    if (liveTurnRef.current.user || liveTurnRef.current.assistant) saveLiveTurn();
  };

  const startLiveConversation = async () => {
    setConversationMode(true);
    voiceSessionIdRef.current += 1;
    const sessionId = voiceSessionIdRef.current;
    const isCurrent = () => sessionId === voiceSessionIdRef.current && continuousSessionRef.current;
    setError("");
    setAgentState("requesting_permission");
    liveTurnRef.current = { index: 0, user: "", assistant: "", usage: null };
    try {
      // Created during the click, so the browser allows the agent's audio to play.
      if (audioPlayerRef.current) await prepareSpeechAnalyser(audioPlayerRef.current);
      const context = speechAudioContextRef.current;
      if (!context) throw new Error("Live voice needs Web Audio, which this browser doesn't support.");
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      if (!isCurrent()) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      streamRef.current = stream;
      setAgentState("processing");
      await ensureActiveChatSession().catch(() => null);

      const player = createPcmPlayer({
        context,
        destination: speechAnalyserRef.current || context.destination,
        onIdle: () => {
          if (isCurrent() && !liveSearchingRef.current) setAgentState("listening");
        },
      });
      livePlayerRef.current = player;
      const session = createLiveSession({
        startSession: () => requestLiveSession(),
        onAudio: (bytes) => {
          if (!isCurrent()) return;
          const wasPlaying = player.isPlaying();
          player.push(bytes);
          if (!wasPlaying) {
            setAgentState("speaking");
            startSpeechAnalyser(() => player.isPlaying());
          }
        },
        onInterrupted: () => {
          // The person started talking: stop the agent at once and listen.
          player.clear();
          stopSpeechAnalyser();
          if (isCurrent()) setAgentState("listening");
        },
        onInputText: (text) => {
          liveTurnRef.current.user += text;
          showLiveText("user", liveTurnRef.current.user.trim());
        },
        onOutputText: (text) => {
          liveTurnRef.current.assistant += text;
          showLiveText("assistant", liveTurnRef.current.assistant.trim());
        },
        onTurnComplete: saveLiveTurn,
        onUsage: (usage) => {
          liveTurnRef.current.usage = usage;
        },
        onToolCall: runLiveTool,
        onToolActivity: (active) => {
          liveSearchingRef.current = active;
          if (active && isCurrent() && !player.isPlaying()) setAgentState("processing");
        },
        onClose: (event) => {
          if (!isCurrent()) return;
          stopConversation();
          setError(event?.reason ? `The live call ended: ${event.reason}` : "The live call ended. Press Start to talk again.");
        },
        onError: (err) => {
          if (!isCurrent()) return;
          stopConversation();
          setError(err?.message || "The live call was interrupted. Press Start to talk again.");
        },
      });
      liveSessionRef.current = session;
      await session.connect();
      if (!isCurrent()) {
        session.close();
        return;
      }
      liveMicRef.current = await createMicStreamer(stream, (samples) => session.sendAudio(samples));
      setAgentState("listening");
      logVoiceDiagnostic("live_connected");
    } catch (err) {
      if (sessionId !== voiceSessionIdRef.current) return;
      console.error("Live voice error:", err);
      stopLive();
      if (err.status === 409) {
        // Agents with forms, APIs, databases or MCP tools keep the standard voice mode.
        chooseLiveMode(false);
        setError("Live mode isn't available for this agent, so the standard voice mode is used.");
        void startRecording();
        return;
      }
      stopConversation();
      setError(err?.message || "Could not start the live call.");
    }
  };

  const interruptSpeaking = ({ updateUi = true } = {}) => {
    speechActiveRef.current = false;
    pcmPlayingRef.current = false;
    livePlayerRef.current?.clear();
    const audioEl = audioPlayerRef.current;
    if (audioEl) {
      audioEl.onended = null;
      audioEl.onerror = null;
    }
    stopAudioPlayback(audioEl, audioObjectUrlRef.current);
    audioObjectUrlRef.current = null;
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    stopSpeechAnalyser();
    if (updateUi) setAgentState("idle");
  };

  const stopConversation = ({ updateUi = true } = {}) => {
    setConversationMode(false, updateUi);
    voiceSessionIdRef.current += 1;
    recordingSetupRef.current = false;
    chatRequestControllerRef.current?.abort();
    chatRequestControllerRef.current = null;
    transcriptionRequestControllerRef.current?.abort();
    transcriptionRequestControllerRef.current = null;
    speechRequestControllerRef.current?.abort();
    speechRequestControllerRef.current = null;
    stopLive();

    const pcmRecorder = pcmRecorderRef.current;
    pcmRecorderRef.current = null;
    pcmRecorderSessionRef.current = null;
    if (pcmRecorder) {
      void pcmRecorder.stop().catch((err) => console.warn("Microphone recorder cleanup failed:", err));
    }

    stopSilenceWatcher();
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    interruptSpeaking({ updateUi });
    if (updateUi) setAgentState("stopped");
  };

  stopConversationRef.current = stopConversation;

  const handlePrimaryButton = () => {
    if (continuousSessionRef.current) {
      stopConversation();
      return;
    }

    if (liveMode) {
      void startLiveConversation();
      return;
    }
    setConversationMode(true);
    voiceSessionIdRef.current += 1;
    setError("");
    if (audioPlayerRef.current) void prepareSpeechAnalyser(audioPlayerRef.current);
    void startRecording();
  };

  const expired = isAgentExpired(agent);
  const lastAssistantTurn = [...turns].reverse().find((t) => t.role === "assistant");
  const isGreeting = /^(hello|hi|hey|good morning|good afternoon|good evening)\b/i.test(lastAssistantTurn?.text || "");
  const isManualEntry = formSession?.phase === "manual-entry";
  const avatarState = serviceDisconnected
    ? "disconnected"
    : error
    ? "error"
    : !micSupported
    ? "disconnected"
    : agentState === "listening" || agentState === "recording"
    ? "recording"
    : agentState === "requesting_permission" || agentState === "processing" || agentState === "recovering"
    ? "thinking"
    : agentState === "stopped" || agentState === "error"
    ? "idle"
    : agentState;

  const statusMsg = expired
    ? "This agent's subscription has expired"
    : !micSupported
    ? "Voice input isn't supported in this browser"
    : serviceDisconnected
    ? "Voice service is disconnected"
    : error
    ? "Something went wrong — please try again"
    : isManualEntry
    ? "Type your answer below"
    : {
        idle: "Start a voice conversation",
        requesting_permission: "Requesting microphone access...",
        listening: liveMode && conversationActive ? "Live: just talk, you can interrupt anytime" : "Listening...",
        recording: "Listening...",
        processing: "Thinking...",
        speaking: "Speaking — tap Stop to end the conversation",
        recovering: "Reconnecting...",
        stopped: "Conversation stopped",
        error: "Voice conversation needs attention",
      }[agentState];

  return (
    <AgentChatShell>
      <div className="voice-agent-chat">
        <audio ref={audioPlayerRef} style={{ display: "none" }} />

        {expired && (
          <div className="voice-agent-expired-banner">
            ⚠️ Expired Subscription.{" "}
            {userRole === "admin"
              ? "Please return to the dashboard to reactivate this agent."
              : "Please contact your administrator to reactivate it."}
          </div>
        )}

        <div className="voice-agent-stage-wrap">
          <AvatarStage state={avatarState} statusMsg={statusMsg} audioLevelRef={speechAudioLevelRef} greeting={isGreeting} />

          <div className="voice-agent-language-picker">
            {Object.values(VOICE_LANGUAGES).map((lang) => (
              <button
                key={lang.code}
                type="button"
                className={`voice-agent-language-btn${language === lang.code ? " active" : ""}`}
                onClick={() => chooseLanguage(lang.code)}
                disabled={agentState === "recording" || agentState === "processing"}
                title={lang.nativeLabel}
                aria-label={`Speech language: ${lang.nativeLabel}`}
              >
                {lang.badge}
              </button>
            ))}
            <button
              type="button"
              className={`voice-agent-language-btn voice-agent-live-btn${liveMode ? " active" : ""}`}
              onClick={() => chooseLiveMode(!liveMode)}
              disabled={conversationActive}
              aria-pressed={liveMode}
              aria-label="Live mode"
              title={
                liveMode
                  ? "Live mode is on: talk naturally and interrupt anytime (Gemini Live)"
                  : "Turn on Live mode (Gemini Live)"
              }
            >
              LIVE
            </button>
          </div>

          <button
            type="button"
            className="voice-agent-playback-toggle"
            onClick={() => {
              if (liveMode && continuousSessionRef.current) {
                // Live mode: just stop the agent's current answer; the call keeps listening.
                livePlayerRef.current?.clear();
                return;
              }
              if (speechActiveRef.current) {
                speechRequestControllerRef.current?.abort();
                interruptSpeaking();
                if (continuousSessionRef.current) resumeConversationListening();
              } else if (lastAssistantTurn?.text) {
                setError("");
                void speak(lastAssistantTurn.text);
              }
            }}
            title={speechActiveRef.current ? "Stop speech playback" : "Play the latest response"}
            aria-label={speechActiveRef.current ? "Stop speech playback" : "Play the latest response"}
            disabled={!lastAssistantTurn?.text || (agentState === "processing" && !speechActiveRef.current)}
          >
            {speechActiveRef.current ? <FiVolumeX /> : <FiVolume2 />}
          </button>

        </div>

        <div className="voice-agent-controls">
          {error && <div className="voice-agent-error">⚠️ {error}</div>}
          {!isManualEntry && micSupported && !expired && (
            <div className="voice-agent-help" role="status" aria-live="polite">
              {statusMsg}
            </div>
          )}

          {isManualEntry && (
            <div className="voice-agent-manual-entry">
              <input
                type="text"
                value={manualFieldValue}
                onChange={(event) => setManualFieldValue(event.target.value)}
                placeholder="Type your answer..."
                autoFocus
                onKeyDown={(event) => {
                  if (event.key === "Enter") submitManualFieldValue();
                }}
              />
              <button type="button" onClick={submitManualFieldValue}>
                Continue
              </button>
            </div>
          )}

          <button
            type="button"
            className={`voice-agent-mic-btn voice-agent-mic-btn--${agentState}`}
            onClick={handlePrimaryButton}
            aria-label={
              conversationActive
                ? "Stop the voice conversation"
                : "Start the voice conversation"
            }
            aria-pressed={conversationActive}
            disabled={expired || !micSupported || (isManualEntry && !continuousSessionRef.current)}
          >
            {conversationActive ? <FiSquare /> : <FiMic />}
            <span>
              {conversationActive ? "Stop Conversation" : "Start Conversation"}
            </span>
          </button>
        </div>
      </div>
    </AgentChatShell>
  );
};

export default VoiceAgentChat;
