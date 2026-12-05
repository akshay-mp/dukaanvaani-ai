import { useCallback, useEffect, useRef, useState } from "react";
import type {
  CartState,
  CopilotMessage,
  PriceLookupItem,
  PriceLookupState,
  StockAlert,
  TranscriptLine,
} from "../types";

interface UseLiveAudioOptions {
  sessionId?: string;
  onCartUpdated?: (cart: CartState) => void;
  onEvent?: (event: Record<string, unknown>) => void;
}

function downsampleTo16k(input: Float32Array, inputRate: number): Float32Array {
  if (inputRate === 16000) return input;
  const ratio = inputRate / 16000;
  const outLength = Math.max(1, Math.floor(input.length / ratio));
  const out = new Float32Array(outLength);
  for (let i = 0; i < outLength; i += 1) {
    const pos = i * ratio;
    const idx = Math.floor(pos);
    const frac = pos - idx;
    const s0 = input[idx] ?? 0;
    const s1 = input[Math.min(idx + 1, input.length - 1)] ?? s0;
    out[i] = s0 + (s1 - s0) * frac;
  }
  return out;
}

function float32ToPcm16Base64(float32: Float32Array): string {
  const buf = new ArrayBuffer(float32.length * 2);
  const view = new DataView(buf);
  for (let i = 0; i < float32.length; i += 1) {
    const s = Math.max(-1, Math.min(1, float32[i]));
    view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  const bytes = new Uint8Array(buf);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

export function useLiveAudio({
  sessionId = "default",
  onCartUpdated,
  onEvent,
}: UseLiveAudioOptions) {
  const [micActive, setMicActive] = useState(false);
  const [micLevel, setMicLevel] = useState(0);
  const [wsStatus, setWsStatus] = useState<string>("disconnected");
  const [activeModel, setActiveModel] = useState<string>("gemini-3.8-live");
  const [remainingSeconds, setRemainingSeconds] = useState<number>(300);
  const [transcripts, setTranscripts] = useState<TranscriptLine[]>([]);
  const [policyAlert, setPolicyAlert] = useState<string | null>(null);
  const [stockAlert, setStockAlert] = useState<StockAlert | null>(null);
  const [copilotMessages, setCopilotMessages] = useState<CopilotMessage[]>([]);
  const [priceLookup, setPriceLookup] = useState<PriceLookupState | null>(null);

  const liveWsRef = useRef<WebSocket | null>(null);
  const eventsWsRef = useRef<WebSocket | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const processorRef = useRef<ScriptProcessorNode | null>(null);
  const onCartUpdatedRef = useRef(onCartUpdated);
  const onEventRef = useRef(onEvent);
  const streamingIdsRef = useRef<Record<string, string>>({});
  const lastMicUpdateRef = useRef<number>(0);
  const lastMicLevelRef = useRef<number>(0);

  useEffect(() => {
    onCartUpdatedRef.current = onCartUpdated;
  }, [onCartUpdated]);

  useEffect(() => {
    onEventRef.current = onEvent;
  }, [onEvent]);

  const appendTranscript = useCallback(
    (speaker: TranscriptLine["speaker"], text: string, isPartial = false) => {
      if (!text.trim()) return;
      // Passive Counter <-> Customer listener: never display assistant speaker replies
      if (speaker === "assistant") return;

      const existingId = streamingIdsRef.current[speaker];
      if (isPartial) {
        const targetId =
          existingId ||
          `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
        streamingIdsRef.current[speaker] = targetId;

        setTranscripts((prev) => {
          const idx = prev.findIndex((l) => l.id === targetId);
          if (idx !== -1) {
            const updated = [...prev];
            updated[idx] = { ...updated[idx], text: updated[idx].text + text };
            return updated;
          }
          return [
            ...prev.slice(-29),
            {
              id: targetId,
              speaker,
              text,
              timestamp: new Date().toLocaleTimeString(),
            },
          ];
        });
        return;
      }

      // Finalized utterance: clear streaming ID before updating state
      delete streamingIdsRef.current[speaker];
      const cleanText = text.trim();
      setTranscripts((prev) => {
        if (existingId) {
          const idx = prev.findIndex((l) => l.id === existingId);
          if (idx !== -1) {
            const updated = [...prev];
            updated[idx] = {
              ...updated[idx],
              text: cleanText,
              timestamp: new Date().toLocaleTimeString(),
            };
            return updated;
          }
        }
        const last = prev[prev.length - 1];
        if (last && last.speaker === speaker && last.text === cleanText) {
          return prev;
        }
        return [
          ...prev.slice(-29),
          {
            id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
            speaker,
            text: cleanText,
            timestamp: new Date().toLocaleTimeString(),
          },
        ];
      });
    },
    []
  );

  const pushCopilotMessage = useCallback(
    (kind: CopilotMessage["kind"], text: string) => {
      const clean = text.trim();
      if (!clean) return;
      setCopilotMessages((prev) => {
        const last = prev[0];
        if (last && last.kind === kind && last.text === clean) return prev;
        return [
          {
            id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
            kind,
            text: clean,
            timestamp: new Date().toLocaleTimeString(),
          },
          ...prev.slice(0, 7),
        ];
      });
    },
    []
  );

  // Passive background event bus (/ws/events) with auto-reconnect for REST + webhook updates
  useEffect(() => {
    let closedByCleanup = false;
    let reconnectTimer: number | null = null;

    const connect = () => {
      if (closedByCleanup) return;
      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${proto}://${window.location.host}/ws/events`);
      eventsWsRef.current = ws;

      ws.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data) as Record<string, unknown>;
          if (data.type === "cart_updated" && data.cart && onCartUpdatedRef.current) {
            onCartUpdatedRef.current(data.cart as CartState);
          } else if (data.type === "transcript_delta" && typeof data.text === "string") {
            appendTranscript(
              (data.speaker as TranscriptLine["speaker"]) || "system",
              data.text,
              Boolean(data.is_partial)
            );
          } else if (data.type === "stock_alert" && typeof data.message === "string") {
            setStockAlert({
              severity: data.severity === "out_of_stock" ? "out_of_stock" : "low_stock",
              sku_id: String(data.sku_id || ""),
              name: String(data.name || ""),
              requested_qty: Number(data.requested_qty ?? 0),
              available_stock: Number(data.available_stock ?? 0),
              message: data.message,
              timestamp: new Date().toLocaleTimeString(),
            });
          } else if (data.type === "price_lookup" && Array.isArray(data.items)) {
            setPriceLookup({
              query: String(data.query || ""),
              items: data.items as PriceLookupItem[],
              timestamp: new Date().toLocaleTimeString(),
            });
          } else if (data.type === "copilot_hint" && typeof data.text === "string") {
            const kind = (data.kind as CopilotMessage["kind"]) || "bill";
            pushCopilotMessage(kind, data.text);
          } else if (data.type === "policy_blocked" && data.reason) {
            setPolicyAlert(String(data.reason));
          }
          onEventRef.current?.(data);
        } catch {
          // Ignore malformed events
        }
      };

      ws.onclose = () => {
        if (!closedByCleanup) {
          reconnectTimer = window.setTimeout(connect, 2000);
        }
      };
    };

    connect();
    return () => {
      closedByCleanup = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      eventsWsRef.current?.close();
    };
  }, [appendTranscript, pushCopilotMessage]);

  // Countdown timer when mic is live (5-min credit-saver circuit breaker)
  useEffect(() => {
    if (!micActive) return;
    const timer = window.setInterval(() => {
      setRemainingSeconds((prev) => (prev <= 1 ? 0 : prev - 1));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [micActive]);

  const stopMic = useCallback(() => {
    if (processorRef.current) {
      processorRef.current.disconnect();
      processorRef.current = null;
    }
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((t) => t.stop());
      mediaStreamRef.current = null;
    }
    if (liveWsRef.current && liveWsRef.current.readyState === WebSocket.OPEN) {
      liveWsRef.current.send(JSON.stringify({ type: "audio_end" }));
      liveWsRef.current.send(JSON.stringify({ type: "close" }));
      liveWsRef.current.close();
    }
    liveWsRef.current = null;
    setMicActive(false);
    setMicLevel(0);
    setWsStatus("disconnected");
  }, []);

  useEffect(() => {
    if (micActive && remainingSeconds === 0) {
      appendTranscript(
        "system",
        "5-min credit-saver pause reached. Click Start Ambient Mic to resume."
      );
      stopMic();
    }
  }, [micActive, remainingSeconds, appendTranscript, stopMic]);

  const startMic = useCallback(async (lang: "kn" | "hi" | "en" = "kn") => {
    if (micActive) return;
    setPolicyAlert(null);
    setRemainingSeconds(300);

    try {
      // Request local mic with browser echo cancellation, noise suppression, and AGC for voice isolation
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      mediaStreamRef.current = stream;

      const ctx = new AudioContext();
      if (ctx.state === "suspended") {
        await ctx.resume();
      }
      audioCtxRef.current = ctx;

      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(
        `${proto}://${window.location.host}/ws/live?session_id=${encodeURIComponent(sessionId)}&lang=${encodeURIComponent(lang)}`
      );
      liveWsRef.current = ws;
      setWsStatus("connecting");

      ws.onopen = () => {
        const source = ctx.createMediaStreamSource(stream);
        const processor = ctx.createScriptProcessor(4096, 1, 1);
        processorRef.current = processor;

        processor.onaudioprocess = (e) => {
          const raw = e.inputBuffer.getChannelData(0);
          let sumSq = 0;
          for (let i = 0; i < raw.length; i += 1) {
            sumSq += raw[i] * raw[i];
          }
          const rms = Math.sqrt(sumSq / raw.length);
          const level = Math.min(100, Math.round(rms * 420));
          const nowMs = performance.now();
          if (
            nowMs - lastMicUpdateRef.current >= 140 &&
            Math.abs(level - lastMicLevelRef.current) >= 4
          ) {
            lastMicUpdateRef.current = nowMs;
            lastMicLevelRef.current = level;
            setMicLevel(level);
          }

          if (ws.readyState !== WebSocket.OPEN) return;
          // Soft noise-gate: zero out very quiet background floor (< 0.0015) but STILL send
          // the silence frames so Gemini Live's automatic VAD detects end-of-speech and transcribes.
          const downsampled = downsampleTo16k(raw, ctx.sampleRate);
          if (rms < 0.0015) {
            downsampled.fill(0);
          }
          ws.send(
            JSON.stringify({
              type: "audio_chunk",
              data: float32ToPcm16Base64(downsampled),
            })
          );
        };

        // Route through silent GainNode(0) to avoid local feedback loop while keeping processor running
        const silentGain = ctx.createGain();
        silentGain.gain.value = 0;
        source.connect(processor);
        processor.connect(silentGain);
        silentGain.connect(ctx.destination);

        setMicActive(true);
        setWsStatus("connected");
      };

      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data) as Record<string, unknown>;
          if (msg.type === "cart_updated" && msg.cart && onCartUpdatedRef.current) {
            onCartUpdatedRef.current(msg.cart as CartState);
          } else if (msg.type === "transcript_delta" && typeof msg.text === "string") {
            appendTranscript(
              (msg.speaker as TranscriptLine["speaker"]) || "counter",
              msg.text,
              Boolean(msg.is_partial)
            );
          } else if (msg.type === "stock_alert" && typeof msg.message === "string") {
            setStockAlert({
              severity: msg.severity === "out_of_stock" ? "out_of_stock" : "low_stock",
              sku_id: String(msg.sku_id || ""),
              name: String(msg.name || ""),
              requested_qty: Number(msg.requested_qty ?? 0),
              available_stock: Number(msg.available_stock ?? 0),
              message: msg.message,
              timestamp: new Date().toLocaleTimeString(),
            });
          } else if (msg.type === "price_lookup" && Array.isArray(msg.items)) {
            setPriceLookup({
              query: String(msg.query || ""),
              items: msg.items as PriceLookupItem[],
              timestamp: new Date().toLocaleTimeString(),
            });
          } else if (msg.type === "copilot_hint" && typeof msg.text === "string") {
            const kind = (msg.kind as CopilotMessage["kind"]) || "bill";
            pushCopilotMessage(kind, msg.text);
          } else if (msg.type === "session_status") {
            if (typeof msg.model === "string") setActiveModel(msg.model);
            if (typeof msg.status === "string") setWsStatus(msg.status);
            if (typeof msg.reason === "string") appendTranscript("system", msg.reason);
          } else if (msg.type === "policy_blocked" && typeof msg.reason === "string") {
            setPolicyAlert(msg.reason);
          } else if (msg.type === "catalog_miss" && typeof msg.reason === "string") {
            const query = typeof msg.query === "string" && msg.query ? msg.query : "Item";
            setPolicyAlert(`'${query}' is not in saved store catalog.`);
            appendTranscript("system", `Not in catalog → ${query}`);
          }
          onEventRef.current?.(msg);
        } catch {
          // Ignore non-JSON frames
        }
      };

      ws.onerror = () => {
        appendTranscript("system", "WebSocket connection error on /ws/live.");
      };

      ws.onclose = () => {
        setMicActive(false);
        setMicLevel(0);
        setWsStatus("disconnected");
      };
    } catch (err) {
      appendTranscript(
        "system",
        `Microphone unavailable (${err instanceof Error ? err.message : "permission denied"}). Allow mic access in browser site settings.`
      );
      setWsStatus("mic_blocked");
    }
  }, [micActive, sessionId, appendTranscript, pushCopilotMessage]);

  const sendTextTurn = useCallback(
    (text: string) => {
      const ws = liveWsRef.current;
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "text_turn", text }));
      } else {
        appendTranscript("counter", text);
      }
    },
    [appendTranscript]
  );

  const sendImageFrame = useCallback((base64Jpeg: string) => {
    const ws = liveWsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "image_frame", data: base64Jpeg }));
    }
  }, []);

  return {
    micActive,
    micLevel,
    wsStatus,
    activeModel,
    remainingSeconds,
    transcripts,
    policyAlert,
    setPolicyAlert,
    stockAlert,
    setStockAlert,
    copilotMessages,
    pushCopilotMessage,
    priceLookup,
    setPriceLookup,
    appendTranscript,
    startMic,
    stopMic,
    sendTextTurn,
    sendImageFrame,
  };
}
