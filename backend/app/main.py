"""FastAPI application: /ws/live, /ws/events, /webhook/whatsapp, REST APIs, and static SPA."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agents.orchestrator import (
    analyze_product_photo,
    apply_voice_cart_correction,
    classify_product_photo,
    extract_intake_from_multimodal,
    extract_voice_patch,
    parse_clearance_voice_approval,
    parse_whatsapp_reply_intent,
    run_adk_live_session,
    synthesize_human_speech,
    transcribe_audio_bytes,
)
from app.config import get_settings
from app.db.firestore_client import get_db
from app.db.seed_data import seed_database
from app.db.storage_client import upload_product_photo
from app.guardrails.model_armor import ModelArmorGuard
from app.guardrails.policy_gateway import PolicyGateway, PolicyViolationError
from app.guardrails.rate_limiter import get_rate_limiter
from app.integrations.whatsapp import WhatsAppClient
from app.tools.billing_tools import (
    InsufficientStockError,
    ProductNotInCatalogError,
    apply_cart_discount,
    build_copilot_cart_hint,
    build_stock_alert_event,
    clear_cart,
    finalize_bill_and_send_whatsapp,
    get_cart,
    remove_cart_item,
    upsert_cart_item,
)
from app.tools.clearance_tools import reserve_stock, send_whatsapp_clearance_offer
from app.tools.inventory_tools import (
    get_catalog_summary,
    get_expiring_batches,
    get_stock_recommendations,
    search_inventory,
    update_sku_stock,
    upsert_sku_batch,
)


FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class EventHub:
    """Broadcasts real-time state updates to all connected dashboard WebSockets."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._connections.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(ws)

    async def broadcast(self, event: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._connections)
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(event)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._connections.discard(ws)


hub = EventHub()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db = get_db()
    if db.use_mock:
        seed_database(db, force=False)
    yield


app = FastAPI(
    title="DukaanVaani AI",
    description="Ambient retail voice co-pilot powered by Google ADK, Gemini Live API, Firestore, and Model Armor.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

AI_RATE_LIMITED_PATHS: set[str] = {
    "/api/voice/tts",
    "/api/voice/transcribe",
    "/api/catalog/classify-batch",
    "/api/catalog/parse-item-voice",
    "/api/inventory/intake",
    "/api/inventory/intake/analyze-photo",
    "/api/inventory/intake/parse-voice",
    "/api/cart/voice-correct",
    "/api/clearance/voice-approve",
    "/webhook/whatsapp/voice-note",
}


def _extract_client_ip(headers: Any, fallback_host: str | None) -> str:
    forwarded = headers.get("x-forwarded-for", "") if headers else ""
    if forwarded:
        return forwarded.split(",")[0].strip()
    return fallback_host or "unknown"


async def _read_bounded_upload(
    upload: UploadFile,
    *,
    allowed_prefixes: tuple[str, ...],
) -> tuple[bytes, str]:
    """Read an UploadFile with strict MIME-type and byte-size caps to prevent OOM/GCS abuse."""
    settings = get_settings()
    mime = (upload.content_type or "").split(";")[0].strip().lower()
    if mime and not any(mime.startswith(prefix) for prefix in allowed_prefixes):
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported media type '{mime}'. Allowed: {', '.join(allowed_prefixes)}.",
        )
    data = await upload.read(settings.MAX_UPLOAD_BYTES + 1)
    if len(data) > settings.MAX_UPLOAD_BYTES:
        mb = settings.MAX_UPLOAD_BYTES / (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"Uploaded file exceeds maximum allowed size ({mb:.0f} MB).",
        )
    return data, mime


@app.middleware("http")
async def security_and_rate_limit_middleware(request: Request, call_next):
    """Apply per-IP rate limits, daily AI budget circuit breaker, and security headers."""
    settings = get_settings()
    path = request.url.path

    if settings.RATE_LIMIT_ENABLED and path.startswith(("/api/", "/webhook/")):
        limiter = get_rate_limiter()
        client_ip = _extract_client_ip(
            request.headers,
            request.client.host if request.client else None,
        )
        # Strict rate limit on destructive /api/seed and /api/demo/reset calls
        if path in ("/api/seed", "/api/demo/reset") and request.method == "POST":
            res = limiter.check_ip(client_ip, "seed", limit=3, window_seconds=60)
            if not res.allowed:
                return JSONResponse(
                    {"detail": res.reason},
                    status_code=429,
                    headers={"Retry-After": str(res.retry_after_seconds)},
                )
        # Per-IP + global daily budget cap on expensive Vertex AI / GCS endpoints
        if path in AI_RATE_LIMITED_PATHS and request.method == "POST":
            ip_res = limiter.check_ip(
                client_ip, "ai_endpoint", limit=settings.RATE_LIMIT_AI_PER_MIN, window_seconds=60
            )
            if not ip_res.allowed:
                return JSONResponse(
                    {"detail": ip_res.reason},
                    status_code=429,
                    headers={"Retry-After": str(ip_res.retry_after_seconds)},
                )
            if not settings.USE_MOCK_DB:
                daily_res = limiter.check_and_increment_daily_ai(settings.MAX_DAILY_AI_CALLS)
                if not daily_res.allowed:
                    return JSONResponse(
                        {"detail": daily_res.reason},
                        status_code=429,
                        headers={"Retry-After": str(daily_res.retry_after_seconds)},
                    )
        else:
            gen_res = limiter.check_ip(
                client_ip, "general_api", limit=settings.RATE_LIMIT_GENERAL_PER_MIN, window_seconds=60
            )
            if not gen_res.allowed:
                return JSONResponse(
                    {"detail": gen_res.reason},
                    status_code=429,
                    headers={"Retry-After": str(gen_res.retry_after_seconds)},
                )

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


