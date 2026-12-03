import {
  Camera,
  CheckCircle2,
  Images,
  Mic,
  MicOff,
  Package,
  PackagePlus,
  Search,
  Sparkles,
  Trash2,
  UploadCloud,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { CatalogItem } from "../types";
import { transcribeAudioBlob } from "../utils/voiceHelpers";

interface BulkStockingFlowProps {
  catalog: CatalogItem[];
  onCatalogPublished: () => Promise<void>;
  onStockUpdated: () => Promise<void>;
}

interface DraftCatalogItem {
  temp_id: string;
  filename: string;
  preview_url: string;
  image_url: string;
  name: string;
  category: string;
  description: string;
  mrp: number;
  quantity: number;
  expiry_date: string;
  voice_transcript: string;
  verified: boolean;
}

const CATEGORY_LABELS: Record<string, string> = {
  bakery_dairy: "Bakery & Dairy",
  short_life_food: "Short-Life Food",
  packaged_grocery: "Packaged Grocery",
  long_life_fmcg: "Long-Life FMCG",
  plastic_product: "Plastic Products",
};

const CATEGORY_OPTIONS = Object.entries(CATEGORY_LABELS).map(
  ([value, label]) => ({ value, label })
);

function categoryLabel(value: string): string {
  return CATEGORY_LABELS[value] ?? value.replace(/_/g, " ");
}

export function BulkStockingFlow({
  catalog,
  onCatalogPublished,
  onStockUpdated,
}: BulkStockingFlowProps) {
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [previewUrls, setPreviewUrls] = useState<string[]>([]);
  const [draftItems, setDraftItems] = useState<DraftCatalogItem[]>([]);
  const [classifying, setClassifying] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [activeVoiceId, setActiveVoiceId] = useState<string | null>(null);
  const [transcribingId, setTranscribingId] = useState<string | null>(null);
  const [parsingId, setParsingId] = useState<string | null>(null);
  const [cameraActive, setCameraActive] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [updatingSku, setUpdatingSku] = useState<string | null>(null);
  const [stockDrafts, setStockDrafts] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const camStreamRef = useRef<MediaStream | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const micStreamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);
  const previewUrlsRef = useRef<string[]>([]);

  useEffect(() => {
    previewUrlsRef.current = previewUrls;
  }, [previewUrls]);

  const stopCamera = useCallback(() => {
    if (camStreamRef.current) {
      camStreamRef.current.getTracks().forEach((t) => t.stop());
      camStreamRef.current = null;
    }
    setCameraActive(false);
  }, []);

  const stopVoice = useCallback(() => {
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      try {
        mediaRecorderRef.current.stop();
      } catch {
        // Ignore
      }
    }
    mediaRecorderRef.current = null;
    if (micStreamRef.current) {
      micStreamRef.current.getTracks().forEach((t) => t.stop());
      micStreamRef.current = null;
    }
    setActiveVoiceId(null);
  }, []);

  useEffect(() => {
    return () => {
      stopCamera();
      stopVoice();
      previewUrlsRef.current.forEach((u) => URL.revokeObjectURL(u));
    };
  }, [stopCamera, stopVoice]);

  const appendFiles = (newFiles: File[]) => {
    if (newFiles.length === 0) return;
    const newUrls = newFiles.map((f) => URL.createObjectURL(f));
    setSelectedFiles((prev) => [...prev, ...newFiles]);
    setPreviewUrls((prev) => [...prev, ...newUrls]);
    setDraftItems([]);
    setError(null);
  };

  const handleSelectFiles = (files: FileList | null) => {
    if (!files || files.length === 0) return;
    appendFiles(Array.from(files));
  };

  const startCamera = async () => {
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment" },
      });
      camStreamRef.current = stream;
      setCameraActive(true);
      window.setTimeout(() => {
        if (videoRef.current) videoRef.current.srcObject = stream;
      }, 50);
    } catch (err) {
      setError(
        `Camera unavailable (${err instanceof Error ? err.message : "permission denied"}). Use photo upload instead.`
      );
    }
  };

  const handleCameraSnap = () => {
    const video = videoRef.current;
    if (!video) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth || 640;
    canvas.height = video.videoHeight || 480;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    canvas.toBlob(
      (blob) => {
        if (!blob) return;
        const file = new File([blob], `camera_${Date.now()}.jpg`, { type: "image/jpeg" });
        appendFiles([file]);
        stopCamera();
      },
      "image/jpeg",
      0.85
    );
  };

  const handleClassifyBatch = async () => {
    if (selectedFiles.length === 0) {
      setError("Upload or snap 1 or more product photos first.");
      return;
    }
    setClassifying(true);
    setError(null);
    try {
      const form = new FormData();
      selectedFiles.forEach((file) => form.append("photos", file));
      const resp = await fetch("/api/catalog/classify-batch", {
        method: "POST",
        body: form,
      });
      if (!resp.ok) throw new Error("Batch classification failed");
      const data = await resp.json();
      const items: DraftCatalogItem[] = (data.items || []).map(
        (item: Record<string, unknown>, idx: number) => ({
          temp_id: String(item.temp_id || `item_${idx + 1}`),
          filename: String(item.filename || ""),
          preview_url: previewUrls[idx] || "",
          image_url: String(item.image_url || ""),
          name: String(item.name || "Retail Product"),
          category: String(item.category || "packaged_grocery"),
          description: String(item.description || ""),
          mrp: Number(item.mrp ?? 100),
          quantity: Number(item.quantity ?? 10),
          expiry_date: String(
            item.expiry_date ||
              new Date(Date.now() + 30 * 86400000).toISOString().slice(0, 10)
          ),
          voice_transcript: "",
          verified: false,
        })
      );
      setDraftItems(items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to classify product photos");
    } finally {
      setClassifying(false);
    }
  };

  const updateItem = (tempId: string, patch: Partial<DraftCatalogItem>) => {
    setDraftItems((prev) =>
      prev.map((item) => (item.temp_id === tempId ? { ...item, ...patch } : item))
    );
  };

  const removeItem = (tempId: string) => {
    setDraftItems((prev) => prev.filter((item) => item.temp_id !== tempId));
  };

  const startItemVoice = async (tempId: string) => {
    stopVoice();
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      micStreamRef.current = stream;
      chunksRef.current = [];
      const mimeType = MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : "audio/mp4";
      const recorder = new MediaRecorder(stream, { mimeType });
      recorder.ondataavailable = (ev) => {
        if (ev.data.size > 0) chunksRef.current.push(ev.data);
      };
      recorder.onstop = async () => {
        const blob = new Blob(chunksRef.current, { type: mimeType });
        if (micStreamRef.current) {
          micStreamRef.current.getTracks().forEach((t) => t.stop());
          micStreamRef.current = null;
        }
        setActiveVoiceId(null);
        if (blob.size === 0) return;

        setTranscribingId(tempId);
        try {
          const text = await transcribeAudioBlob(blob);
          if (text) {
            updateItem(tempId, { voice_transcript: text });
          } else {
            setError("No speech detected. Speak closer to the microphone.");
          }
        } catch (err) {
          setError(err instanceof Error ? err.message : "Audio transcription failed");
        } finally {
          setTranscribingId(null);
        }
      };

      recorder.start();
      mediaRecorderRef.current = recorder;
      setActiveVoiceId(tempId);
    } catch (err) {
      setError(
        `Microphone unavailable (${err instanceof Error ? err.message : "permission denied"}).`
      );
      setActiveVoiceId(null);
    }
  };

  const handleApplyVoiceDetails = async (item: DraftCatalogItem) => {
    stopVoice();
    if (!item.voice_transcript.trim()) {
      setError("Record or enter stock count, MRP, or expiry details first.");
      return;
    }
    setParsingId(item.temp_id);
    setError(null);
    try {
      const resp = await fetch("/api/catalog/parse-item-voice", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          transcript: item.voice_transcript.trim(),
          name: item.name,
          category: item.category,
          mrp: item.mrp,
          quantity: item.quantity,
          expiry_date: item.expiry_date,
          description: item.description,
        }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: "Parse failed" }));
        throw new Error(err.detail || "Failed to parse voice details");
      }
      const parsed = await resp.json();
      updateItem(item.temp_id, {
        name: parsed.name || item.name,
        category: parsed.category || item.category,
        mrp: Number(parsed.mrp ?? item.mrp),
        quantity: Number(parsed.quantity ?? item.quantity),
        expiry_date: parsed.expiry_date || item.expiry_date,
        description: parsed.description || item.description,
        verified: true,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Voice update failed");
    } finally {
      setParsingId(null);
    }
  };

  const handlePublishCatalog = async () => {
    if (draftItems.length === 0) return;
    setPublishing(true);
    setError(null);
    try {
      const resp = await fetch("/api/catalog/publish", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items: draftItems.map((i) => ({
            name: i.name,
            category: i.category,
            mrp: i.mrp,
            quantity: i.quantity,
            expiry_date: i.expiry_date,
            image_url: i.image_url,
            description: i.description,
          })),
        }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: "Publish failed" }));
        throw new Error(err.detail || "Publish failed");
      }
      previewUrls.forEach((u) => URL.revokeObjectURL(u));
      setSelectedFiles([]);
      setPreviewUrls([]);
      setDraftItems([]);
      await onCatalogPublished();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Catalog publish failed");
    } finally {
      setPublishing(false);
    }
  };

  const handleAdjustSavedStock = async (skuId: string, nextQty: number) => {
    if (!Number.isFinite(nextQty) || nextQty < 0) return;
    const cleanQty = Math.floor(nextQty);
    setUpdatingSku(skuId);
    try {
      await fetch("/api/inventory/stock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sku_id_or_name: skuId, new_quantity: cleanQty }),
      });
      setStockDrafts((prev) => {
        const next = { ...prev };
        delete next[skuId];
        return next;
      });
      await onStockUpdated();
    } finally {
      setUpdatingSku(null);
    }
  };

  const commitStockDraft = (skuId: string, currentStock: number) => {
    const raw = stockDrafts[skuId];
    if (raw === undefined) return;
    const parsed = Number(raw);
    if (!Number.isFinite(parsed) || parsed < 0 || Math.floor(parsed) === currentStock) {
      setStockDrafts((prev) => {
        const next = { ...prev };
        delete next[skuId];
        return next;
      });
      return;
    }
    void handleAdjustSavedStock(skuId, Math.floor(parsed));
  };

  const verifiedCount = draftItems.filter((i) => i.verified).length;
  const filteredCatalog = catalog.filter(
    (c) =>
      !searchQuery.trim() ||
      c.name.toLowerCase().includes(searchQuery.toLowerCase()) ||
      c.category.toLowerCase().includes(searchQuery.toLowerCase())
  );

  return (
    <div className="space-y-6">
      {/* Add Stock Card */}
      <section className="rounded-2xl border border-amber-500/30 bg-slate-900/75 backdrop-blur-md shadow-xl overflow-hidden">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-amber-500/10 px-5 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/35">
              <Images className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-bold text-white">
                Add Stock via Photos & Voice
              </h2>
              <p className="text-xs text-slate-400">
                Upload shelf photos or snap via camera → Gemini labels products → Speak stock & MRP → Publish
              </p>
            </div>
          </div>
          {draftItems.length > 0 && (
            <span className="rounded-full bg-amber-500/20 px-3 py-1 text-xs font-semibold text-amber-200">
              {verifiedCount}/{draftItems.length} Verified
            </span>
          )}
        </header>

        <div className="p-5 space-y-4">
          {cameraActive ? (
            <div className="space-y-2.5">
              <video
                ref={videoRef}
                autoPlay
                playsInline
                muted
                className="h-56 w-full rounded-xl bg-black object-cover border border-amber-500/40"
              />
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={stopCamera}
                  className="rounded-xl border border-slate-700 px-4 py-2 text-xs text-slate-300 hover:bg-slate-800"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={handleCameraSnap}
                  className="flex-1 inline-flex items-center justify-center gap-2 rounded-xl bg-amber-500 py-2 text-xs font-bold text-slate-950 hover:bg-amber-400"
                >
                  <Camera className="h-4 w-4" />
                  Capture Product Photo
                </button>
              </div>
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <label className="sm:col-span-2 flex cursor-pointer flex-col items-center justify-center gap-1.5 rounded-2xl border-2 border-dashed border-slate-700 bg-slate-950/60 p-5 text-center hover:border-amber-400/60 transition">
                <UploadCloud className="h-7 w-7 text-amber-400" />
                <span className="text-xs font-semibold text-slate-200">
                  {selectedFiles.length > 0
                    ? `${selectedFiles.length} photo(s) queued — click to add more`
                    : "Upload 1 or multiple product photos"}
                </span>
                <span className="text-[11px] text-slate-500">JPEG or PNG</span>
                <input
                  type="file"
                  accept="image/*"
                  multiple
                  className="hidden"
                  onChange={(e) => handleSelectFiles(e.target.files)}
                />
              </label>

              <button
                type="button"
                onClick={startCamera}
                className="flex flex-col items-center justify-center gap-2 rounded-2xl border border-slate-700 bg-slate-950/60 p-5 text-xs font-semibold text-slate-200 hover:border-amber-400/60 hover:bg-slate-900 transition"
              >
                <Camera className="h-7 w-7 text-amber-300" />
                Snap with Camera
              </button>
            </div>
          )}

          {previewUrls.length > 0 && draftItems.length === 0 && (
            <div className="space-y-3">
              <div className="flex gap-2.5 overflow-x-auto pb-1">
                {previewUrls.map((url, idx) => (
                  <img
                    key={url}
                    src={url}
                    alt={`Selected ${idx + 1}`}
                    className="h-16 w-16 shrink-0 rounded-xl object-cover border border-slate-700"
                  />
                ))}
              </div>
              <button
                type="button"
                disabled={classifying}
                onClick={handleClassifyBatch}
                className="w-full inline-flex items-center justify-center gap-2 rounded-xl bg-amber-500 px-4 py-2.5 text-xs font-bold text-slate-950 hover:bg-amber-400 disabled:opacity-50 transition"
              >
                <Sparkles className="h-4 w-4" />
                {classifying
                  ? "Gemini Classifying & Labeling Products..."
                  : `Classify & Label ${selectedFiles.length} Photo(s) with Gemini`}
              </button>
            </div>
          )}

          {/* Scrollable Draft Catalog Cards */}
          {draftItems.length > 0 && (
            <div className="space-y-3">
              <div className="max-h-[52vh] overflow-y-auto space-y-3 pr-1">
                {draftItems.map((item, idx) => (
                  <div
                    key={item.temp_id}
                    className={`rounded-2xl border p-4 space-y-3 transition ${
                      item.verified
                        ? "border-emerald-500/40 bg-emerald-500/5"
                        : "border-slate-800 bg-slate-950/70"
                    }`}
                  >
                    <div className="flex items-start gap-3">
                      {item.preview_url ? (
                        <img
                          src={item.preview_url}
                          alt={item.name}
                          className="h-14 w-14 shrink-0 rounded-xl object-cover border border-slate-700"
                        />
                      ) : (
                        <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-xl bg-slate-800 text-xs font-bold text-slate-400">
                          #{idx + 1}
                        </div>
                      )}

                      <div className="flex-1 min-w-0 grid grid-cols-1 sm:grid-cols-4 gap-2">
                        <div className="sm:col-span-2">
                          <label className="text-[10px] text-slate-400">
                            Product Name (Gemini Label)
                          </label>
                          <input
                            type="text"
                            value={item.name}
                            onChange={(e) =>
                              updateItem(item.temp_id, { name: e.target.value })
                            }
                            className="mt-0.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-semibold text-white"
                          />
                        </div>

                        <div>
                          <label className="text-[10px] text-slate-400">Category</label>
                          <select
                            value={item.category}
                            onChange={(e) =>
                              updateItem(item.temp_id, { category: e.target.value })
                            }
                            className="mt-0.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-slate-200"
                          >
                            {CATEGORY_OPTIONS.map((option) => (
                              <option key={option.value} value={option.value}>
                                {option.label}
                              </option>
                            ))}
                          </select>
                        </div>

                        <div className="flex items-end gap-1.5">
                          <button
                            type="button"
                            onClick={() =>
                              updateItem(item.temp_id, { verified: !item.verified })
                            }
                            className={`flex-1 inline-flex items-center justify-center gap-1 rounded-lg px-2.5 py-1.5 text-xs font-semibold transition ${
                              item.verified
                                ? "bg-emerald-600 text-white"
                                : "border border-slate-700 bg-slate-800 text-slate-300 hover:bg-slate-700"
                            }`}
                          >
                            <CheckCircle2 className="h-3.5 w-3.5" />
                            {item.verified ? "Verified" : "Verify"}
                          </button>
                          <button
                            type="button"
                            onClick={() => removeItem(item.temp_id)}
                            title="Remove"
                            className="rounded-lg border border-slate-800 p-1.5 text-slate-400 hover:border-rose-500/40 hover:text-rose-300"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 text-xs">
                      <div>
                        <label className="text-[10px] text-slate-400">Stock Qty</label>
                        <input
                          type="number"
                          min={1}
                          value={item.quantity}
                          onChange={(e) =>
                            updateItem(item.temp_id, { quantity: Number(e.target.value) })
                          }
                          className="mt-0.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-100"
                        />
                      </div>
                      <div>
                        <label className="text-[10px] text-slate-400">MRP (₹)</label>
                        <input
                          type="number"
                          min={1}
                          value={item.mrp}
                          onChange={(e) =>
                            updateItem(item.temp_id, { mrp: Number(e.target.value) })
                          }
                          className="mt-0.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-100"
                        />
                      </div>
                      <div>
                        <label className="text-[10px] text-slate-400">Expiry Date</label>
                        <input
                          type="date"
                          value={item.expiry_date}
                          onChange={(e) =>
                            updateItem(item.temp_id, { expiry_date: e.target.value })
                          }
                          className="mt-0.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-100"
                        />
                      </div>
                      <div>
                        <label className="text-[10px] text-slate-400">Description</label>
                        <input
                          type="text"
                          value={item.description}
                          onChange={(e) =>
                            updateItem(item.temp_id, { description: e.target.value })
                          }
                          className="mt-0.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-100"
                        />
                      </div>
                    </div>

                    <div className="flex flex-col sm:flex-row gap-2">
                      <button
                        type="button"
                        disabled={transcribingId === item.temp_id}
                        onClick={() =>
                          activeVoiceId === item.temp_id
                            ? stopVoice()
                            : void startItemVoice(item.temp_id)
                        }
                        className={`inline-flex items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                          activeVoiceId === item.temp_id
                            ? "bg-rose-600 text-white animate-pulse"
                            : "border border-amber-500/40 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20"
                        } disabled:opacity-50`}
                      >
                        {activeVoiceId === item.temp_id ? (
                          <>
                            <MicOff className="h-3.5 w-3.5" /> Stop & Transcribe
                          </>
                        ) : transcribingId === item.temp_id ? (
                          <>
                            <Mic className="h-3.5 w-3.5 animate-spin" /> Transcribing...
                          </>
                        ) : (
                          <>
                            <Mic className="h-3.5 w-3.5" /> Speak Stock & Price
                          </>
                        )}
                      </button>

                      <input
                        type="text"
                        value={item.voice_transcript}
                        onChange={(e) =>
                          updateItem(item.temp_id, { voice_transcript: e.target.value })
                        }
                        placeholder="Spoken Kannada / Hindi / English stock & MRP..."
                        className="flex-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
                      />

                      <button
                        type="button"
                        disabled={parsingId === item.temp_id}
                        onClick={() => handleApplyVoiceDetails(item)}
                        className="rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
                      >
                        {parsingId === item.temp_id ? "Applying..." : "Apply Voice"}
                      </button>
                    </div>
                  </div>
                ))}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800 pt-4">
                <span className="text-xs text-slate-400">
                  Verified <strong>{verifiedCount}</strong> of{" "}
                  <strong>{draftItems.length}</strong> items
                </span>
                <button
                  type="button"
                  disabled={publishing}
                  onClick={handlePublishCatalog}
                  className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-5 py-2.5 text-xs font-bold text-white hover:bg-emerald-500 disabled:opacity-50 transition"
                >
                  <PackagePlus className="h-4 w-4" />
                  {publishing
                    ? "Publishing Catalog..."
                    : "Save & Publish to Store Catalog →"}
                </button>
              </div>
            </div>
          )}

          {error && (
            <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">
              {error}
            </div>
          )}
        </div>
      </section>

      {/* Saved Store Catalog (Live Reference for Counter Billing) */}
      <section className="rounded-2xl border border-slate-800 bg-slate-900/75 backdrop-blur-md shadow-xl overflow-hidden">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <Package className="h-4 w-4 text-emerald-400" />
            <h3 className="text-sm font-bold text-white">
              Saved Store Catalog ({catalog.length} Products)
            </h3>
          </div>
          <div className="relative w-full sm:w-64">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Filter saved products..."
              className="w-full rounded-lg border border-slate-700 bg-slate-950 pl-8 pr-3 py-1.5 text-xs text-slate-200 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
            />
          </div>
        </header>

        <div className="max-h-72 overflow-y-auto divide-y divide-slate-800/80">
          {filteredCatalog.length === 0 ? (
            <p className="p-6 text-center text-xs text-slate-500">
              No saved products match your filter. Upload photos above to stock your store.
            </p>
          ) : (
            filteredCatalog.map((item) => (
              <div
                key={item.sku_id}
                className="flex flex-wrap items-center justify-between gap-3 px-5 py-2.5 text-xs hover:bg-slate-800/30"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-slate-100">{item.name}</span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
                      {categoryLabel(item.category)}
                    </span>
                  </div>
                  <p className="text-[11px] text-slate-500">
                    MRP ₹{item.mrp.toFixed(0)} • Exp: {item.expiry_date || "—"}
                  </p>
                </div>

                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    disabled={updatingSku === item.sku_id || item.available_stock <= 0}
                    onClick={() =>
                      void handleAdjustSavedStock(item.sku_id, item.available_stock - 1)
                    }
                    className="h-7 w-7 rounded-md border border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                  >
                    −
                  </button>
                  <input
                    type="number"
                    min={0}
                    aria-label={`Stock quantity for ${item.name}`}
                    disabled={updatingSku === item.sku_id}
                    value={
                      stockDrafts[item.sku_id] !== undefined
                        ? stockDrafts[item.sku_id]
                        : String(item.available_stock)
                    }
                    onChange={(e) =>
                      setStockDrafts((prev) => ({
                        ...prev,
                        [item.sku_id]: e.target.value,
                      }))
                    }
                    onBlur={() => commitStockDraft(item.sku_id, item.available_stock)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.currentTarget.blur();
                      } else if (e.key === "Escape") {
                        setStockDrafts((prev) => {
                          const next = { ...prev };
                          delete next[item.sku_id];
                          return next;
                        });
                      }
                    }}
                    className={`w-16 rounded-md border bg-slate-950 px-2 py-1 text-center text-xs font-semibold focus:outline-none focus:ring-1 ${
                      item.available_stock <= 0
                        ? "border-rose-500/50 text-rose-300 focus:border-rose-400 focus:ring-rose-500/40"
                        : item.available_stock <= 5
                        ? "border-amber-500/40 text-amber-300 focus:border-amber-400 focus:ring-amber-500/40"
                        : "border-slate-700 text-emerald-300 focus:border-emerald-500 focus:ring-emerald-500/40"
                    }`}
                  />
                  <button
                    type="button"
                    disabled={updatingSku === item.sku_id}
                    onClick={() =>
                      void handleAdjustSavedStock(item.sku_id, item.available_stock + 1)
                    }
                    className="h-7 w-7 rounded-md border border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                  >
                    +
                  </button>
                  {stockDrafts[item.sku_id] !== undefined &&
                    Number(stockDrafts[item.sku_id]) !== item.available_stock && (
                      <button
                        type="button"
                        disabled={updatingSku === item.sku_id}
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => commitStockDraft(item.sku_id, item.available_stock)}
                        className="rounded-md bg-emerald-600 px-2 py-1 text-[10px] font-bold text-white hover:bg-emerald-500"
                      >
                        Save
                      </button>
                    )}
                </div>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
