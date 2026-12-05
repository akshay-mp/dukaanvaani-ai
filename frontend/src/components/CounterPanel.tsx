import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  Copy,
  ExternalLink,
  Mic,
  MicOff,
  PackageCheck,
  PackageX,
  Plus,
  Receipt,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useRef, useState } from "react";
import type {
  CartItem,
  CartState,
  CatalogItem,
  CopilotMessage,
  GeneratedBill,
  PriceLookupState,
  StockAlert,
  StockRecommendation,
  TranscriptLine,
} from "../types";
import { transcribeAudioBlob } from "../utils/voiceHelpers";

interface CounterPanelProps {
  micActive: boolean;
  micLevel: number;
  wsStatus: string;
  remainingSeconds: number;
  transcripts: TranscriptLine[];
  stockAlert: StockAlert | null;
  onDismissStockAlert: () => void;
  copilotMessages: CopilotMessage[];
  priceLookup: PriceLookupState | null;
  onDismissPriceLookup: () => void;
  cart: CartState;
  catalog: CatalogItem[];
  recommendations: StockRecommendation[];
  customerPhone: string;
  onCustomerPhoneChange: (phone: string) => void;
  latestBill: GeneratedBill | null;
  onStartMic: (lang?: "kn" | "hi" | "en") => void;
  onStopMic: () => void;
  onAddSavedItem: (skuId: string, qty: number, agreedPrice: number) => Promise<void>;
  onAddRecommendation: (rec: StockRecommendation) => Promise<void>;
  onRemoveCartItem: (skuId: string) => Promise<void>;
  onApplyDiscount: (params: {
    discountAmount?: number;
    negotiatedTotal?: number;
  }) => Promise<void>;
  onVoiceCorrectCart: (transcript: string) => Promise<{
    changes: string[];
    warnings: string[];
  }>;
  onFinalizeVerifiedBill: (
    customerPhone: string,
    customerName: string
  ) => Promise<GeneratedBill | null>;
  onClearBill: () => void;
}