class CartItemRequest(BaseModel):
    sku_id_or_name: str
    qty: int = Field(gt=0)
    agreed_price: float | None = Field(default=None, gt=0)
    session_id: str = "default"
    replace_sku: str | None = None


class CartVoiceCorrectRequest(BaseModel):
    transcript: str
    session_id: str = "default"


class CartDiscountRequest(BaseModel):
    session_id: str = "default"
    discount_amount: float | None = Field(default=None, ge=0)
    discount_pct: float | None = Field(default=None, ge=0)
    negotiated_total: float | None = Field(default=None, gt=0)


class UpdateStockRequest(BaseModel):
    sku_id_or_name: str
    new_quantity: int = Field(ge=0)


class FinalizeBillRequest(BaseModel):
    customer_phone: str = "+919845000001"
    customer_name: str = "Ravi K."
    session_id: str = "default"
    verified_by_retailer: bool = False


class ClearanceApproveRequest(BaseModel):
    batch_id: str
    discount_pct: float
    approved_by_voice: bool = True


class ClearanceVoiceApproveRequest(BaseModel):
    transcript: str
    batch_id: str | None = None


class WhatsAppModeRequest(BaseModel):
    simulator_mode: bool


class IntakeParseVoiceRequest(BaseModel):
    transcript: str
    name: str = ""
    category: str = ""
    mrp: float | None = None
    quantity: int | None = None
    expiry_date: str = ""
    description: str = ""


class IntakeConfirmRequest(BaseModel):
    name: str
    category: str = "packaged_grocery"
    mrp: float = Field(gt=0)
    quantity: int = Field(gt=0)
    expiry_date: str
    image_url: str = ""
    description: str = ""


class CatalogPublishRequest(BaseModel):
    items: list[IntakeConfirmRequest]


