import {
  ArrowRight,
  Images,
  MessageCircle,
  Mic,
  Radar,
  RotateCcw,
  ShieldCheck,
  ShieldX,
  Sparkles,
  X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { BulkStockingFlow } from "./components/BulkStockingFlow";
import { CounterPanel } from "./components/CounterPanel";
import { ExpiryRadarPanel } from "./components/ExpiryRadarPanel";
import { WhatsAppFeed } from "./components/WhatsAppFeed";
import { useLiveAudio } from "./hooks/useLiveAudio";
import type {
  AuditLogEntry,
  CartState,
  CatalogItem,
  ExpiryAlert,
  GeneratedBill,
  StockRecommendation,
  WhatsAppMessage,
} from "./types";

type ActiveView = "home" | "stocking" | "counter" | "expiry" | "whatsapp";

function maskPhoneInText(text: string): string {
  // Mask subscriber digits of phone numbers: +919845000001 -> +91••••••0001
  return text.replace(/\+\d{10,15}\b/g, (phone) => {
    if (phone.length <= 7) return phone;
    return `${phone.slice(0, 3)}${"•".repeat(phone.length - 7)}${phone.slice(-4)}`;
  });
}

function payloadCustomerPhone(
  payload: Record<string, unknown> | undefined
): string {
  const raw = payload?.customer_phone;
  return typeof raw === "string" ? raw.trim() : "";
}

function maskPiiValue(value: unknown): unknown {
  if (typeof value === "string") return maskPhoneInText(value);
  if (Array.isArray(value)) return value.map(maskPiiValue);
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>).map(([key, nested]) => [
        key,
        maskPiiValue(nested),
      ])
    );
  }
  return value;
}