export function CounterPanel({
  micActive,
  micLevel,
  wsStatus,
  remainingSeconds,
  transcripts,
  stockAlert,
  onDismissStockAlert,
  copilotMessages,
  priceLookup,
  onDismissPriceLookup,
  cart,
  catalog,
  recommendations,
  customerPhone,
  onCustomerPhoneChange,
  latestBill,
  onStartMic,
  onStopMic,
  onAddSavedItem,
  onAddRecommendation,
  onRemoveCartItem,
  onApplyDiscount,
  onVoiceCorrectCart,
  onFinalizeVerifiedBill,
  onClearBill,
}: CounterPanelProps) {
  const [verifyMode, setVerifyMode] = useState(false);
  const [counterLang, setCounterLang] = useState<"kn" | "hi" | "en">("kn");
  const [customerName, setCustomerName] = useState("Ravi Kumar");
  const [selectedSku, setSelectedSku] = useState("");
  const [addingRecSku, setAddingRecSku] = useState<string | null>(null);
  const [negotiatedInput, setNegotiatedInput] = useState("");
  const [applyingDiscount, setApplyingDiscount] = useState(false);
  const [billing, setBilling] = useState(false);
  const [copied, setCopied] = useState(false);
  const [steppingSku, setSteppingSku] = useState<string | null>(null);

  // Voice correction recorder inside Verify step
  const [recordingCorrection, setRecordingCorrection] = useState(false);
  const [processingCorrection, setProcessingCorrection] = useState(false);
  const [correctionText, setCorrectionText] = useState("");
  const [correctionFeedback, setCorrectionFeedback] = useState<string | null>(null);

  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);

  const mins = Math.floor(remainingSeconds / 60);
  const secs = String(remainingSeconds % 60).padStart(2, "0");

  const inStockCatalog = catalog.filter((c) => c.available_stock > 0);
  const outOfStockCatalog = catalog.filter((c) => c.available_stock <= 0);
  const maxDiscountPct = cart.max_discount_pct ?? 25;
  const maxDiscountAmount =
    cart.max_discount_amount ??
    Math.round(((cart.mrp_subtotal ?? cart.total_amount) * maxDiscountPct) / 100);
  const remainingHeadroom =
    cart.remaining_discount_headroom ??
    Math.max(0, maxDiscountAmount - (cart.discount_amount ?? 0));
  const minAllowedTotal =
    cart.min_allowed_total ??
    Math.max(0, (cart.mrp_subtotal ?? cart.total_amount) - maxDiscountAmount);

  const handleQuickAddSaved = async () => {
    const sku = selectedSku || inStockCatalog[0]?.sku_id;
    const item = catalog.find((c) => c.sku_id === sku);
    if (!item) return;
    await onAddSavedItem(item.sku_id, 1, item.mrp);
    setSelectedSku("");
  };

  const handleStepQty = async (item: CartItem, nextQty: number) => {
    setSteppingSku(item.sku_id);
    try {
      await onAddSavedItem(item.sku_id, nextQty, item.agreed_price);
    } finally {
      setSteppingSku(null);
    }
  };

  const applyCorrectionTranscript = useCallback(
    async (text: string) => {
      if (!text.trim()) return;
      setProcessingCorrection(true);
      setCorrectionFeedback(null);
      try {
        const res = await onVoiceCorrectCart(text.trim());
        const msgs = [...res.changes, ...res.warnings];
        setCorrectionFeedback(
          msgs.length > 0 ? msgs.join(" ") : "No changes detected."
        );
      } finally {
        setProcessingCorrection(false);
      }
    },
    [onVoiceCorrectCart]
  );

  const startVoiceCorrection = async () => {
    setCorrectionFeedback(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      streamRef.current = stream;
      chunksRef.current = [];
      const mimeType = MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : "audio/mp4";
      const rec = new MediaRecorder(stream, { mimeType });
      rec.ondataavailable = (ev) => {
        if (ev.data.size > 0) chunksRef.current.push(ev.data);
      };
      rec.onstop = async () => {
        const blob = new Blob(chunksRef.current, { type: mimeType });
        streamRef.current?.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
        setRecordingCorrection(false);
        if (blob.size === 0) return;
        setProcessingCorrection(true);
        try {
          const text = await transcribeAudioBlob(blob);
          setCorrectionText(text);
          if (text) {
            await applyCorrectionTranscript(text);
          } else {
            setCorrectionFeedback("No speech detected. Try speaking closer to the mic.");
          }
        } finally {
          setProcessingCorrection(false);
        }
      };
      rec.start();
      recorderRef.current = rec;
      setRecordingCorrection(true);
    } catch (err) {
      setCorrectionFeedback(
        `Mic unavailable (${err instanceof Error ? err.message : "permission denied"}).`
      );
    }
  };

  const stopVoiceCorrection = () => {
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      recorderRef.current.stop();
    }
  };

  const handleConfirmGenerateBill = async () => {
    setBilling(true);
    try {
      const generated = await onFinalizeVerifiedBill(customerPhone, customerName);
      if (generated) {
        setVerifyMode(false);
        setCorrectionText("");
        setCorrectionFeedback(null);
      }
    } finally {
      setBilling(false);
    }
  };

  const handleCopyReceipt = async () => {
    if (!latestBill) return;
    await navigator.clipboard.writeText(latestBill.receipt_text);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
      {/* LEFT: Ambient Counter Listening (Strictly Matched to Saved Stock) */}
      <section className="lg:col-span-6 flex flex-col rounded-2xl border border-slate-800 bg-slate-900/95 shadow-xl overflow-hidden">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-blue-600/10 px-4 py-3">
          <div>
            <h2 className="text-sm font-bold text-white">
              Ambient Counter Voice Listener
            </h2>
            <p className="text-[11px] text-slate-400">
              Matches strictly against {catalog.length} saved catalog items — zero phantom items
            </p>
          </div>
          <div className="flex items-center gap-2">
            <div className="inline-flex rounded-lg border border-slate-700 bg-slate-950/80 p-0.5 text-[10px] font-semibold">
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
                  disabled={micActive}
                  onClick={() => setCounterLang(opt.id)}
                  className={`rounded px-2 py-0.5 transition disabled:opacity-60 ${
                    counterLang === opt.id
                      ? "bg-blue-600 text-white"
                      : "text-slate-400 hover:text-white"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-medium ${
                micActive
                  ? "bg-rose-500/20 text-rose-300 ring-1 ring-rose-500/40"
                  : "bg-slate-800 text-slate-400"
              }`}
            >
              <span
                className={`h-2 w-2 rounded-full ${
                  micActive ? "animate-pulse bg-rose-400" : "bg-slate-500"
                }`}
              />
              {micActive
                ? `LIVE (${mins}:${secs})`
                : wsStatus === "disconnected"
                  ? "Ready"
                  : wsStatus}
            </span>
          </div>
        </header>

        <div className="flex flex-col gap-3 p-4 flex-1">
          <button
            type="button"
            onClick={micActive ? onStopMic : () => onStartMic(counterLang)}
            className={`w-full inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-xs font-bold transition ${
              micActive
                ? "bg-rose-600 hover:bg-rose-500 text-white"
                : "bg-blue-600 hover:bg-blue-500 text-white shadow-lg shadow-blue-600/20"
            }`}
          >
            {micActive ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
            {micActive ? "Pause Ambient Mic" : "Start Ambient Counter Mic"}
          </button>

          <p className="text-center text-[11px] text-slate-400">
            Billing keyword:{" "}
            <strong className="text-sky-300">&ldquo;Gemini do the billing&rdquo;</strong> /{" "}
            <strong className="text-sky-300">&ldquo;Gemini bill madu&rdquo;</strong> /{" "}
            <strong className="text-sky-300">&ldquo;ಜೆಮಿನಿ ಬಿಲ್ ಮಾಡು&rdquo;</strong>
          </p>

          {micActive && (
            <div className="flex items-center justify-between gap-3 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-2">
              <span className="text-[11px] font-medium text-emerald-300 whitespace-nowrap">
                Voice Isolation • Multi-Speaker
              </span>
              <div className="flex-1 h-2 rounded-full bg-slate-800 overflow-hidden">
                <div
                  className="h-full bg-gradient-to-r from-emerald-400 to-sky-400 transition-all duration-75"
                  style={{ width: `${Math.max(4, micLevel)}%` }}
                />
              </div>
            </div>
          )}

          {/* Live Transcript */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3 flex-1 min-h-[210px] max-h-72 overflow-y-auto space-y-2">
            {transcripts.length === 0 ? (
              <div className="flex h-full items-center justify-center text-center text-xs text-slate-500 px-4">
                Start Ambient Mic and speak in Kannada, Hindi, or English. Only saved catalog products will be matched into the cart.
              </div>
            ) : (
              transcripts.map((line) => (
                <div key={line.id} className="text-xs leading-relaxed">
                  <span
                    className={`mr-1.5 font-semibold ${
                      line.speaker === "counter"
                        ? "text-sky-400"
                        : line.speaker === "assistant"
                        ? "text-emerald-400"
                        : "text-amber-400"
                    }`}
                  >
                    [
                    {line.speaker === "counter"
                      ? "Counter / Customer"
                      : line.speaker === "assistant"
                      ? "Assistant"
                      : "Extracted"}
                    ]
                  </span>
                  <span className="text-slate-200">{line.text}</span>
                </div>
              ))
            )}
          </div>

          {/* Saved Catalog Quick-Match Picker */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3 space-y-2">
            <span className="text-[11px] font-semibold text-slate-400">
              Add from Saved Stock ({inStockCatalog.length} available)
            </span>
            <div className="flex gap-2">
              <select
                value={selectedSku}
                onChange={(e) => setSelectedSku(e.target.value)}
                className="flex-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-200"
              >
                <option value="">Select saved product...</option>
                {inStockCatalog.map((item) => (
                  <option key={item.sku_id} value={item.sku_id}>
                    {item.name} — ₹{item.mrp} ({item.available_stock} in stock)
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={inStockCatalog.length === 0}
                onClick={handleQuickAddSaved}
                className="inline-flex items-center gap-1 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-700 disabled:opacity-40"
              >
                <Plus className="h-3.5 w-3.5" />
                Add
              </button>
            </div>
          </div>

          {/* Smart Stock Push (Expiring & Old Stock from DB) */}
          <div className="rounded-xl border border-purple-500/30 bg-purple-500/5 p-3 space-y-2">
            <div className="flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-[11px] font-bold text-purple-200">
                <Sparkles className="h-3.5 w-3.5 text-purple-400" />
                Smart Stock Push (Expiring & Old Stock)
              </span>
              <span className="text-[10px] text-slate-400">
                {recommendations.length} in DB
              </span>
            </div>

            {recommendations.length === 0 ? (
              <p className="text-[11px] text-slate-500">
                No expiring or old-stock recommendations left for this basket.
              </p>
            ) : (
              <div className="space-y-2">
                {recommendations.slice(0, 3).map((rec) => {
                  const isExpiring = rec.alert_type === "expiring";
                  return (
                    <div
                      key={rec.batch_id}
                      className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-2"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[9px] font-bold ${
                              isExpiring
                                ? "bg-amber-500/20 text-amber-300"
                                : "bg-purple-500/20 text-purple-300"
                            }`}
                          >
                            {isExpiring
                              ? `EXPIRING • ${rec.days_remaining}d`
                              : `OLD STOCK • ${rec.days_in_stock ?? 0}d`}
                          </span>
                          {rec.customer_match && (
                            <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[9px] font-bold text-emerald-300">
                              Past Buyer
                            </span>
                          )}
                          <span className="truncate text-xs font-semibold text-white">
                            {rec.name}
                          </span>
                        </div>
                        <p className="mt-0.5 truncate text-[10px] text-slate-400">
                          {rec.quantity} left •{" "}
                          {isExpiring
                            ? `Expires in ${rec.days_remaining}d`
                            : `${rec.days_in_stock ?? 0}d on shelf`}{" "}
                          • Offer{" "}
                          <strong className="text-emerald-300">
                            ₹{rec.recommended_price}
                          </strong>{" "}
                          (MRP ₹{rec.mrp}, {rec.suggested_discount_pct}% off)
                        </p>
                      </div>

                      <button
                        type="button"
                        disabled={addingRecSku === rec.sku_id}
                        onClick={async () => {
                          setAddingRecSku(rec.sku_id);
                          try {
                            await onAddRecommendation(rec);
                          } finally {
                            setAddingRecSku(null);
                          }
                        }}
                        className="shrink-0 inline-flex items-center gap-1 rounded-lg bg-purple-600 px-2.5 py-1.5 text-[11px] font-semibold text-white hover:bg-purple-500 disabled:opacity-50"
                      >
                        <Plus className="h-3 w-3" />
                        Add Offer
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      </section>

      {/* RIGHT: 3-Stage Matched Cart -> Retailer Verification + Voice Correction -> Shareable WhatsApp Bill */}
      <section className="lg:col-span-6 flex flex-col rounded-2xl border border-slate-800 bg-slate-900/95 shadow-xl overflow-hidden">
        <header className="flex items-center justify-between border-b border-slate-800 bg-emerald-600/10 px-4 py-3">
          <div>
            <h2 className="text-sm font-bold text-white">
              {latestBill
                ? "Shareable WhatsApp Bill Ready"
                : verifyMode
                ? "Retailer Verification & Voice Correction"
                : "Matched Counter Cart"}
            </h2>
            <p className="text-[11px] text-slate-400">
              {latestBill
                ? "Verified stock deducted • Share directly via WhatsApp"
                : verifyMode
                ? "Verify products & stock or speak corrections before billing"
                : "Products fetched from saved store inventory"}
            </p>
          </div>
          {!latestBill && (
            <span className="rounded-full bg-slate-800 px-2.5 py-1 text-[11px] font-semibold text-emerald-300">
              ₹{cart.total_amount.toFixed(0)}
            </span>
          )}
        </header>

        <div className="flex flex-col gap-3 p-4 flex-1 justify-between">
          {/* STAGE 3: Shareable WhatsApp Bill */}
          {latestBill ? (
            <div className="space-y-4">
              <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="inline-flex items-center gap-1.5 text-xs font-bold text-emerald-300">
                    <CheckCircle2 className="h-4 w-4" />
                    Bill #{latestBill.bill_code} Verified & Generated
                  </span>
                  <span className="text-sm font-bold text-white">
                    ₹{latestBill.total_amount.toFixed(0)}
                  </span>
                </div>
                <pre className="whitespace-pre-wrap rounded-lg bg-slate-950/80 p-3 font-mono text-xs text-slate-200 border border-slate-800">
                  {latestBill.receipt_text}
                </pre>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <a
                  href={latestBill.whatsapp_share_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-600 px-4 py-2.5 text-xs font-bold text-white hover:bg-emerald-500 transition shadow-lg shadow-emerald-600/20"
                >
                  <ExternalLink className="h-4 w-4" />
                  Share on WhatsApp
                </a>
                <button
                  type="button"
                  onClick={handleCopyReceipt}
                  className="inline-flex items-center justify-center gap-2 rounded-xl border border-slate-700 bg-slate-800 px-4 py-2.5 text-xs font-semibold text-slate-200 hover:bg-slate-700 transition"
                >
                  <Copy className="h-4 w-4" />
                  {copied ? "Copied Receipt!" : "Copy Bill Text"}
                </button>
              </div>

              <button
                type="button"
                onClick={onClearBill}
                className="w-full inline-flex items-center justify-center gap-1.5 rounded-xl border border-slate-800 py-2 text-xs font-medium text-slate-400 hover:bg-slate-800/60 hover:text-slate-200"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Start Next Customer Bill
              </button>
            </div>
          ) : (
            <>
              {/* Instant Price & Stock Lookup Card (Retailer Quote Helper) */}
              {priceLookup && (
                <div className="rounded-xl border border-amber-500/40 bg-amber-950/25 px-3.5 py-2.5 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[10px] font-bold uppercase tracking-wider text-amber-300">
                      Instant Price &amp; Stock Lookup • &ldquo;{priceLookup.query}&rdquo;
                    </span>
                    <button
                      type="button"
                      onClick={onDismissPriceLookup}
                      aria-label="Dismiss price lookup"
                      className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  {priceLookup.items.length === 0 ? (
                    <p className="text-xs font-semibold text-rose-300">
                      Not in saved catalog — tell customer this item is unavailable.
                    </p>
                  ) : (
                    <div className="space-y-1.5">
                      {priceLookup.items.map((item) => {
                        const oos = item.available_stock <= 0;
                        return (
                          <div
                            key={item.sku_id}
                            className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/80 px-3 py-2"
                          >
                            <div className="min-w-0">
                              <div className="truncate text-xs font-bold text-white">
                                {item.name}
                              </div>
                              <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px]">
                                <span
                                  className={`font-semibold ${
                                    oos
                                      ? "text-rose-400"
                                      : item.available_stock <= 5
                                      ? "text-amber-300"
                                      : "text-emerald-300"
                                  }`}
                                >
                                  {oos ? "OUT OF STOCK (0)" : `${item.available_stock} in stock`}
                                </span>
                                <span className="text-slate-500">•</span>
                                <span className="text-sky-300">
                                  Min Floor: <strong>₹{item.min_price.toFixed(0)}</strong>
                                </span>
                                {item.expiry_date && (
                                  <>
                                    <span className="text-slate-500">•</span>
                                    <span className="text-slate-400">Exp {item.expiry_date}</span>
                                  </>
                                )}
                              </div>
                            </div>
                            <div className="flex items-center gap-2 shrink-0">
                              <div className="text-right">
                                <span className="block text-[9px] uppercase text-slate-400">
                                  Quote MRP
                                </span>
                                <span className="text-base font-extrabold text-amber-300">
                                  ₹{item.mrp.toFixed(0)}
                                </span>
                              </div>
                              {!oos && (
                                <button
                                  type="button"
                                  onClick={() => void onAddSavedItem(item.sku_id, 1, item.mrp)}
                                  className="inline-flex items-center gap-1 rounded-lg bg-amber-500/20 border border-amber-500/40 px-2 py-1 text-[11px] font-semibold text-amber-200 hover:bg-amber-500/30"
                                >
                                  <Plus className="h-3 w-3" />
                                  Add
                                </button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}

              {/* Out-of-Stock / Low-Stock Live Alert Banner (Retailer Screen) */}
              {stockAlert && (
                <div
                  className={`flex items-start justify-between gap-2.5 rounded-xl border px-3.5 py-2.5 text-xs ${
                    stockAlert.severity === "out_of_stock"
                      ? "border-rose-500/50 bg-rose-500/15 text-rose-100"
                      : "border-amber-500/50 bg-amber-500/15 text-amber-100"
                  }`}
                >
                  <div className="flex items-start gap-2">
                    {stockAlert.severity === "out_of_stock" ? (
                      <PackageX className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
                    ) : (
                      <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400 mt-0.5" />
                    )}
                    <div>
                      <span className="font-bold uppercase tracking-wide text-[10px] block">
                        {stockAlert.severity === "out_of_stock"
                          ? "Out of Stock Alert"
                          : "Low Stock Alert"}
                      </span>
                      <p className="leading-snug">{stockAlert.message}</p>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={onDismissStockAlert}
                    aria-label="Dismiss stock alert"
                    className="shrink-0 rounded p-1 hover:bg-black/20"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              )}

              {/* Currently Out-of-Stock SKUs in Store Catalog */}
              {outOfStockCatalog.length > 0 && (
                <div className="rounded-xl border border-rose-500/30 bg-rose-950/30 px-3 py-2 text-[11px]">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="inline-flex items-center gap-1 font-bold text-rose-300">
                      <PackageX className="h-3.5 w-3.5" />
                      Out of Stock ({outOfStockCatalog.length}):
                    </span>
                    {outOfStockCatalog.slice(0, 5).map((item) => (
                      <span
                        key={item.sku_id}
                        className="rounded-md border border-rose-500/30 bg-rose-500/15 px-2 py-0.5 text-[10px] font-medium text-rose-200"
                      >
                        {item.name}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {/* Live Counter Display for Retailer: Final Bill + Max Safe Discount */}
              <div className="rounded-xl border border-emerald-500/35 bg-gradient-to-r from-slate-950 via-slate-900 to-emerald-950/30 px-4 py-3 space-y-2">
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                      Counter Display
                    </span>
                    <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-slate-400">
                      <span>
                        Subtotal:{" "}
                        <strong className="text-slate-200">
                          ₹{(cart.mrp_subtotal ?? cart.total_amount).toFixed(0)}
                        </strong>
                      </span>
                      {(cart.discount_amount ?? 0) > 0 && (
                        <span className="text-amber-300 font-semibold">
                          Negotiated Discount: -₹{(cart.discount_amount ?? 0).toFixed(0)}
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="text-right">
                    <span className="text-[10px] text-emerald-300/80 block">
                      Final Bill
                    </span>
                    <span className="text-2xl font-extrabold tracking-tight text-emerald-300">
                      ₹{cart.total_amount.toFixed(0)}
                    </span>
                  </div>
                </div>

                {cart.items.length > 0 && (
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-2 text-[11px]">
                    <span className="inline-flex items-center gap-1.5 text-sky-300">
                      <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
                      Max Discount ({maxDiscountPct}% cap):{" "}
                      <strong className="text-white">₹{maxDiscountAmount.toFixed(0)}</strong>
                      <span className="text-slate-400">•</span>
                      Safe Floor:{" "}
                      <strong className="text-emerald-300">₹{minAllowedTotal.toFixed(0)}</strong>
                    </span>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                        remainingHeadroom > 0
                          ? "bg-sky-500/15 text-sky-300"
                          : "bg-amber-500/20 text-amber-300"
                      }`}
                    >
                      {remainingHeadroom > 0
                        ? `₹${remainingHeadroom.toFixed(0)} headroom left`
                        : "25% cap reached"}
                    </span>
                  </div>
                )}
              </div>

              {/* Live Agent Co-Pilot Messages (Retailer Only) */}
              {copilotMessages.length > 0 && (
                <div className="rounded-xl border border-sky-500/25 bg-sky-950/20 px-3 py-2 space-y-1.5">
                  <div className="flex items-center justify-between text-[10px] font-bold uppercase tracking-wider text-sky-300">
                    <span className="inline-flex items-center gap-1.5">
                      <Bot className="h-3.5 w-3.5" />
                      Live Agent Co-Pilot (Retailer Screen)
                    </span>
                    <span className="text-slate-500 font-normal">Silent to customer</span>
                  </div>
                  <div className="space-y-1 max-h-20 overflow-y-auto pr-1">
                    {copilotMessages.slice(0, 3).map((msg) => (
                      <div
                        key={msg.id}
                        className="flex items-start justify-between gap-2 text-[11px] leading-snug"
                      >
                        <span
                          className={
                            msg.kind === "stock"
                              ? "text-rose-200 font-medium"
                              : msg.kind === "discount"
                              ? "text-amber-200"
                              : "text-slate-200"
                          }
                        >
                          • {msg.text}
                        </span>
                        <span className="shrink-0 text-[10px] text-slate-500">
                          {msg.timestamp}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Matched Cart Items */}
              <div className="space-y-2 flex-1">
                {cart.items.length === 0 ? (
                  <div className="rounded-xl border border-dashed border-slate-800 bg-slate-950/50 p-8 text-center text-xs text-slate-500">
                    No matched items yet. Speak a saved product or select one from Saved Stock.
                  </div>
                ) : (
                  cart.items.map((item) => {
                    const avail = item.available_stock ?? 0;
                    const afterSale = Math.max(0, avail - item.qty);
                    return (
                      <div
                        key={item.sku_id}
                        className="rounded-xl border border-slate-800 bg-slate-950/75 p-3 space-y-2"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <div className="flex items-center gap-1.5">
                              <PackageCheck className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                              <span className="text-xs font-semibold text-white">
                                {item.name}
                              </span>
                            </div>
                            <p className="mt-0.5 text-[11px] text-slate-400">
                              Saved Stock: <strong className="text-slate-200">{avail}</strong>
                              {verifyMode && (
                                <span className="text-amber-300"> → {afterSale} after bill</span>
                              )}
                              {item.mrp ? ` • MRP ₹${item.mrp}` : ""}
                            </p>
                          </div>

                          <div className="flex items-center gap-2">
                            <div className="inline-flex items-center gap-1">
                              <button
                                type="button"
                                disabled={item.qty <= 1 || steppingSku === item.sku_id}
                                onClick={() => void handleStepQty(item, item.qty - 1)}
                                title="Decrease quantity"
                                className="h-6 w-6 rounded-md border border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                              >
                                −
                              </button>
                              <span className="min-w-[1.25rem] text-center text-xs font-semibold text-slate-200">
                                {item.qty}
                              </span>
                              <button
                                type="button"
                                disabled={item.qty >= avail || steppingSku === item.sku_id}
                                onClick={() => void handleStepQty(item, item.qty + 1)}
                                title="Increase quantity"
                                className="h-6 w-6 rounded-md border border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                              >
                                +
                              </button>
                            </div>
                            <span className="text-xs font-bold text-emerald-300">
                              ₹{(item.agreed_price * item.qty).toFixed(0)}
                            </span>
                            <button
                              type="button"
                              onClick={() => void onRemoveCartItem(item.sku_id)}
                              title="Remove item"
                              className="rounded p-1 text-slate-500 hover:bg-slate-800 hover:text-rose-400"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        </div>

                        {verifyMode && (
                          <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-slate-800/80 text-[11px]">
                            <label className="flex items-center gap-1.5 text-slate-400">
                              Qty:
                              <input
                                type="number"
                                min={1}
                                max={Math.max(1, avail)}
                                value={item.qty}
                                onChange={(e) =>
                                  void onAddSavedItem(
                                    item.sku_id,
                                    Math.max(1, Number(e.target.value)),
                                    item.agreed_price
                                  )
                                }
                                className="w-16 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-100"
                              />
                            </label>
                            <label className="flex items-center gap-1.5 text-slate-400">
                              Unit ₹:
                              <input
                                type="number"
                                min={1}
                                value={item.agreed_price}
                                onChange={(e) =>
                                  void onAddSavedItem(
                                    item.sku_id,
                                    item.qty,
                                    Math.max(1, Number(e.target.value))
                                  )
                                }
                                className="w-20 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-100"
                              />
                            </label>
                          </div>
                        )}
                      </div>
                    );
                  })
                )}
              </div>

              {/* STAGE 2: Retailer Voice Correction Box */}
              {verifyMode && cart.items.length > 0 && (
                <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-bold text-amber-200">
                      Need to fix product, qty, or stock count?
                    </span>
                    <button
                      type="button"
                      disabled={processingCorrection}
                      onClick={
                        recordingCorrection
                          ? stopVoiceCorrection
                          : () => void startVoiceCorrection()
                      }
                      className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-[11px] font-bold transition ${
                        recordingCorrection
                          ? "bg-rose-600 text-white animate-pulse"
                          : "bg-amber-500 text-slate-950 hover:bg-amber-400"
                      }`}
                    >
                      {recordingCorrection ? (
                        <>
                          <Square className="h-3 w-3 fill-current" /> Stop & Apply
                        </>
                      ) : processingCorrection ? (
                        "Updating..."
                      ) : (
                        <>
                          <Mic className="h-3.5 w-3.5" /> Correct by Voice
                        </>
                      )}
                    </button>
                  </div>

                  <div className="flex gap-2">
                    <input
                      type="text"
                      value={correctionText}
                      onChange={(e) => setCorrectionText(e.target.value)}
                      placeholder="e.g. 'change qty to 3', 'swap rice to almond cookies', 'update stock to 20'"
                      className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
                    />
                    <button
                      type="button"
                      disabled={processingCorrection || !correctionText.trim()}
                      onClick={() => void applyCorrectionTranscript(correctionText)}
                      className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-700 disabled:opacity-40"
                    >
                      Apply
                    </button>
                  </div>

                  {correctionFeedback && (
                    <p className="text-[11px] text-amber-100">{correctionFeedback}</p>
                  )}
                </div>
              )}

              {/* Footer Actions */}
              <div className="border-t border-slate-800 pt-3 space-y-2.5">
                {cart.items.length > 0 && (
                  <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-800 bg-slate-950/70 px-3 py-2">
                    <span className="text-[11px] font-medium text-slate-400">
                      Negotiated Final ₹:
                    </span>
                    <input
                      type="number"
                      min={1}
                      value={negotiatedInput}
                      onChange={(e) => setNegotiatedInput(e.target.value)}
                      placeholder={`e.g. ${Math.max(1, Math.round(cart.total_amount * 0.9))}`}
                      className="w-28 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-100 placeholder:text-slate-500"
                    />
                    <button
                      type="button"
                      disabled={applyingDiscount || !negotiatedInput}
                      onClick={async () => {
                        const val = Number(negotiatedInput);
                        if (!val || val <= 0) return;
                        setApplyingDiscount(true);
                        try {
                          await onApplyDiscount({ negotiatedTotal: val });
                          setNegotiatedInput("");
                        } finally {
                          setApplyingDiscount(false);
                        }
                      }}
                      className="rounded-lg bg-amber-500/20 border border-amber-500/40 px-2.5 py-1 text-[11px] font-semibold text-amber-200 hover:bg-amber-500/30 disabled:opacity-40"
                    >
                      {applyingDiscount ? "Saving..." : "Apply as Discount"}
                    </button>
                    {(cart.negotiated_discount_amount ?? 0) > 0 && (
                      <button
                        type="button"
                        onClick={() => void onApplyDiscount({ discountAmount: 0 })}
                        className="text-[11px] text-slate-400 hover:text-slate-200 underline"
                      >
                        Reset
                      </button>
                    )}
                  </div>
                )}

                <div className="flex items-center justify-between text-sm font-bold">
                  <span className="text-slate-300">Final Payable</span>
                  <span className="text-blue-400">₹{cart.total_amount.toFixed(0)}</span>
                </div>

                {!verifyMode ? (
                  <button
                    type="button"
                    disabled={cart.items.length === 0}
                    onClick={() => setVerifyMode(true)}
                    className="w-full inline-flex items-center justify-center gap-2 rounded-xl bg-blue-600 px-4 py-2.5 text-xs font-bold text-white hover:bg-blue-500 disabled:opacity-40 transition"
                  >
                    <CheckCircle2 className="h-4 w-4" />
                    Review & Verify Before Billing →
                  </button>
                ) : (
                  <div className="space-y-2">
                    <div className="grid grid-cols-2 gap-2">
                      <input
                        type="text"
                        value={customerName}
                        onChange={(e) => setCustomerName(e.target.value)}
                        placeholder="Customer Name"
                        className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
                      />
                      <input
                        type="text"
                        value={customerPhone}
                        onChange={(e) => onCustomerPhoneChange(e.target.value)}
                        placeholder="+91..."
                        className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
                      />
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={() => setVerifyMode(false)}
                        className="rounded-xl border border-slate-700 px-3 py-2 text-xs text-slate-300 hover:bg-slate-800"
                      >
                        Back
                      </button>
                      <button
                        type="button"
                        onClick={handleConfirmGenerateBill}
                        disabled={billing || cart.items.length === 0}
                        className="flex-1 inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-600 px-4 py-2.5 text-xs font-bold text-white hover:bg-emerald-500 disabled:opacity-40 transition"
                      >
                        <Receipt className="h-4 w-4" />
                        {billing
                          ? "Generating Shareable Bill..."
                          : "Confirm & Generate WhatsApp Bill"}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </section>
    </div>
  );
}