class VoiceTtsRequest(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class WhatsAppInboundSimulatorRequest(BaseModel):
    from_phone: str = "+919845000001"
    customer_name: str = "Ravi Kumar"
    text: str
    sku_id: str | None = None
    is_voice_note: bool = True


@app.get("/health")
def health() -> dict[str, Any]:
    settings = get_settings()
    return {
        "status": "ok",
        "project": settings.GOOGLE_CLOUD_PROJECT,
        "location": settings.GOOGLE_CLOUD_LOCATION,
        "live_model": settings.VERTEX_LIVE_MODEL,
        "use_mock_db": settings.USE_MOCK_DB,
        "whatsapp_simulator_mode": WhatsAppClient().simulator_mode,
        "max_clearance_discount_pct": settings.MAX_CLEARANCE_DISCOUNT_PCT,
    }


@app.post("/api/seed")
def seed_endpoint(force: bool = False) -> dict[str, Any]:
    db = get_db()
    res = seed_database(db, force=force)
    return {"status": "seeded", **res}


@app.post("/api/demo/reset")
async def reset_demo_data(session_id: str = "default") -> dict[str, Any]:
    """Reset Firestore demo collections and live cart back to a clean seeded state for the next tester."""
    db = get_db()
    for col in ("inventory_batches", "orders", "clearance_campaigns", "whatsapp_messages", "audit_logs"):
        db.clear_collection(col)
    clear_cart(session_id)
    res = seed_database(db, force=True)
    await hub.broadcast({"type": "cart_updated", "cart": get_cart(session_id)})
    await hub.broadcast({"type": "inventory_updated"})
    await hub.broadcast({"type": "expiry_alert", "alerts": get_expiring_batches()})
    await hub.broadcast(
        {"type": "recommendations_updated", "recommendations": get_stock_recommendations(limit=8)}
    )
    return {"status": "reset", **res}


@app.get("/api/inventory")
def list_inventory() -> dict[str, Any]:
    db = get_db()
    batches = sorted(
        db.list_docs("inventory_batches"),
        key=lambda b: b.get("expiry_date", "9999-12-31"),
    )
    catalog = get_catalog_summary(db)
    return {"items": batches, "catalog": catalog, "count": len(catalog)}


@app.get("/api/inventory/search")
def search_inventory_endpoint(q: str = "", limit: int = 8) -> dict[str, Any]:
    matches = search_inventory(q, limit=limit, include_out_of_stock=True)
    return {"query": q, "matches": matches, "count": len(matches)}


@app.post("/api/inventory/stock")
async def update_inventory_stock(req: UpdateStockRequest) -> dict[str, Any]:
    try:
        res = update_sku_stock(
            sku_id_or_name=req.sku_id_or_name,
            new_quantity=req.new_quantity,
            agent_name="RetailerUI",
        )
        await hub.broadcast({"type": "inventory_updated", "batch": res["batch"]})
        await hub.broadcast({"type": "expiry_alert", "alerts": get_expiring_batches()})
        return res
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/voice/tts")
async def voice_tts(req: VoiceTtsRequest) -> Response:
    wav_bytes = await synthesize_human_speech(req.text)
    if not wav_bytes:
        return Response(status_code=204)
    return Response(content=wav_bytes, media_type="audio/wav")


@app.post("/api/voice/transcribe")
async def voice_transcribe(audio: UploadFile = File(...)) -> dict[str, str]:
    raw, mime = await _read_bounded_upload(audio, allowed_prefixes=("audio/", "video/webm", "application/octet-stream"))
    transcript = transcribe_audio_bytes(raw, mime_type=mime or "audio/webm")
    return {"transcript": transcript}


@app.post("/api/catalog/classify-batch")
async def classify_catalog_batch(photos: list[UploadFile] = File(...)) -> dict[str, Any]:
    settings = get_settings()
    if len(photos) > settings.MAX_BATCH_PHOTOS:
        raise HTTPException(
            status_code=400,
            detail=f"At most {settings.MAX_BATCH_PHOTOS} photos may be uploaded per batch.",
        )
    default_expiry = (date.today() + timedelta(days=30)).isoformat()
    classified_items: list[dict[str, Any]] = []
    for idx, photo in enumerate(photos):
        image_bytes, image_mime = await _read_bounded_upload(
            photo, allowed_prefixes=("image/", "application/octet-stream")
        )
        image_mime = image_mime or "image/jpeg"
        filename = photo.filename or f"product_{idx + 1}.jpg"
        image_url = (
            upload_product_photo(filename, image_bytes, image_mime)
            if image_bytes
            else ""
        )
        info = classify_product_photo(
            filename=filename,
            image_bytes=image_bytes,
            image_mime=image_mime,
        )
        classified_items.append(
            {
                "temp_id": f"item_{idx + 1}",
                "filename": filename,
                "image_url": image_url,
                "name": info["name"],
                "category": info["category"],
                "description": info["description"],
                "mrp": float(info.get("suggested_mrp", 100.0)),
                "quantity": 10,
                "expiry_date": default_expiry,
                "verified": False,
            }
        )
    return {"items": classified_items, "count": len(classified_items)}


@app.post("/api/catalog/parse-item-voice")
def parse_catalog_item_voice(req: IntakeParseVoiceRequest) -> dict[str, Any]:
    guard = ModelArmorGuard()
    screen = guard.screen_text(req.transcript, source="catalog_item_voice")
    if not screen.allowed:
        raise HTTPException(status_code=400, detail=screen.reason)

    merged = extract_voice_patch(
        transcript=req.transcript,
        current_name=req.name,
        current_category=req.category or "packaged_grocery",
        current_mrp=req.mrp,
        current_quantity=req.quantity,
        current_expiry_date=req.expiry_date,
        current_description=req.description,
    )
    return {
        **merged,
        "verified": True,
    }


@app.post("/api/catalog/publish")
async def publish_catalog(req: CatalogPublishRequest) -> dict[str, Any]:
    if not req.items:
        raise HTTPException(status_code=400, detail="Catalog must contain at least one item.")
    saved_batches: list[dict[str, Any]] = []
    for item in req.items:
        res = upsert_sku_batch(
            name=item.name,
            category=item.category,
            mrp=item.mrp,
            quantity=item.quantity,
            expiry_date=item.expiry_date,
            image_url=item.image_url,
            description=item.description,
            agent_name="StockIntakeAgent",
        )
        saved_batches.append(res["batch"])
    await hub.broadcast({"type": "inventory_updated", "count": len(saved_batches)})
    await hub.broadcast({"type": "expiry_alert", "alerts": get_expiring_batches()})
    await hub.broadcast({"type": "recommendations_updated", "recommendations": get_stock_recommendations(limit=8)})
    return {
        "status": "published",
        "published_count": len(saved_batches),
        "batches": saved_batches,
    }


@app.post("/api/inventory/intake/analyze-photo")
async def analyze_intake_photo(photo: UploadFile | None = File(None)) -> dict[str, Any]:
    image_url = ""
    image_bytes: bytes | None = None
    image_mime = "image/jpeg"
    if photo is not None:
        image_bytes, detected_mime = await _read_bounded_upload(
            photo, allowed_prefixes=("image/", "application/octet-stream")
        )
        image_mime = detected_mime or "image/jpeg"
        if image_bytes:
            image_url = upload_product_photo(
                photo.filename or "intake.jpg", image_bytes, image_mime
            )
    analyzed = analyze_product_photo(image_bytes=image_bytes, image_mime=image_mime)
    return {
        "image_url": image_url,
        "name": analyzed["name"],
        "category": analyzed["category"],
        "question_text": analyzed["question_text"],
    }


@app.post("/api/inventory/intake/parse-voice")
def parse_intake_voice(req: IntakeParseVoiceRequest) -> dict[str, Any]:
    guard = ModelArmorGuard()
    screen = guard.screen_text(req.transcript, source="stock_intake_voice")
    if not screen.allowed:
        raise HTTPException(status_code=400, detail=screen.reason)

    merged = extract_voice_patch(
        transcript=req.transcript,
        current_name=req.name,
        current_category=req.category or "packaged_grocery",
        current_mrp=req.mrp,
        current_quantity=req.quantity,
        current_expiry_date=req.expiry_date,
        current_description=req.description,
    )
    return {
        **merged,
        "confirm_prompt": (
            f"Got it: {merged['quantity']} units of {merged['name']} at MRP ₹{merged['mrp']:.0f}, "
            f"expiring {merged['expiry_date']}. Say OK or click Save to confirm."
        ),
    }


@app.post("/api/inventory/intake/confirm")
async def confirm_intake_stock(req: IntakeConfirmRequest) -> dict[str, Any]:
    result = upsert_sku_batch(
        name=req.name,
        category=req.category,
        mrp=req.mrp,
        quantity=req.quantity,
        expiry_date=req.expiry_date,
        image_url=req.image_url,
        agent_name="StockIntakeAgent",
    )
    await hub.broadcast({"type": "inventory_updated", "batch": result["batch"]})
    await hub.broadcast({"type": "expiry_alert", "alerts": get_expiring_batches()})
    return result


@app.post("/api/inventory/intake")
async def intake_stock(
    note: str = Form(...),
    name: str = Form(""),
    category: str = Form(""),
    mrp: float | None = Form(None),
    quantity: int | None = Form(None),
    expiry_date: str = Form(""),
    photo: UploadFile | None = File(None),
) -> dict[str, Any]:
    guard = ModelArmorGuard()
    screen = guard.screen_text(note, source="stock_intake")
    if not screen.allowed:
        raise HTTPException(status_code=400, detail=screen.reason)

    image_url = ""
    image_bytes: bytes | None = None
    image_mime = "image/jpeg"
    if photo is not None:
        image_bytes, detected_mime = await _read_bounded_upload(
            photo, allowed_prefixes=("image/", "application/octet-stream")
        )
        image_mime = detected_mime or "image/jpeg"
        if image_bytes:
            image_url = upload_product_photo(photo.filename or "intake.jpg", image_bytes, image_mime)

    extracted = extract_intake_from_multimodal(note, image_bytes=image_bytes, image_mime=image_mime)
    result = upsert_sku_batch(
        name=name or extracted["name"],
        category=category or extracted["category"],
        mrp=float(mrp if mrp is not None else extracted["mrp"]),
        quantity=int(quantity if quantity is not None else extracted["quantity"]),
        expiry_date=expiry_date or extracted["expiry_date"],
        image_url=image_url,
        agent_name="StockIntakeAgent",
    )
    await hub.broadcast({"type": "inventory_updated", "batch": result["batch"]})
    await hub.broadcast({"type": "expiry_alert", "alerts": get_expiring_batches()})
    return result


@app.get("/api/expiry/scan")
def get_expiry_scan() -> dict[str, Any]:
    alerts = get_expiring_batches()
    recs = get_stock_recommendations(limit=8)
    return {"alerts": alerts, "count": len(alerts), "recommendations": recs}


@app.post("/api/expiry/scan")
async def scan_expiry() -> dict[str, Any]:
    alerts = get_expiring_batches()
    recs = get_stock_recommendations(limit=8)
    await hub.broadcast({"type": "expiry_alert", "alerts": alerts})
    await hub.broadcast({"type": "recommendations_updated", "recommendations": recs})
    return {"alerts": alerts, "count": len(alerts), "recommendations": recs}


@app.get("/api/recommendations")
def stock_recommendations(
    session_id: str = "default",
    customer_phone: str = "",
    limit: int = 8,
) -> dict[str, Any]:
    cart = get_cart(session_id)
    cart_skus = [item["sku_id"] for item in cart.get("items", [])]
    recs = get_stock_recommendations(
        cart_sku_ids=cart_skus,
        customer_phone=customer_phone or None,
        limit=limit,
    )
    return {
        "recommendations": recs,
        "count": len(recs),
        "expiring_count": sum(1 for r in recs if r.get("alert_type") == "expiring"),
        "old_stock_count": sum(1 for r in recs if r.get("alert_type") == "old_stock"),
    }


@app.get("/api/cart")
def read_cart(session_id: str = "default") -> dict[str, Any]:
    return get_cart(session_id)


@app.post("/api/cart/items")
async def add_or_update_cart_item(req: CartItemRequest) -> dict[str, Any]:
    try:
        cart = upsert_cart_item(
            sku_id_or_name=req.sku_id_or_name,
            qty=req.qty,
            agreed_price=req.agreed_price,
            session_id=req.session_id,
            replace_sku=req.replace_sku,
            agent_name="CounterListenerAgent",
        )
        await hub.broadcast({"type": "cart_updated", "cart": cart})
        await hub.broadcast(build_copilot_cart_hint(cart, prefix="Final bill"))
        return cart
    except ProductNotInCatalogError as exc:
        suggestions = [s["name"] for s in exc.suggestions[:3]]
        sugg_text = f" Closest saved: {', '.join(suggestions)}." if suggestions else ""
        msg_text = f"'{exc.query}' is NOT available in store catalog.{sugg_text}"
        await hub.broadcast(
            {
                "type": "catalog_miss",
                "query": exc.query,
                "reason": str(exc),
                "suggestions": suggestions,
            }
        )
        await hub.broadcast(
            {
                "type": "stock_alert",
                "severity": "out_of_stock",
                "sku_id": "",
                "name": exc.query,
                "requested_qty": req.qty,
                "available_stock": 0,
                "message": msg_text,
            }
        )
        await hub.broadcast(
            {
                "type": "copilot_hint",
                "kind": "stock",
                "text": msg_text,
            }
        )
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InsufficientStockError as exc:
        alert = build_stock_alert_event(exc)
        await hub.broadcast(alert)
        await hub.broadcast({"type": "copilot_hint", "kind": "stock", "text": alert["message"]})
        await hub.broadcast({"type": "policy_blocked", "reason": str(exc)})
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PolicyViolationError as exc:
        await hub.broadcast({"type": "policy_blocked", "reason": str(exc)})
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.delete("/api/cart/items/{sku_id}")
async def delete_cart_item(sku_id: str, session_id: str = "default") -> dict[str, Any]:
    cart = remove_cart_item(sku_id, session_id=session_id, agent_name="RetailerUI")
    await hub.broadcast({"type": "cart_updated", "cart": cart})
    await hub.broadcast(build_copilot_cart_hint(cart, prefix="Final bill"))
    return cart


@app.post("/api/cart/discount")
async def discount_cart(req: CartDiscountRequest) -> dict[str, Any]:
    try:
        cart = apply_cart_discount(
            session_id=req.session_id,
            discount_amount=req.discount_amount,
            discount_pct=req.discount_pct,
            negotiated_total=req.negotiated_total,
            agent_name="RetailerUI",
        )
        await hub.broadcast({"type": "cart_updated", "cart": cart})
        await hub.broadcast(build_copilot_cart_hint(cart, prefix="Negotiated bill"))
        return cart
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PolicyViolationError as exc:
        await hub.broadcast({"type": "policy_blocked", "reason": str(exc)})
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/api/cart/voice-correct")
async def voice_correct_cart(req: CartVoiceCorrectRequest) -> dict[str, Any]:
    guard = ModelArmorGuard()
    screen = guard.screen_text(req.transcript, source="cart_voice_correction")
    if not screen.allowed:
        await hub.broadcast({"type": "policy_blocked", "reason": screen.reason})
        raise HTTPException(status_code=403, detail=screen.reason)

    result = apply_voice_cart_correction(req.transcript, session_id=req.session_id)
    await hub.broadcast({"type": "cart_updated", "cart": result["cart"]})
    if result.get("inventory_updated"):
        await hub.broadcast({"type": "inventory_updated"})
    return result


@app.post("/api/cart/finalize")
async def finalize_bill(req: FinalizeBillRequest) -> dict[str, Any]:
    try:
        res = finalize_bill_and_send_whatsapp(
            customer_phone=req.customer_phone,
            customer_name=req.customer_name,
            session_id=req.session_id,
            verified_by_retailer=req.verified_by_retailer,
            agent_name="CounterListenerAgent",
        )
        await hub.broadcast({"type": "cart_updated", "cart": get_cart(req.session_id)})
        await hub.broadcast({"type": "whatsapp_sent", "message": res["whatsapp_message"]})
        await hub.broadcast(
            {
                "type": "bill_generated",
                "order": res["order"],
                "receipt_text": res["receipt_text"],
                "whatsapp_share_url": res["whatsapp_share_url"],
            }
        )
        await hub.broadcast({"type": "inventory_updated"})
        await hub.broadcast({"type": "expiry_alert", "alerts": get_expiring_batches()})
        await hub.broadcast({"type": "recommendations_updated", "recommendations": get_stock_recommendations(limit=8)})
        # Notify retailer immediately if any billed item just ran out of stock or hit low stock.
        for ded in res.get("inventory_deductions") or []:
            rem = int(ded.get("remaining_total", 0))
            if rem <= 0:
                await hub.broadcast(
                    {
                        "type": "stock_alert",
                        "severity": "out_of_stock",
                        "sku_id": ded["sku_id"],
                        "name": ded["sku_id"],
                        "requested_qty": int(ded.get("deducted", 0)),
                        "available_stock": 0,
                        "message": f"{ded['sku_id']} is now OUT OF STOCK (0 left after bill #{res['order']['bill_code']}).",
                    }
                )
        await hub.broadcast(
            {
                "type": "copilot_hint",
                "kind": "bill",
                "text": f"Bill #{res['order']['bill_code']} verified (₹{res['order']['total_amount']:.0f}) • Stock deducted.",
            }
        )
        return res
    except ProductNotInCatalogError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (InsufficientStockError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PolicyViolationError as exc:
        await hub.broadcast({"type": "policy_blocked", "reason": str(exc)})
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/api/clearance/approve")
async def approve_clearance(req: ClearanceApproveRequest) -> dict[str, Any]:
    try:
        res = send_whatsapp_clearance_offer(
            batch_id=req.batch_id,
            discount_pct=req.discount_pct,
            approved_by_voice=req.approved_by_voice,
            agent_name="ExpiryClearanceAgent",
        )
        for msg in res["messages_sent"]:
            await hub.broadcast({"type": "whatsapp_sent", "message": msg})
        await hub.broadcast({"type": "clearance_sent", "campaign": res["campaign"]})
        return res
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PolicyViolationError as exc:
        await hub.broadcast({"type": "policy_blocked", "reason": str(exc)})
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/api/clearance/voice-approve")
async def voice_approve_clearance(req: ClearanceVoiceApproveRequest) -> dict[str, Any]:
    """Approve a clearance broadcast from the retailer's spoken transcript (en/hi/kn)."""
    guard = ModelArmorGuard()
    screen = guard.screen_text(req.transcript, source="clearance_voice_approval")
    if not screen.allowed:
        await hub.broadcast({"type": "policy_blocked", "reason": screen.reason})
        raise HTTPException(status_code=403, detail=screen.reason)

    recs = get_stock_recommendations(limit=10)
    if not recs:
        recs = get_expiring_batches()
    parsed = parse_clearance_voice_approval(req.transcript, recs)
    batch_id = req.batch_id or parsed.get("batch_id")

    # Enforce the hard discount cap even when the utterance is not phrased as an
    # approval (e.g. "Give 40% discount..."), so the Policy Gateway refusal is
    # deterministic and auditable instead of silently returning "not_approved".
    discount_pct = float(parsed.get("discount_pct", 0.0))
    max_cap = float(get_settings().MAX_CLEARANCE_DISCOUNT_PCT)
    if discount_pct > max_cap:
        reason = f"Discount {discount_pct}% exceeds hard Policy Gateway cap of {max_cap}%."
        PolicyGateway().log_blocked(
            "ExpiryClearanceAgent",
            "send_whatsapp_clearance_offer",
            {
                "batch_id": str(batch_id or ""),
                "discount_pct": discount_pct,
                "approved_by_voice": bool(parsed.get("approved")),
            },
            reason,
        )
        await hub.broadcast({"type": "policy_blocked", "reason": reason})
        raise HTTPException(status_code=403, detail=reason)

    if not parsed.get("approved"):
        return {"status": "not_approved", "transcript": req.transcript, "parsed": parsed}

    try:
        res = send_whatsapp_clearance_offer(
            batch_id=str(batch_id or ""),
            discount_pct=parsed["discount_pct"],
            approved_by_voice=True,
            agent_name="ExpiryClearanceAgent",
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PolicyViolationError as exc:
        await hub.broadcast({"type": "policy_blocked", "reason": str(exc)})
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    for msg in res["messages_sent"]:
        await hub.broadcast({"type": "whatsapp_sent", "message": msg})
    await hub.broadcast({"type": "clearance_sent", "campaign": res["campaign"]})
    return {"status": "approved", "transcript": req.transcript, "parsed": parsed, **res}


@app.get("/api/whatsapp/feed")
def whatsapp_feed() -> dict[str, Any]:
    db = get_db()
    messages = sorted(
        db.list_docs("whatsapp_messages"),
        key=lambda m: m.get("timestamp", ""),
        reverse=True,
    )
    campaigns = sorted(
        db.list_docs("clearance_campaigns"),
        key=lambda c: c.get("created_at", ""),
        reverse=True,
    )
    orders = sorted(
        db.list_docs("orders"),
        key=lambda o: o.get("created_at", ""),
        reverse=True,
    )
    return {
        "messages": messages,
        "campaigns": campaigns,
        "orders": orders,
        "simulator_mode": WhatsAppClient(db).simulator_mode,
    }


@app.post("/api/config/whatsapp-mode")
def set_whatsapp_mode(req: WhatsAppModeRequest) -> dict[str, Any]:
    settings = get_settings()
    settings.WHATSAPP_SIMULATOR_MODE = req.simulator_mode
    client = WhatsAppClient()
    return {
        "requested_simulator_mode": req.simulator_mode,
        "effective_simulator_mode": client.simulator_mode,
        "has_meta_credentials": bool(settings.WHATSAPP_API_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID),
    }


@app.get("/api/audit-logs")
def get_audit_logs() -> dict[str, Any]:
    db = get_db()
    logs = sorted(
        db.list_docs("audit_logs"),
        key=lambda l: l.get("timestamp", ""),
        reverse=True,
    )
    return {"logs": logs, "count": len(logs)}


def _verify_whatsapp_signature(
    raw_body: bytes,
    signature_header: str | None,
    app_secret: str,
) -> bool:
    """Validate Meta's X-Hub-Signature-256 HMAC-SHA256 header against the raw request body."""
    if not app_secret:
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(
        app_secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header[len("sha256="):].strip())


def _extract_meta_webhook_message(
    body: dict[str, Any],
) -> tuple[str, str, bool, str | None, str | None]:
    """Extract (from_phone, text, is_voice_note, sku_id, idempotency_key) from Meta or simple webhook payload."""
    if "text" in body and "from_phone" in body:
        simple_key = body.get("idempotency_key")
        return (
            str(body["from_phone"]),
            str(body["text"]),
            bool(body.get("is_voice_note", False)),
            body.get("sku_id"),
            str(simple_key) if simple_key else None,
        )

    entries = body.get("entry") or []
    if entries:
        changes = entries[0].get("changes") or []
        if changes:
            value = changes[0].get("value") or {}
            messages = value.get("messages") or []
            if messages:
                msg = messages[0]
                sender = msg.get("from", "+919845000001")
                if not str(sender).startswith("+"):
                    sender = f"+{sender}"
                # Meta message id (wamid.*) doubles as the idempotency key for webhook retries.
                meta_key = body.get("idempotency_key") or msg.get("id")
                idem_key = str(meta_key) if meta_key else None
                msg_type = msg.get("type", "text")
                if msg_type == "audio":
                    transcript = msg.get("audio", {}).get("transcript") or "Keep 2 packets for me"
                    return sender, transcript, True, None, idem_key
                text = (msg.get("text") or {}).get("body", "")
                return sender, text, False, None, idem_key

    return "+919845000001", "", False, None, None


async def _handle_inbound_whatsapp(
    from_phone: str,
    text: str,
    customer_name: str = "",
    is_voice_note: bool = False,
    explicit_sku_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    db = get_db()
    guard = ModelArmorGuard(db)
    wa_client = WhatsAppClient(db)

    screen = guard.screen_text(text, source="whatsapp_webhook")
    if not screen.allowed:
        await hub.broadcast({"type": "policy_blocked", "reason": screen.reason})
        return {"status": "blocked", "reason": screen.reason}

    customer = db.get_doc("customers", from_phone)
    resolved_name = customer_name or (customer["name"] if customer else from_phone)
    inbound_record = wa_client.record_inbound_message(
        from_phone=from_phone,
        text=text,
        customer_name=resolved_name,
        is_voice_note=is_voice_note,
    )
    await hub.broadcast({"type": "whatsapp_inbound", "message": inbound_record})

    parsed = parse_whatsapp_reply_intent(text)
    if parsed.get("intent") != "reserve":
        return {"status": "recorded", "inbound": inbound_record, "parsed": parsed}

    campaigns = sorted(
        db.list_docs("clearance_campaigns"),
        key=lambda c: c.get("created_at", ""),
        reverse=True,
    )
    target_sku = explicit_sku_id or parsed.get("sku_hint") or (
        campaigns[0]["sku_id"] if campaigns else "sku_masala_buns"
    )
    discount_pct = float(campaigns[0]["discount_pct"]) if campaigns else 20.0
    qty = int(parsed.get("quantity", 2))

    reservation = reserve_stock(
        sku_id=target_sku,
        qty=qty,
        customer_phone=from_phone,
        discount_pct=discount_pct,
        agent_name="WhatsAppWebhook",
        idempotency_key=idempotency_key,
        db=db,
    )
    confirm_text = (
        f"✅ Reserved {qty}x {reservation['order']['items'][0]['name']} "
        f"for {resolved_name} at ₹{reservation['order']['total_amount']:.0f}."
    )
    wa_confirm = wa_client.send_text_message(
        to_phone=from_phone,
        message_text=confirm_text,
        msg_type="reservation_confirm",
        customer_name=resolved_name,
        metadata={"order_id": reservation["order"]["order_id"]},
    )
    await hub.broadcast({"type": "whatsapp_sent", "message": wa_confirm})
    await hub.broadcast({"type": "inventory_updated"})
    response = {
        "status": "reserved",
        "inbound": inbound_record,
        "reservation": reservation,
        "confirmation": wa_confirm,
    }
    if reservation.get("duplicate"):
        response["duplicate"] = True
        response["inventory"] = reservation.get("inventory", {})
    return response


@app.get("/webhook/whatsapp")
def verify_whatsapp_webhook(
    hub_mode: str = Query("", alias="hub.mode"),
    hub_verify_token: str = Query("", alias="hub.verify_token"),
    hub_challenge: str = Query("", alias="hub.challenge"),
):
    settings = get_settings()
    if hub_mode == "subscribe" and hub_verify_token == settings.WHATSAPP_VERIFY_TOKEN:
        return PlainTextResponse(content=hub_challenge, status_code=200)
    raise HTTPException(status_code=403, detail="Invalid WhatsApp verify token")


@app.post("/webhook/whatsapp")
async def receive_whatsapp_webhook(request: Request, payload: dict[str, Any]) -> JSONResponse:
    settings = get_settings()
    # When an app secret is configured, Meta's X-Hub-Signature-256 HMAC must match the raw body.
    if settings.WHATSAPP_APP_SECRET:
        raw_body = await request.body()
        signature = request.headers.get("X-Hub-Signature-256")
        if not _verify_whatsapp_signature(raw_body, signature, settings.WHATSAPP_APP_SECRET):
            raise HTTPException(status_code=403, detail="Invalid or missing X-Hub-Signature-256 signature")

    from_phone, text, is_voice_note, explicit_sku, idempotency_key = _extract_meta_webhook_message(payload)
    if not text:
        return JSONResponse({"status": "ignored", "reason": "No message body"})

    res = await _handle_inbound_whatsapp(
        from_phone=from_phone,
        text=text,
        customer_name=str(payload.get("customer_name", "")),
        is_voice_note=is_voice_note,
        explicit_sku_id=explicit_sku,
        idempotency_key=idempotency_key,
    )
    status_code = 403 if res.get("status") == "blocked" else 200
    return JSONResponse(res, status_code=status_code)


@app.post("/webhook/whatsapp/voice-note")
async def receive_whatsapp_voice_note(
    audio: UploadFile = File(...),
    from_phone: str = Form("+919845000001"),
    customer_name: str = Form("Ravi Kumar"),
    sku_id: str = Form(""),
) -> JSONResponse:
    """Transcribe an inbound WhatsApp voice-note audio upload and route it like a text reply."""
    audio_bytes, audio_mime = await _read_bounded_upload(
        audio, allowed_prefixes=("audio/", "video/webm", "application/octet-stream")
    )
    audio_mime = audio_mime or "audio/webm"
    transcript = transcribe_audio_bytes(audio_bytes, audio_mime)
    if not transcript:
        raise HTTPException(status_code=400, detail="Voice note transcription returned no text.")

    try:
        res = await _handle_inbound_whatsapp(
            from_phone=from_phone,
            text=transcript,
            customer_name=customer_name,
            is_voice_note=True,
            explicit_sku_id=sku_id or None,
        )
    except ValueError as exc:
        # e.g. insufficient stock for the requested qty: acknowledge receipt (webhook
        # contract) instead of crashing, and report the failure in the response body.
        res = {"status": "reservation_failed", "reason": str(exc)}
    status_code = 403 if res.get("status") == "blocked" else 200
    return JSONResponse({**res, "transcript": transcript}, status_code=status_code)


@app.websocket("/ws/events")
async def ws_events(websocket: WebSocket) -> None:
    await hub.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        await hub.disconnect(websocket)


@app.websocket("/ws/live")
async def ws_live(
    websocket: WebSocket,
    session_id: str = "default",
    lang: str = "kn",
) -> None:
    settings = get_settings()
    if settings.RATE_LIMIT_ENABLED:
        client_ip = _extract_client_ip(
            websocket.headers,
            websocket.client.host if websocket.client else None,
        )
        ws_res = get_rate_limiter().check_ip(client_ip, "ws_live", limit=10, window_seconds=60)
        if not ws_res.allowed:
            await websocket.close(code=1008, reason=ws_res.reason)
            return
    await hub.connect(websocket)
    try:
        await run_adk_live_session(
            websocket, session_id=session_id, broadcast=hub.broadcast, language=lang
        )
    finally:
        await hub.disconnect(websocket)


if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        if full_path.startswith(("api/", "ws/", "webhook/", "health")):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