export default function App() {
  const [activeView, setActiveView] = useState<ActiveView>("home");
  const [cart, setCart] = useState<CartState>({
    session_id: "default",
    items: [],
    total_amount: 0,
  });
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [alerts, setAlerts] = useState<ExpiryAlert[]>([]);
  const [recommendations, setRecommendations] = useState<StockRecommendation[]>([]);
  const [activeCustomerPhone, setActiveCustomerPhone] = useState("+919845000001");
  const [messages, setMessages] = useState<WhatsAppMessage[]>([]);
  const [simulatorMode, setSimulatorMode] = useState<boolean>(true);
  const [auditLogs, setAuditLogs] = useState<AuditLogEntry[]>([]);
  const [latestBill, setLatestBill] = useState<GeneratedBill | null>(null);
  const [auditOpen, setAuditOpen] = useState(false);
  const [resettingDemo, setResettingDemo] = useState(false);
  const refreshTimerRef = useRef<number | null>(null);

  const fetchRecommendations = useCallback(async (phone: string) => {
    const resp = await fetch(
      `/api/recommendations?session_id=default&customer_phone=${encodeURIComponent(phone)}`
    );
    if (resp.ok) {
      const data = await resp.json();
      setRecommendations(data.recommendations ?? []);
    }
  }, []);

  const refreshAll = useCallback(async () => {
    const [invRes, expRes, recRes, cartRes, waRes, auditRes] = await Promise.all([
      fetch("/api/inventory").then((r) => r.json()),
      fetch("/api/expiry/scan").then((r) => r.json()),
      fetch(
        `/api/recommendations?session_id=default&customer_phone=${encodeURIComponent(activeCustomerPhone)}`
      ).then((r) => r.json()),
      fetch("/api/cart?session_id=default").then((r) => r.json()),
      fetch("/api/whatsapp/feed").then((r) => r.json()),
      fetch("/api/audit-logs").then((r) => r.json()),
    ]);
    setCatalog(invRes.catalog ?? []);
    setAlerts(expRes.alerts ?? []);
    setRecommendations(recRes.recommendations ?? []);
    setCart(cartRes);
    setMessages(waRes.messages ?? []);
    setSimulatorMode(Boolean(waRes.simulator_mode));
    setAuditLogs(auditRes.logs ?? []);
  }, [activeCustomerPhone]);

  const scheduleRefreshAll = useCallback(() => {
    if (refreshTimerRef.current !== null) {
      window.clearTimeout(refreshTimerRef.current);
    }
    refreshTimerRef.current = window.setTimeout(() => {
      refreshTimerRef.current = null;
      void refreshAll();
    }, 180);
  }, [refreshAll]);

  const handleRealtimeEvent = useCallback(
    (event: Record<string, unknown>) => {
      if (event.type === "bill_generated" && event.order) {
        const ord = event.order as Record<string, unknown>;
        setLatestBill({
          order_id: String(ord.order_id || ""),
          bill_code: String(ord.bill_code || String(ord.order_id || "").slice(-6).toUpperCase()),
          customer_name: String(ord.customer_name || "Customer"),
          customer_phone: String(ord.customer_phone || ""),
          total_amount: Number(ord.total_amount ?? 0),
          receipt_text: String(event.receipt_text || ord.receipt_text || ""),
          whatsapp_share_url: String(
            event.whatsapp_share_url || ord.whatsapp_share_url || ""
          ),
        });
      }
      if (event.type === "expiry_alert" && Array.isArray(event.alerts)) {
        setAlerts(event.alerts as ExpiryAlert[]);
      }
      if (event.type === "recommendations_updated" && Array.isArray(event.recommendations)) {
        setRecommendations(event.recommendations as StockRecommendation[]);
      }
      if (
        event.type === "inventory_updated" ||
        event.type === "whatsapp_sent" ||
        event.type === "whatsapp_inbound" ||
        event.type === "clearance_sent" ||
        event.type === "bill_generated"
      ) {
        scheduleRefreshAll();
      }
    },
    [scheduleRefreshAll]
  );

  const live = useLiveAudio({
    sessionId: "default",
    onCartUpdated: (nextCart) => {
      setCart(nextCart);
      void fetchRecommendations(activeCustomerPhone);
    },
    onEvent: handleRealtimeEvent,
  });

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  useEffect(() => {
    if (!live.policyAlert) return;
    const t = window.setTimeout(() => live.setPolicyAlert(null), 4000);
    return () => window.clearTimeout(t);
  }, [live.policyAlert, live.setPolicyAlert]);

  const switchView = useCallback(
    (nextView: ActiveView) => {
      setActiveView(nextView);
      live.setPolicyAlert(null);
      window.scrollTo({ top: 0, behavior: "smooth" });
    },
    [live]
  );

  const handleAddSavedItem = async (
    skuId: string,
    qty: number,
    agreedPrice: number
  ) => {
    setLatestBill(null);
    const resp = await fetch("/api/cart/items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sku_id_or_name: skuId,
        qty,
        agreed_price: agreedPrice,
        session_id: "default",
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: "Could not add item" }));
      live.setPolicyAlert(err.detail || "Could not add item");
      return;
    }
    setCart(await resp.json());
    await fetchRecommendations(activeCustomerPhone);
  };

  const handleAddRecommendationToCart = async (
    rec: StockRecommendation,
    switchToCounter = false
  ) => {
    await handleAddSavedItem(rec.sku_id, 1, rec.recommended_price);
    if (switchToCounter) {
      switchView("counter");
    }
  };

  const handleRemoveCartItem = async (skuId: string) => {
    const resp = await fetch(
      `/api/cart/items/${encodeURIComponent(skuId)}?session_id=default`,
      { method: "DELETE" }
    );
    if (resp.ok) {
      setCart(await resp.json());
      await fetchRecommendations(activeCustomerPhone);
    }
  };

  const handleApplyCartDiscount = async (params: {
    discountAmount?: number;
    negotiatedTotal?: number;
  }) => {
    const resp = await fetch("/api/cart/discount", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: "default",
        discount_amount: params.discountAmount,
        negotiated_total: params.negotiatedTotal,
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: "Discount blocked by policy" }));
      live.setPolicyAlert(err.detail || "Discount blocked by policy");
      return;
    }
    setCart(await resp.json());
  };

  const handleVoiceCorrectCart = async (transcript: string) => {
    const resp = await fetch("/api/cart/voice-correct", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ transcript, session_id: "default" }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: "Voice correction blocked" }));
      live.setPolicyAlert(err.detail || "Voice correction blocked");
      return { changes: [], warnings: [err.detail || "Blocked"] };
    }
    const data = await resp.json();
    setCart(data.cart);
    if (data.inventory_updated) {
      await refreshAll();
    }
    return {
      changes: (data.changes as string[]) || [],
      warnings: (data.warnings as string[]) || [],
    };
  };

  const handleFinalizeVerifiedBill = async (
    customerPhone: string,
    customerName: string
  ): Promise<GeneratedBill | null> => {
    const resp = await fetch("/api/cart/finalize", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        customer_phone: customerPhone,
        customer_name: customerName,
        session_id: "default",
        verified_by_retailer: true,
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: "Billing failed" }));
      live.setPolicyAlert(err.detail || "Billing failed");
      return null;
    }
    const data = await resp.json();
    const bill: GeneratedBill = {
      order_id: data.order.order_id,
      bill_code: data.order.bill_code || data.order.order_id.slice(-6).toUpperCase(),
      customer_name: customerName,
      customer_phone: customerPhone,
      total_amount: data.order.total_amount,
      receipt_text: data.receipt_text,
      whatsapp_share_url: data.whatsapp_share_url,
    };
    setLatestBill(bill);
    await refreshAll();
    return bill;
  };

  const handleScanExpiry = async () => {
    await fetch("/api/expiry/scan", { method: "POST" });
    await refreshAll();
  };

  const handleApproveCampaign = async (batchId: string, discountPct: number) => {
    const resp = await fetch("/api/clearance/approve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        batch_id: batchId,
        discount_pct: discountPct,
        approved_by_voice: true,
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: "Blocked by policy" }));
      live.setPolicyAlert(err.detail || "Blocked by Policy Gateway");
      await refreshAll();
      return;
    }
    await refreshAll();
  };

  const handleToggleWhatsAppMode = async (nextSimulator: boolean) => {
    const resp = await fetch("/api/config/whatsapp-mode", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ simulator_mode: nextSimulator }),
    });
    if (resp.ok) {
      const data = await resp.json();
      setSimulatorMode(Boolean(data.effective_simulator_mode));
    }
  };

  const handleSimulateInboundReply = async (text: string) => {
    const resp = await fetch("/webhook/whatsapp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        from_phone: "+919845000001",
        customer_name: "Ravi Kumar",
        text,
        is_voice_note: true,
      }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      live.setPolicyAlert(data.reason || "Inbound message blocked by Model Armor");
    }
    await refreshAll();
  };

  const handleVoiceApproveClearance = async (
    transcript: string,
    batchId?: string
  ): Promise<{ ok: boolean; message: string }> => {
    const resp = await fetch("/api/clearance/voice-approve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        transcript,
        ...(batchId ? { batch_id: batchId } : {}),
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: "Blocked" }));
      const message = String(err.detail || "Blocked");
      live.setPolicyAlert(message);
      await refreshAll();
      return { ok: false, message };
    }

    const data = await resp.json().catch(() => ({}));
    await refreshAll();
    const parsed = data.parsed as { discount_pct?: number } | undefined;
    const discountLabel =
      typeof parsed?.discount_pct === "number"
        ? ` at ${parsed.discount_pct}% off`
        : "";
    const message =
      data.status === "approved"
        ? `Clearance approved${discountLabel} — WhatsApp broadcast sent.`
        : data.status === "not_approved"
          ? "Not approved — no clearance message was sent."
          : "Clearance request processed.";
    return { ok: true, message };
  };

  const handleSendVoiceNoteReply = async (blob: Blob) => {
    try {
      const form = new FormData();
      form.append(
        "audio",
        blob,
        blob.type.includes("mp4") ? "voice-note.mp4" : "voice-note.webm"
      );
      form.append("from_phone", activeCustomerPhone);
      form.append("customer_name", "Ravi Kumar");
      const resp = await fetch("/webhook/whatsapp/voice-note", {
        method: "POST",
        body: form,
      });
      if (!resp.ok) {
        const err = await resp
          .json()
          .catch(() => ({ detail: "Voice note blocked" }));
        live.setPolicyAlert(err.detail || err.reason || "Voice note blocked");
      }
    } catch (err) {
      live.setPolicyAlert(
        err instanceof Error ? err.message : "Voice note reply failed"
      );
    } finally {
      await refreshAll();
    }
  };

  const handleResetDemo = async () => {
    if (resettingDemo) return;
    setResettingDemo(true);
    try {
      const resp = await fetch("/api/demo/reset?session_id=default", { method: "POST" });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: "Reset rate-limited; try again shortly." }));
        live.setPolicyAlert(err.detail || "Reset failed");
        return;
      }
      setLatestBill(null);
      live.setStockAlert(null);
      live.setPriceLookup(null);
      live.setPolicyAlert(null);
      await refreshAll();
    } finally {
      setResettingDemo(false);
    }
  };

  const navItems: { id: ActiveView; label: string; badge?: string }[] = [
    { id: "stocking", label: "1. Stock Catalog", badge: String(catalog.length) },
    {
      id: "counter",
      label: "2. Counter Billing",
      badge: cart.items.length > 0 ? `₹${cart.total_amount.toFixed(0)}` : undefined,
    },
    { id: "expiry", label: "3. Expiry & Old Stock", badge: String(recommendations.length || alerts.length) },
    { id: "whatsapp", label: "4. WhatsApp", badge: String(messages.length) },
  ];

  return (
    <div className="min-h-screen text-slate-100 flex flex-col">
      {/* Single Clean Top Bar */}
      <header className="md:sticky md:top-0 z-30 border-b border-slate-800/80 bg-slate-950/85 backdrop-blur-xl">
        <div className="mx-auto flex max-w-7xl flex-wrap md:flex-nowrap items-center justify-between gap-3 px-4 py-3">
          <button
            type="button"
            onClick={() => switchView("home")}
            className="flex items-center gap-2.5 text-left group"
          >
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-blue-500 via-purple-500 to-emerald-500 text-white shadow-lg shadow-blue-500/20 group-hover:scale-105 transition-transform">
              <Sparkles className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-sm font-bold tracking-tight text-white">
                  DukaanVaani AI
                </h1>
                {live.micActive && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/20 px-2 py-0.5 text-[10px] font-semibold text-rose-300 ring-1 ring-rose-500/40">
                    <span className="h-1.5 w-1.5 rounded-full bg-rose-400 animate-pulse" />
                    LIVE
                  </span>
                )}
              </div>
              <p className="text-[10px] text-slate-400">
                Ambient Store Co-Pilot • {live.activeModel}
              </p>
            </div>
          </button>

          {/* Unified Navigation Pills (shown when inside any workflow) */}
          {activeView !== "home" && (
            <nav className="flex flex-wrap md:flex-nowrap items-center gap-1 overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/80 p-1">
              {navItems.map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => switchView(tab.id)}
                  className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 py-1 text-xs font-semibold transition ${
                    activeView === tab.id
                      ? "bg-slate-100 text-slate-950 shadow-sm"
                      : "text-slate-400 hover:text-white"
                  }`}
                >
                  <span>{tab.label}</span>
                  {tab.badge && (
                    <span
                      className={`rounded-full px-1.5 py-0.2 text-[10px] ${
                        activeView === tab.id
                          ? "bg-slate-900/15 text-slate-900"
                          : "bg-slate-800 text-slate-300"
                      }`}
                    >
                      {tab.badge}
                    </span>
                  )}
                </button>
              ))}
            </nav>
          )}

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={resettingDemo}
              onClick={() => void handleResetDemo()}
              title="Reset catalog, cart, WhatsApp feed, and audit logs to a fresh demo state"
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-semibold text-slate-300 hover:border-amber-500/40 hover:text-amber-200 disabled:opacity-50 transition"
            >
              <RotateCcw className={`h-3.5 w-3.5 ${resettingDemo ? "animate-spin" : ""}`} />
              {resettingDemo ? "Resetting..." : "Reset Demo"}
            </button>

            <button
              type="button"
              onClick={() => setAuditOpen(true)}
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-3 py-1.5 text-xs font-semibold text-emerald-300 hover:bg-emerald-500/20 transition"
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              Audit ({auditLogs.length})
            </button>
          </div>
        </div>
      </header>

      {/* Policy / Catalog Alert Toast */}
      {live.policyAlert && (
        <div className="fixed bottom-4 right-4 z-50 max-w-md">
          <div className="flex items-center justify-between gap-3 rounded-xl border border-rose-500/40 bg-rose-950/95 px-4 py-2.5 text-xs text-rose-200 shadow-2xl backdrop-blur-md">
            <div className="flex items-center gap-2">
              <ShieldX className="h-4 w-4 text-rose-400 shrink-0" />
              <span>{live.policyAlert}</span>
            </div>
            <button
              type="button"
              onClick={() => live.setPolicyAlert(null)}
              className="shrink-0 rounded p-1 hover:bg-rose-500/20"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* HOME LAUNCHER: 4 Clean Connected Workflow Cards */}
      {activeView === "home" ? (
        <main className="mx-auto flex-1 w-full max-w-5xl px-4 py-10 flex flex-col justify-center">
          <div className="text-center max-w-xl mx-auto mb-9">
            <h2 className="text-2xl sm:text-4xl font-bold tracking-tight text-white">
              Store Co-Pilot
            </h2>
            <p className="mt-2 text-sm text-slate-400">
              Stock your catalog once, match counter voice conversations strictly against saved inventory, verify by voice, and share bills on WhatsApp.
            </p>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <button
              type="button"
              onClick={() => switchView("stocking")}
              className="group flex flex-col justify-between rounded-2xl border border-amber-500/30 bg-slate-900/75 backdrop-blur-md p-6 text-left shadow-xl hover:-translate-y-0.5 hover:border-amber-400/70 transition-all"
            >
              <div>
                <div className="flex items-center justify-between mb-4">
                  <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30">
                    <Images className="h-5 w-5" />
                  </div>
                  <span className="rounded-full bg-amber-500/15 px-2.5 py-1 text-[11px] font-semibold text-amber-300">
                    {catalog.length} Saved SKUs
                  </span>
                </div>
                <h3 className="text-base font-bold text-white group-hover:text-amber-200">
                  1. Stock Catalog & Photo Intake
                </h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
                  Upload or snap shelf photos → Gemini labels products → Speak stock & MRP → Publish & manage saved inventory.
                </p>
              </div>
              <div className="mt-5 flex items-center justify-between border-t border-slate-800/80 pt-3.5 text-xs font-semibold text-amber-300">
                <span>Open Stock Catalog</span>
                <ArrowRight className="h-4 w-4 group-hover:translate-x-1 transition-transform" />
              </div>
            </button>

            <button
              type="button"
              onClick={() => switchView("counter")}
              className="group flex flex-col justify-between rounded-2xl border border-blue-500/30 bg-slate-900/75 backdrop-blur-md p-6 text-left shadow-xl hover:-translate-y-0.5 hover:border-blue-400/70 transition-all"
            >
              <div>
                <div className="flex items-center justify-between mb-4">
                  <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-blue-500/15 text-blue-400 ring-1 ring-blue-500/30">
                    <Mic className="h-5 w-5" />
                  </div>
                  <span className="rounded-full bg-blue-500/15 px-2.5 py-1 text-[11px] font-semibold text-blue-300">
                    {live.micActive ? "Mic Live" : `Cart ₹${cart.total_amount.toFixed(0)}`}
                  </span>
                </div>
                <h3 className="text-base font-bold text-white group-hover:text-blue-300">
                  2. Counter Billing & Verification
                </h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
                  Ambient Kannada/Hindi-English listening matched strictly to saved stock, voice correction before billing, and shareable WhatsApp receipts.
                </p>
              </div>
              <div className="mt-5 flex items-center justify-between border-t border-slate-800/80 pt-3.5 text-xs font-semibold text-blue-400">
                <span>Enter Counter Billing</span>
                <ArrowRight className="h-4 w-4 group-hover:translate-x-1 transition-transform" />
              </div>
            </button>

            <button
              type="button"
              onClick={() => switchView("expiry")}
              className="group flex flex-col justify-between rounded-2xl border border-purple-500/30 bg-slate-900/75 backdrop-blur-md p-6 text-left shadow-xl hover:-translate-y-0.5 hover:border-purple-400/70 transition-all"
            >
              <div>
                <div className="flex items-center justify-between mb-4">
                  <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-purple-500/15 text-purple-400 ring-1 ring-purple-500/30">
                    <Radar className="h-5 w-5" />
                  </div>
                  <span className="rounded-full bg-purple-500/15 px-2.5 py-1 text-[11px] font-semibold text-purple-300">
                    {recommendations.length || alerts.length} Stock Recommendations
                  </span>
                </div>
                <h3 className="text-base font-bold text-white group-hover:text-purple-300">
                  3. Expiry & Old-Stock Radar
                </h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
                  Monitors expiring & slow-moving stock in Firestore, recommends counter upsells, and launches ≤25% WhatsApp clearance offers.
                </p>
              </div>
              <div className="mt-5 flex items-center justify-between border-t border-slate-800/80 pt-3.5 text-xs font-semibold text-purple-400">
                <span>Open Expiry Radar</span>
                <ArrowRight className="h-4 w-4 group-hover:translate-x-1 transition-transform" />
              </div>
            </button>

            <button
              type="button"
              onClick={() => switchView("whatsapp")}
              className="group flex flex-col justify-between rounded-2xl border border-emerald-500/30 bg-slate-900/75 backdrop-blur-md p-6 text-left shadow-xl hover:-translate-y-0.5 hover:border-emerald-400/70 transition-all"
            >
              <div>
                <div className="flex items-center justify-between mb-4">
                  <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-400 ring-1 ring-emerald-500/30">
                    <MessageCircle className="h-5 w-5" />
                  </div>
                  <span className="rounded-full bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300">
                    {messages.length} Messages • {simulatorMode ? "Sim" : "Live"}
                  </span>
                </div>
                <h3 className="text-base font-bold text-white group-hover:text-emerald-300">
                  4. WhatsApp Bills & Replies
                </h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
                  Share dispatched receipts via WhatsApp, review regional clearance broadcasts, and log customer voice-note reservations.
                </p>
              </div>
              <div className="mt-5 flex items-center justify-between border-t border-slate-800/80 pt-3.5 text-xs font-semibold text-emerald-400">
                <span>Open WhatsApp Feed</span>
                <ArrowRight className="h-4 w-4 group-hover:translate-x-1 transition-transform" />
              </div>
            </button>
          </div>
        </main>
      ) : (
        <main className="mx-auto flex-1 w-full max-w-6xl px-4 py-6">
          {activeView === "stocking" && (
            <BulkStockingFlow
              catalog={catalog}
              onCatalogPublished={async () => {
                await refreshAll();
                switchView("counter");
              }}
              onStockUpdated={refreshAll}
            />
          )}

          {activeView === "counter" && (
            <CounterPanel
              micActive={live.micActive}
              micLevel={live.micLevel}
              wsStatus={live.wsStatus}
              remainingSeconds={live.remainingSeconds}
              transcripts={live.transcripts}
              stockAlert={live.stockAlert}
              onDismissStockAlert={() => live.setStockAlert(null)}
              copilotMessages={live.copilotMessages}
              priceLookup={live.priceLookup}
              onDismissPriceLookup={() => live.setPriceLookup(null)}
              cart={cart}
              catalog={catalog}
              recommendations={recommendations}
              customerPhone={activeCustomerPhone}
              onCustomerPhoneChange={setActiveCustomerPhone}
              latestBill={latestBill}
              onStartMic={live.startMic}
              onStopMic={live.stopMic}
              onAddSavedItem={handleAddSavedItem}
              onAddRecommendation={(rec) => handleAddRecommendationToCart(rec, false)}
              onRemoveCartItem={handleRemoveCartItem}
              onApplyDiscount={handleApplyCartDiscount}
              onVoiceCorrectCart={handleVoiceCorrectCart}
              onFinalizeVerifiedBill={handleFinalizeVerifiedBill}
              onClearBill={() => setLatestBill(null)}
            />
          )}

          {activeView === "expiry" && (
            <div className="mx-auto max-w-3xl">
              <ExpiryRadarPanel
                recommendations={recommendations}
                inventoryCount={catalog.length}
                onScanExpiry={handleScanExpiry}
                onPushToCounter={(rec) => handleAddRecommendationToCart(rec, true)}
                onApproveCampaign={handleApproveCampaign}
                onVoiceApproveClearance={handleVoiceApproveClearance}
              />
            </div>
          )}

          {activeView === "whatsapp" && (
            <div className="mx-auto max-w-3xl">
              <WhatsAppFeed
                messages={messages}
                simulatorMode={simulatorMode}
                onToggleMode={handleToggleWhatsAppMode}
                onSimulateInboundReply={handleSimulateInboundReply}
                onSendVoiceNoteReply={handleSendVoiceNoteReply}
              />
            </div>
          )}
        </main>
      )}

      {/* Governance Audit Modal */}
      {auditOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm">
          <div className="w-full max-w-2xl rounded-2xl border border-slate-700 bg-slate-900 p-5 shadow-2xl">
            <div className="mb-3 flex items-center justify-between">
              <h3 className="text-sm font-semibold text-emerald-300">
                Policy Gateway & Model Armor Audit Trail
              </h3>
              <button
                type="button"
                onClick={() => setAuditOpen(false)}
                className="rounded-lg p-1 text-slate-400 hover:bg-slate-800"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="max-h-96 overflow-y-auto space-y-2">
              {auditLogs.map((log) => {
                const customerPhone = payloadCustomerPhone(log.payload);
                return (
                  <div
                    key={log.log_id}
                    className="rounded-xl border border-slate-800 bg-slate-950 p-3 text-xs"
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-200">
                        {log.agent_name} → {log.action}
                      </span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${
                          log.policy_status === "BLOCKED"
                            ? "bg-rose-500/20 text-rose-300"
                            : "bg-emerald-500/20 text-emerald-300"
                        }`}
                      >
                        {log.policy_status}
                      </span>
                    </div>
                    {customerPhone && (
                      <span className="mt-1 inline-flex items-center rounded-full bg-slate-800 px-2 py-0.5 text-[10px] font-medium text-slate-300">
                        Customer: {maskPhoneInText(customerPhone)}
                      </span>
                    )}
                    {log.reason && (
                      <p className="mt-1 text-[11px] text-slate-400">
                        {maskPhoneInText(log.reason)}
                      </p>
                    )}
                    {log.payload && Object.keys(log.payload).length > 0 && (
                      <pre className="mt-1.5 overflow-x-auto whitespace-pre-wrap break-all rounded-lg bg-slate-900/70 p-2 text-[10px] leading-relaxed text-slate-500">
                        {JSON.stringify(maskPiiValue(log.payload), null, 2)}
                      </pre>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
