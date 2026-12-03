import {
  AlertTriangle,
  Archive,
  Mic,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  ShieldX,
  Sparkles,
  Volume2,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { StockRecommendation } from "../types";
import { playHumanVoice, transcribeAudioBlob } from "../utils/voiceHelpers";

interface ExpiryRadarPanelProps {
  recommendations: StockRecommendation[];
  inventoryCount: number;
  onScanExpiry: () => Promise<void>;
  onPushToCounter: (rec: StockRecommendation) => Promise<void>;
  onApproveCampaign: (batchId: string, discountPct: number) => Promise<void>;
  onVoiceApproveClearance: (
    transcript: string,
    batchId?: string
  ) => Promise<{ ok: boolean; message: string }>;
}

type FilterMode = "all" | "expiring" | "old_stock";

const CATEGORY_LABELS: Record<string, string> = {
  bakery_dairy: "Bakery & Dairy",
  short_life_food: "Short-Life Food",
  packaged_grocery: "Packaged Grocery",
  long_life_fmcg: "Long-Life FMCG",
  plastic_product: "Plastic Products",
};

function categoryLabel(value: string): string {
  return CATEGORY_LABELS[value] ?? value.replace(/_/g, " ");
}

export function ExpiryRadarPanel({
  recommendations,
  inventoryCount,
  onScanExpiry,
  onPushToCounter,
  onApproveCampaign,
  onVoiceApproveClearance,
}: ExpiryRadarPanelProps) {
  const [filter, setFilter] = useState<FilterMode>("all");
  const [scanning, setScanning] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [busyBatch, setBusyBatch] = useState<string | null>(null);

  // Voice clearance approval recorder (header mic toggle)
  const [voiceRecording, setVoiceRecording] = useState(false);
  const [voiceProcessing, setVoiceProcessing] = useState(false);
  const [voiceResult, setVoiceResult] = useState<{
    ok: boolean;
    transcript: string;
    message: string;
  } | null>(null);

  const voiceRecorderRef = useRef<MediaRecorder | null>(null);
  const voiceStreamRef = useRef<MediaStream | null>(null);
  const voiceChunksRef = useRef<BlobPart[]>([]);

  // Release the microphone if the panel unmounts mid-recording.
  useEffect(() => {
    return () => {
      const rec = voiceRecorderRef.current;
      if (rec && rec.state !== "inactive") {
        rec.onstop = null;
        rec.stop();
      }
      voiceStreamRef.current?.getTracks().forEach((track) => track.stop());
      voiceStreamRef.current = null;
      voiceRecorderRef.current = null;
    };
  }, []);

  const expiringCount = recommendations.filter(
    (r) => r.alert_type === "expiring"
  ).length;
  const oldStockCount = recommendations.filter(
    (r) => r.alert_type === "old_stock"
  ).length;

  const visible = recommendations.filter((r) => {
    if (filter === "all") return true;
    return r.alert_type === filter;
  });

  const handleScan = async () => {
    setScanning(true);
    try {
      await onScanExpiry();
    } finally {
      setScanning(false);
    }
  };

  const handleVoiceBrief = async () => {
    if (visible.length === 0) return;
    setSpeaking(true);
    try {
      const topTwo = visible
        .slice(0, 2)
        .map(
          (r) =>
            `${r.name}, ${r.quantity} units left, ${
              r.alert_type === "expiring"
                ? `expires in ${r.days_remaining} days`
                : `on shelf ${r.days_in_stock ?? 0} days`
            }, recommend ₹${r.recommended_price} (${r.suggested_discount_pct}% off)`
        )
        .join(". Second: ");
      await playHumanVoice(
        `Top stock recommendations from database: ${topTwo}.`
      );
    } finally {
      setSpeaking(false);
    }
  };

  const handleApprove = async (batchId: string, discountPct: number) => {
    setBusyBatch(batchId);
    try {
      await onApproveCampaign(batchId, discountPct);
    } finally {
      setBusyBatch(null);
    }
  };

  const startVoiceApprove = async () => {
    setVoiceResult(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      voiceStreamRef.current = stream;
      voiceChunksRef.current = [];
      const mimeType = MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : "audio/mp4";
      const rec = new MediaRecorder(stream, { mimeType });
      rec.ondataavailable = (ev) => {
        if (ev.data.size > 0) voiceChunksRef.current.push(ev.data);
      };
      rec.onstop = async () => {
        const blob = new Blob(voiceChunksRef.current, { type: mimeType });
        voiceStreamRef.current?.getTracks().forEach((t) => t.stop());
        voiceStreamRef.current = null;
        setVoiceRecording(false);
        if (blob.size === 0) {
          setVoiceResult({
            ok: false,
            transcript: "",
            message: "No audio captured. Tap Voice Approve and speak again.",
          });
          return;
        }
        setVoiceProcessing(true);
        try {
          const transcript = await transcribeAudioBlob(blob);
          if (!transcript) {
            setVoiceResult({
              ok: false,
              transcript: "",
              message: "No speech detected. Speak closer to the mic.",
            });
            return;
          }
          const res = await onVoiceApproveClearance(transcript);
          setVoiceResult({ ok: res.ok, transcript, message: res.message });
        } catch (err) {
          setVoiceResult({
            ok: false,
            transcript: "",
            message: err instanceof Error ? err.message : "Voice approval failed",
          });
        } finally {
          setVoiceProcessing(false);
        }
      };
      rec.start();
      voiceRecorderRef.current = rec;
      setVoiceRecording(true);
    } catch (err) {
      setVoiceResult({
        ok: false,
        transcript: "",
        message: `Mic unavailable (${err instanceof Error ? err.message : "permission denied"}).`,
      });
    }
  };

  const stopVoiceApprove = () => {
    if (voiceRecorderRef.current && voiceRecorderRef.current.state !== "inactive") {
      voiceRecorderRef.current.stop();
    }
  };

  return (
    <section className="flex flex-col rounded-2xl border border-slate-800 bg-slate-900/95 shadow-xl overflow-hidden">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-purple-600/15 px-5 py-4">
        <div>
          <h2 className="text-base font-bold text-white">
            Expiry & Old-Stock Recommendation Pipeline
          </h2>
          <p className="text-xs text-slate-400">
            Scanning {inventoryCount} saved catalog SKUs • {expiringCount} expiring,{" "}
            {oldStockCount} old/slow-moving
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            title="Record a spoken clearance approval (Policy Gateway requires explicit retailer voice approval)"
            disabled={voiceProcessing}
            onClick={
              voiceRecording ? stopVoiceApprove : () => void startVoiceApprove()
            }
            className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs font-semibold disabled:opacity-40 ${
              voiceRecording
                ? "border-rose-500/60 bg-rose-500/25 text-rose-200 hover:bg-rose-500/35"
                : "border-emerald-500/40 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25"
            }`}
          >
            <Mic
              className={`h-3.5 w-3.5 ${voiceRecording ? "animate-pulse" : ""}`}
            />
            {voiceRecording
              ? "Stop & Approve"
              : voiceProcessing
                ? "Approving..."
                : "Voice Approve"}
          </button>
          <button
            type="button"
            disabled={speaking || visible.length === 0}
            onClick={() => void handleVoiceBrief()}
            className="inline-flex items-center gap-1.5 rounded-xl border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-semibold text-sky-200 hover:bg-sky-500/25 disabled:opacity-40"
          >
            <Volume2 className="h-3.5 w-3.5" />
            {speaking ? "Speaking..." : "Voice Brief"}
          </button>
          <button
            type="button"
            onClick={handleScan}
            disabled={scanning}
            className="inline-flex items-center gap-1.5 rounded-xl border border-purple-500/40 bg-purple-500/15 px-3 py-1.5 text-xs font-semibold text-purple-200 hover:bg-purple-500/25"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${scanning ? "animate-spin" : ""}`} />
            Scan Stock
          </button>
        </div>
      </header>

      {/* Voice approval status banner */}
      {(voiceRecording || voiceProcessing || voiceResult) && (
        <div
          className={`flex items-center justify-between gap-3 border-b px-5 py-2.5 text-xs ${
            voiceResult
              ? voiceResult.ok
                ? "border-emerald-500/35 bg-emerald-500/10"
                : "border-rose-500/35 bg-rose-500/10"
              : "border-sky-500/30 bg-sky-500/10"
          }`}
        >
          <div className="flex items-start gap-2">
            {voiceRecording ? (
              <>
                <Mic className="h-4 w-4 shrink-0 animate-pulse text-rose-400" />
                <span className="text-sky-200">
                  Listening — speak your clearance approval (e.g. &ldquo;I
                  approve the 20% clearance offer&rdquo;).
                </span>
              </>
            ) : voiceProcessing ? (
              <>
                <Volume2 className="h-4 w-4 shrink-0 animate-pulse text-sky-400" />
                <span className="text-sky-200">
                  Transcribing approval and checking Policy Gateway...
                </span>
              </>
            ) : voiceResult ? (
              <>
                {voiceResult.ok ? (
                  <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-400" />
                ) : (
                  <ShieldX className="h-4 w-4 shrink-0 text-rose-400" />
                )}
                <span
                  className={voiceResult.ok ? "text-emerald-200" : "text-rose-200"}
                >
                  {voiceResult.transcript && (
                    <span className="italic">
                      &ldquo;{voiceResult.transcript}&rdquo; →{" "}
                    </span>
                  )}
                  {voiceResult.message}
                </span>
              </>
            ) : null}
          </div>
          {voiceResult && (
            <button
              type="button"
              onClick={() => setVoiceResult(null)}
              className="shrink-0 rounded p-1 hover:bg-slate-700/60"
              aria-label="Dismiss voice approval status"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      )}

      <div className="flex flex-col gap-3 p-5">
        {/* Filter Tabs */}
        <div className="flex flex-wrap items-center gap-2">
          {(
            [
              { id: "all", label: `All (${recommendations.length})` },
              { id: "expiring", label: `Expiring Soon (${expiringCount})` },
              { id: "old_stock", label: `Old / Slow Stock (${oldStockCount})` },
            ] as const
          ).map((pill) => (
            <button
              key={pill.id}
              type="button"
              onClick={() => setFilter(pill.id)}
              className={`rounded-lg px-3 py-1 text-xs font-semibold transition ${
                filter === pill.id
                  ? "bg-purple-600 text-white"
                  : "border border-slate-800 bg-slate-950/70 text-slate-400 hover:text-white"
              }`}
            >
              {pill.label}
            </button>
          ))}
        </div>

        <div className="space-y-3 max-h-[60vh] overflow-y-auto pr-1">
          {visible.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-6 text-center text-xs text-slate-500">
              No saved batches match this filter.
            </div>
          ) : (
            visible.map((rec) => {
              const isExpiring = rec.alert_type === "expiring";
              return (
                <div
                  key={rec.batch_id}
                  className={`rounded-xl border p-4 space-y-2.5 ${
                    isExpiring
                      ? "border-amber-500/35 bg-amber-500/5"
                      : "border-purple-500/35 bg-purple-500/5"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        {isExpiring ? (
                          <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0" />
                        ) : (
                          <Archive className="h-4 w-4 text-purple-400 shrink-0" />
                        )}
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                            isExpiring
                              ? "bg-amber-500/20 text-amber-300"
                              : "bg-purple-500/20 text-purple-300"
                          }`}
                        >
                          {isExpiring ? "EXPIRING" : "OLD STOCK"}
                        </span>
                        <span className="text-sm font-semibold text-white">
                          {rec.name}
                        </span>
                        {rec.customer_match && rec.past_buyer_count > 0 && (
                          <span className="inline-flex items-center gap-1 rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                            <Sparkles className="h-2.5 w-2.5" />
                            Past Buyer Match
                          </span>
                        )}
                      </div>

                      <p className="mt-1 text-xs text-slate-400">
                        {rec.quantity} units left • MRP ₹{rec.mrp} →{" "}
                        <strong className="text-emerald-300">
                          Offer ₹{rec.recommended_price}
                        </strong>{" "}
                        ({rec.suggested_discount_pct}% off) •{" "}
                        <span
                          className={`font-semibold ${
                            isExpiring ? "text-amber-300" : "text-purple-300"
                          }`}
                        >
                          {isExpiring
                            ? `${rec.days_remaining}d remaining`
                            : `${rec.days_in_stock ?? 0}d on shelf (${rec.recent_sold_qty} sold)`}
                        </span>
                      </p>
                    </div>

                    <div className="text-right shrink-0">
                      <span className="rounded-md bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-purple-300">
                        {categoryLabel(rec.category)}
                      </span>
                      <p className="mt-1 text-[10px] text-slate-500">
                        {rec.past_buyer_count} past{" "}
                        {rec.past_buyer_count === 1 ? "buyer" : "buyers"}
                      </p>
                    </div>
                  </div>

                  <div className="text-[11px] text-slate-400">
                    Rule: <code className="text-slate-300">{rec.trigger_reason}</code>
                  </div>

                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      disabled={busyBatch === rec.batch_id}
                      onClick={() => void onPushToCounter(rec)}
                      className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-blue-600 px-3 py-2 text-xs font-semibold text-white hover:bg-blue-500 disabled:opacity-50"
                    >
                      <Plus className="h-3.5 w-3.5" />
                      Push at Counter
                    </button>
                    <button
                      type="button"
                      disabled={busyBatch === rec.batch_id}
                      onClick={() =>
                        handleApprove(rec.batch_id, rec.suggested_discount_pct)
                      }
                      className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-xl bg-purple-600 px-3 py-2 text-xs font-semibold text-white hover:bg-purple-500 disabled:opacity-50"
                    >
                      <Volume2 className="h-3.5 w-3.5" />
                      WhatsApp Clearance ({rec.suggested_discount_pct}% off)
                    </button>
                    <button
                      type="button"
                      title="Test Policy Gateway 25% cap enforcement"
                      disabled={busyBatch === rec.batch_id}
                      onClick={() => handleApprove(rec.batch_id, 40)}
                      className="inline-flex items-center gap-1 rounded-xl border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs font-semibold text-rose-300 hover:bg-rose-500/20"
                    >
                      <ShieldAlert className="h-3.5 w-3.5" />
                      Test 40% Cap
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3 text-xs text-slate-400">
          <strong className="text-slate-200">Policy Gateway Guardrail:</strong> Hard 25% max clearance discount + explicit retailer approval enforced on every counter offer and WhatsApp broadcast.
        </div>
      </div>
    </section>
  );
}
