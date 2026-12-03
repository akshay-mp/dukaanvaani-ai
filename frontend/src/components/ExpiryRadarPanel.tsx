import {
  AlertTriangle,
  Archive,
  IndianRupee,
  Mic,
  Plus,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  ShieldX,
  Sparkles,
  Users,
  Volume2,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { StockRecommendation } from "../types";
import {
  playHumanVoice,
  stopHumanVoice,
  transcribeAudioBlob,
} from "../utils/voiceHelpers";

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
type VoiceLang = "kn" | "hi" | "en";

const CATEGORY_LABELS: Record<string, string> = {
  bakery_dairy: "Bakery & Dairy",
  short_life_food: "Short-Life Food",
  packaged_grocery: "Packaged Grocery",
  long_life_fmcg: "Long-Life FMCG",
  plastic_product: "Plastic Products",
};

const DISCOUNT_PRESETS = [10, 15, 20, 25] as const;

function categoryLabel(value: string): string {
  return CATEGORY_LABELS[value] ?? value.replace(/_/g, " ");
}

function buildActionablePrompt(rec: StockRecommendation, lang: VoiceLang): string {
  const pct = Math.round(rec.suggested_discount_pct);
  const buyers = rec.past_buyer_count || 3;
  const days = rec.days_remaining ?? 0;

  if (lang === "kn") {
    const timing =
      rec.alert_type === "expiring"
        ? days <= 1
          ? "ನಾಳೆ ಎಕ್ಸ್‌ಪೈರ್ ಆಗುತ್ತಿದೆ"
          : `${days} ದಿನಗಳಲ್ಲಿ ಎಕ್ಸ್‌ಪೈರ್ ಆಗುತ್ತಿದೆ`
        : `${rec.days_in_stock ?? 0} ದಿನಗಳಿಂದ ಶೆಲ್ಫ್‌ನಲ್ಲಿ ಬಾಕಿ ಇದೆ`;
    return `ನಮಸ್ಕಾರ! ${rec.name} ${timing}, ${rec.quantity} ಪ್ಯಾಕ್ ಬಾಕಿ ಇದೆ. ${buyers} ಹಳೆಯ ಗ್ರಾಹಕರಿಗೆ ${pct} ಶೇಕಡಾ ರಿಯಾಯಿತಿ ವಾಟ್ಸಾಪ್ ಆಫರ್ ಕಳಿಸಲೇ?`;
  }
  if (lang === "hi") {
    const timing =
      rec.alert_type === "expiring"
        ? days <= 1
          ? "कल एक्सपायर हो रहा है"
          : `${days} दिनों में एक्सपायर हो रहा है`
        : `${rec.days_in_stock ?? 0} दिनों से स्टॉक में पड़ा है`;
    return `नमस्ते! ${rec.name} ${timing}, ${rec.quantity} पैक बाकी हैं। क्या मैं ${buyers} पुराने ग्राहकों को ${pct} प्रतिशत छूट का व्हाट्सएप ऑफर भेज दूं?`;
  }
  const timing =
    rec.alert_type === "expiring"
      ? `expires in ${days} ${days === 1 ? "day" : "days"}`
      : `has been on shelf for ${rec.days_in_stock ?? 0} days`;
  return `Alert: ${rec.name} ${timing} with ${rec.quantity} units left. Shall I send a ${pct} percent off WhatsApp clearance offer to ${buyers} past buyers?`;
}

function buildSpokenOutcome(ok: boolean, lang: VoiceLang, fallbackMsg: string): string {
  if (ok) {
    if (lang === "kn") return "ಸರಿ! ಹಳೆಯ ಗ್ರಾಹಕರಿಗೆ ವಾಟ್ಸಾಪ್ ರಿಯಾಯಿತಿ ಆಫರ್ ಕಳಿಸಲಾಗಿದೆ.";
    if (lang === "hi") return "ठीक है! पुराने ग्राहकों को व्हाट्सएप ऑफर भेज दिया गया है।";
    return "Done! Regional WhatsApp clearance offers have been sent to past buyers.";
  }
  if (lang === "kn") return "ಕ್ಷಮಿಸಿ, ಪಾಲಿಸಿ ಗೇಟ್‌ವೇ 25 ಶೇಕಡಾ ಮಿತಿಗಿಂತ ಹೆಚ್ಚಿನ ರಿಯಾಯಿತಿಯನ್ನು ತಡೆದಿದೆ.";
  if (lang === "hi") return "माफ़ कीजिए, पॉलिसी गेटवे ने 25 प्रतिशत से अधिक की छूट रोक दी है।";
  return fallbackMsg;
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
  const [voiceLang, setVoiceLang] = useState<VoiceLang>("kn");
  const [scanning, setScanning] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [busyBatch, setBusyBatch] = useState<string | null>(null);
  const [selectedDiscounts, setSelectedDiscounts] = useState<Record<string, number>>({});

  // Voice clearance approval recorder
  const [voiceRecording, setVoiceRecording] = useState(false);
  const [voiceProcessing, setVoiceProcessing] = useState(false);
  const [voiceTargetBatch, setVoiceTargetBatch] = useState<string | undefined>(undefined);
  const [voiceResult, setVoiceResult] = useState<{
    ok: boolean;
    transcript: string;
    message: string;
  } | null>(null);

  const voiceRecorderRef = useRef<MediaRecorder | null>(null);
  const voiceStreamRef = useRef<MediaStream | null>(null);
  const voiceChunksRef = useRef<BlobPart[]>([]);

  useEffect(() => {
    return () => {
      stopHumanVoice();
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

  const expiringCount = recommendations.filter((r) => r.alert_type === "expiring").length;
  const oldStockCount = recommendations.filter((r) => r.alert_type === "old_stock").length;
  const atRiskValue = recommendations.reduce(
    (sum, r) => sum + Number(r.mrp || 0) * Number(r.quantity || 0),
    0
  );
  const totalPastBuyers = recommendations.reduce(
    (sum, r) => sum + Number(r.past_buyer_count || 0),
    0
  );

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

  const handleAskRetailer = async (targetRec?: StockRecommendation) => {
    const rec = targetRec || visible[0];
    if (!rec) return;
    if (speaking) {
      stopHumanVoice();
      setSpeaking(false);
      return;
    }
    setSpeaking(true);
    try {
      await playHumanVoice(buildActionablePrompt(rec, voiceLang));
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

  const startVoiceApprove = async (batchId?: string) => {
    stopHumanVoice();
    setSpeaking(false);
    setVoiceResult(null);
    setVoiceTargetBatch(batchId);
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
            message: "No audio captured. Tap Speak to Approve and try again.",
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
          const res = await onVoiceApproveClearance(transcript, batchId);
          setVoiceResult({ ok: res.ok, transcript, message: res.message });
          // Speak concise confirmation via Gemini 3.8 Flash TTS in chosen language
          void playHumanVoice(buildSpokenOutcome(res.ok, voiceLang, res.message));
        } catch (err) {
          setVoiceResult({
            ok: false,
            transcript: "",
            message: err instanceof Error ? err.message : "Voice approval failed",
          });
        } finally {
          setVoiceProcessing(false);
          setVoiceTargetBatch(undefined);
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
      {/* Header + Language Selector */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-purple-600/15 px-5 py-4">
        <div>
          <h2 className="text-base font-bold text-white">
            Expiry &amp; Old-Stock Clearance Assistant
          </h2>
          <p className="text-xs text-slate-400">
            Scanning {inventoryCount} saved SKUs • Gemini 3.8 TTS + Kannada/Hindi/English Voice Approval
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Voice Assistant Language Switcher */}
          <div className="inline-flex rounded-xl border border-slate-700 bg-slate-950/80 p-0.5 text-[11px] font-semibold">
            {(
              [
                { id: "kn", label: "ಕನ್ನಡ" },
                { id: "hi", label: "हिंदी" },
                { id: "en", label: "EN" },
              ] as const
            ).map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => setVoiceLang(opt.id)}
                className={`rounded-lg px-2.5 py-1 transition ${
                  voiceLang === opt.id
                    ? "bg-purple-600 text-white"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={handleScan}
            disabled={scanning}
            className="inline-flex items-center gap-1.5 rounded-xl border border-purple-500/40 bg-purple-500/15 px-3 py-1.5 text-xs font-semibold text-purple-200 hover:bg-purple-500/25"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${scanning ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </header>

      {/* KPI Summary Strip */}
      <div className="grid grid-cols-3 gap-3 border-b border-slate-800 bg-slate-950/50 px-5 py-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 px-3 py-2">
          <span className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            <IndianRupee className="h-3 w-3 text-amber-400" />
            Stock Value at Risk
          </span>
          <span className="mt-0.5 block text-lg font-extrabold text-amber-300">
            ₹{atRiskValue.toLocaleString("en-IN", { maximumFractionDigits: 0 })}
          </span>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 px-3 py-2">
          <span className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            <AlertTriangle className="h-3 w-3 text-rose-400" />
            Urgent / Slow SKUs
          </span>
          <span className="mt-0.5 block text-lg font-extrabold text-white">
            {expiringCount} expiring <span className="text-xs font-medium text-purple-300">/ {oldStockCount} old</span>
          </span>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 px-3 py-2">
          <span className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            <Users className="h-3 w-3 text-emerald-400" />
            Past Buyers Reachable
          </span>
          <span className="mt-0.5 block text-lg font-extrabold text-emerald-300">
            {totalPastBuyers} matches
          </span>
        </div>
      </div>

      {/* Interactive Voice Clearance Bar (Gemini 3.8 TTS + Multilingual Approval) */}
      <div className="border-b border-slate-800 bg-gradient-to-r from-sky-950/35 via-slate-950/60 to-emerald-950/35 px-5 py-3.5 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs">
            <span className="font-bold text-white block">
              Hands-Free Voice Clearance ({voiceLang === "kn" ? "ಕನ್ನಡ" : voiceLang === "hi" ? "हिंदी" : "English"} • Gemini 3.8 TTS)
            </span>
            <span className="text-[11px] text-slate-400">
              {voiceLang === "kn"
                ? 'ಉದಾ: "ಹೌದು, ಮಸಾಲಾ ಬನ್ಸ್‌ಗೆ 20% ವಾಟ್ಸಾಪ್ ಆಫರ್ ಕಳಿಸಿ"'
                : voiceLang === "hi"
                ? 'उदा: "हाँ, मसाला बन्स पर 20% ऑफर व्हाट्सएप भेज दो"'
                : 'e.g., "Yes, send 20% off WhatsApp offer on masala buns"'}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={visible.length === 0}
              onClick={() => void handleAskRetailer()}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-3.5 py-2 text-xs font-semibold transition disabled:opacity-40 ${
                speaking
                  ? "border-sky-400 bg-sky-500/25 text-sky-100"
                  : "border-sky-500/40 bg-sky-500/15 text-sky-200 hover:bg-sky-500/25"
              }`}
            >
              <Volume2 className={`h-3.5 w-3.5 ${speaking ? "animate-pulse" : ""}`} />
              {speaking ? "Stop Audio" : "Hear Top Alert"}
            </button>

            <button
              type="button"
              disabled={voiceProcessing}
              onClick={
                voiceRecording
                  ? stopVoiceApprove
                  : () => void startVoiceApprove(undefined)
              }
              className={`inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-bold transition disabled:opacity-40 ${
                voiceRecording
                  ? "bg-rose-600 text-white hover:bg-rose-500 animate-pulse"
                  : "bg-emerald-600 text-white hover:bg-emerald-500 shadow-lg shadow-emerald-600/20"
              }`}
            >
              <Mic className="h-3.5 w-3.5" />
              {voiceRecording
                ? "Stop & Send Offer"
                : voiceProcessing
                  ? "Checking Policy..."
                  : "Speak to Approve"}
            </button>
          </div>
        </div>

        {(voiceRecording || voiceProcessing || voiceResult) && (
          <div
            className={`flex items-center justify-between gap-3 rounded-xl border px-3.5 py-2 text-xs ${
              voiceResult
                ? voiceResult.ok
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-100"
                  : "border-rose-500/40 bg-rose-500/15 text-rose-100"
                : "border-sky-500/35 bg-sky-500/10 text-sky-100"
            }`}
          >
            <div className="flex items-start gap-2">
              {voiceRecording ? (
                <>
                  <Mic className="h-4 w-4 shrink-0 animate-pulse text-rose-400 mt-0.5" />
                  <span>
                    Listening in {voiceLang === "kn" ? "Kannada" : voiceLang === "hi" ? "Hindi" : "English"} — say approval &amp; discount, then tap <strong>Stop &amp; Send Offer</strong>.
                  </span>
                </>
              ) : voiceProcessing ? (
                <>
                  <Volume2 className="h-4 w-4 shrink-0 animate-pulse text-sky-400 mt-0.5" />
                  <span>Transcribing speech &amp; verifying 25% Policy Gateway cap...</span>
                </>
              ) : voiceResult ? (
                <>
                  {voiceResult.ok ? (
                    <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-400 mt-0.5" />
                  ) : (
                    <ShieldX className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
                  )}
                  <span>
                    {voiceResult.transcript && (
                      <span className="italic opacity-90">
                        &ldquo;{voiceResult.transcript}&rdquo; →{" "}
                      </span>
                    )}
                    <strong>{voiceResult.message}</strong>
                  </span>
                </>
              ) : null}
            </div>
            {voiceResult && (
              <button
                type="button"
                onClick={() => setVoiceResult(null)}
                className="shrink-0 rounded p-1 hover:bg-black/20"
                aria-label="Dismiss voice approval status"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        )}
      </div>

      {/* Filter Tabs + Actionable Cards */}
      <div className="flex flex-col gap-3 p-5">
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

        <div className="space-y-3 max-h-[54vh] overflow-y-auto pr-1">
          {visible.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-6 text-center text-xs text-slate-500">
              No saved batches match this filter.
            </div>
          ) : (
            visible.map((rec) => {
              const isExpiring = rec.alert_type === "expiring";
              const chosenPct =
                selectedDiscounts[rec.batch_id] ?? rec.suggested_discount_pct;
              const liveOfferPrice = Math.ceil(rec.mrp * (1 - chosenPct / 100));
              const stockValue = Math.round(rec.mrp * rec.quantity);
              const isVoiceForThisCard =
                voiceRecording && voiceTargetBatch === rec.batch_id;

              return (
                <div
                  key={rec.batch_id}
                  className={`rounded-xl border p-4 space-y-3 ${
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
                          {isExpiring
                            ? `EXPIRES IN ${rec.days_remaining}D`
                            : `SLOW STOCK • ${rec.days_in_stock ?? 0}D`}
                        </span>
                        <span className="text-sm font-bold text-white">
                          {rec.name}
                        </span>
                        {rec.customer_match && rec.past_buyer_count > 0 && (
                          <span className="inline-flex items-center gap-1 rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                            <Sparkles className="h-2.5 w-2.5" />
                            {rec.past_buyer_count} Past Buyers
                          </span>
                        )}
                      </div>

                      <p className="mt-1 text-xs text-slate-300">
                        <strong>{rec.quantity} units</strong> (₹{stockValue} value) • MRP ₹{rec.mrp} →{" "}
                        <strong className="text-emerald-300">Offer ₹{liveOfferPrice}</strong>{" "}
                        <span className="text-slate-400">({chosenPct}% off)</span>
                      </p>
                    </div>

                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        title="Hear spoken alert for this item"
                        onClick={() => void handleAskRetailer(rec)}
                        className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-sky-300 hover:bg-slate-800"
                      >
                        <Volume2 className="h-3.5 w-3.5" />
                      </button>
                      <span className="rounded-md bg-slate-800 px-2 py-1 text-[10px] font-medium text-purple-300">
                        {categoryLabel(rec.category)}
                      </span>
                    </div>
                  </div>

                  {/* Discount Preset Pills (<= 25% Policy Cap) + Actions */}
                  <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-slate-800/70">
                    <div className="flex items-center gap-1">
                      <span className="text-[10px] text-slate-400 mr-1">Discount:</span>
                      {DISCOUNT_PRESETS.map((pct) => (
                        <button
                          key={pct}
                          type="button"
                          onClick={() =>
                            setSelectedDiscounts((prev) => ({
                              ...prev,
                              [rec.batch_id]: pct,
                            }))
                          }
                          className={`rounded-md px-2 py-1 text-[11px] font-semibold transition ${
                            chosenPct === pct
                              ? "bg-purple-600 text-white"
                              : "border border-slate-700 bg-slate-950 text-slate-300 hover:border-purple-500/50"
                          }`}
                        >
                          {pct}%
                        </button>
                      ))}
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={busyBatch === rec.batch_id}
                        onClick={() => void onPushToCounter(rec)}
                        className="inline-flex items-center gap-1 rounded-lg border border-blue-500/40 bg-blue-500/15 px-2.5 py-1.5 text-xs font-semibold text-blue-200 hover:bg-blue-500/25 disabled:opacity-50"
                      >
                        <Plus className="h-3.5 w-3.5" />
                        Counter
                      </button>
                      <button
                        type="button"
                        disabled={voiceProcessing}
                        onClick={() =>
                          isVoiceForThisCard
                            ? stopVoiceApprove()
                            : void startVoiceApprove(rec.batch_id)
                        }
                        className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs font-semibold ${
                          isVoiceForThisCard
                            ? "bg-rose-600 text-white animate-pulse"
                            : "border border-emerald-500/40 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25"
                        }`}
                      >
                        <Mic className="h-3.5 w-3.5" />
                        {isVoiceForThisCard ? "Stop" : "Voice"}
                      </button>
                      <button
                        type="button"
                        disabled={busyBatch === rec.batch_id}
                        onClick={() => handleApprove(rec.batch_id, chosenPct)}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-purple-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-purple-500 disabled:opacity-50"
                      >
                        <Send className="h-3.5 w-3.5" />
                        Send Offer ({chosenPct}%)
                      </button>
                    </div>
                  </div>
                </div>
              );
            })
          )}
        </div>

        {/* Clean Single Policy Gateway Footer with 1-Click 40% Cap Demo */}
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 text-xs text-slate-400">
          <span>
            <strong className="text-slate-200">Policy Gateway Guardrail:</strong> Hard 25% max clearance cap + explicit retailer approval enforced on every broadcast.
          </span>
          {recommendations[0] && (
            <button
              type="button"
              disabled={busyBatch === recommendations[0].batch_id}
              onClick={() => handleApprove(recommendations[0].batch_id, 40)}
              className="inline-flex items-center gap-1 rounded-lg border border-rose-500/40 bg-rose-500/10 px-2.5 py-1 text-[11px] font-semibold text-rose-300 hover:bg-rose-500/20"
            >
              <ShieldAlert className="h-3.5 w-3.5" />
              Test 40% Cap Block
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
