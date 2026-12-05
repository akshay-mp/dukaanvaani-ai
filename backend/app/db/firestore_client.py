"""Cloud Firestore client with full in-memory mock fallback for local dev/testing."""

from __future__ import annotations

import copy
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from app.config import get_settings


def utc_now_iso() -> str:
    """Return UTC ISO-8601 timestamp string."""
    return datetime.now(timezone.utc).isoformat()


class DatabaseClient:
    """Unified interface for Cloud Firestore and in-memory mock store."""

    COLLECTIONS = (
        "inventory_batches",
        "orders",
        "customers",
        "clearance_campaigns",
        "audit_logs",
        "whatsapp_messages",
    )

    def __init__(self, use_mock: bool | None = None) -> None:
        settings = get_settings()
        self.use_mock = settings.USE_MOCK_DB if use_mock is None else use_mock
        self._lock = threading.RLock()
        self._mock_store: dict[str, dict[str, dict[str, Any]]] = {
            col: {} for col in self.COLLECTIONS
        }
        self._fs_client = None

        if not self.use_mock:
            from google.cloud import firestore

            self._fs_client = firestore.Client(
                project=settings.GOOGLE_CLOUD_PROJECT,
                database=settings.FIRESTORE_DATABASE,
            )

    def reset_mock(self) -> None:
        """Clear all mock collections (used in tests)."""
        with self._lock:
            for col in self.COLLECTIONS:
                self._mock_store[col] = {}

    def clear_collection(self, collection: str) -> int:
        """Delete all documents in a collection (mock or live Firestore)."""
        if self.use_mock:
            with self._lock:
                count = len(self._mock_store.get(collection, {}))
                self._mock_store[collection] = {}
                return count

        deleted = 0
        for snap in self._fs_client.collection(collection).stream():
            snap.reference.delete()
            deleted += 1
        return deleted

    def set_doc(self, collection: str, doc_id: str, data: dict[str, Any]) -> dict[str, Any]:
        """Create or overwrite a document by ID."""
        record = copy.deepcopy(data)
        if self.use_mock:
            with self._lock:
                self._mock_store.setdefault(collection, {})[doc_id] = record
            return copy.deepcopy(record)

        self._fs_client.collection(collection).document(doc_id).set(record)
        return record

    def get_doc(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        """Fetch a single document by ID."""
        if self.use_mock:
            with self._lock:
                doc = self._mock_store.get(collection, {}).get(doc_id)
                return copy.deepcopy(doc) if doc is not None else None

        snap = self._fs_client.collection(collection).document(doc_id).get()
        return snap.to_dict() if snap.exists else None

    def list_docs(self, collection: str) -> list[dict[str, Any]]:
        """List all documents in a collection."""
        if self.use_mock:
            with self._lock:
                return [
                    copy.deepcopy(v)
                    for v in self._mock_store.get(collection, {}).values()
                ]

        return [doc.to_dict() for doc in self._fs_client.collection(collection).stream()]

    def find_batches_by_sku(self, sku_id: str) -> list[dict[str, Any]]:
        """Return all inventory batches matching sku_id, sorted soonest expiry first."""
        batches = [
            b for b in self.list_docs("inventory_batches") if b.get("sku_id") == sku_id
        ]
        return sorted(batches, key=lambda b: b.get("expiry_date", "9999-12-31"))

    def decrement_inventory(self, sku_id: str, qty: int) -> dict[str, Any]:
        """Atomically deduct stock from batches of sku_id (FEFO: earliest expiry first)."""
        if qty <= 0:
            raise ValueError("Quantity to deduct must be positive.")

        if self.use_mock:
            with self._lock:
                batches = self.find_batches_by_sku(sku_id)
                total_avail = sum(int(b.get("quantity", 0)) for b in batches)
                if total_avail < qty:
                    raise ValueError(
                        f"Insufficient stock for {sku_id}: requested {qty}, available {total_avail}"
                    )
                remaining = qty
                updated_batches: list[dict[str, Any]] = []
                for b in batches:
                    avail = int(b.get("quantity", 0))
                    if avail <= 0 or remaining <= 0:
                        continue
                    take = min(avail, remaining)
                    b["quantity"] = avail - take
                    remaining -= take
                    self._mock_store["inventory_batches"][b["batch_id"]] = copy.deepcopy(b)
                    updated_batches.append(b)
                return {
                    "sku_id": sku_id,
                    "deducted": qty,
                    "remaining_total": total_avail - qty,
                    "batches_updated": [b["batch_id"] for b in updated_batches],
                }

        from google.cloud import firestore

        @firestore.transactional
        def _txn_deduct(transaction: firestore.Transaction) -> dict[str, Any]:
            query = (
                self._fs_client.collection("inventory_batches")
                .where("sku_id", "==", sku_id)
            )
            docs = list(query.stream(transaction=transaction))
            batches = sorted(
                [(d.reference, d.to_dict()) for d in docs],
                key=lambda item: item[1].get("expiry_date", "9999-12-31"),
            )
            total_avail = sum(int(d.get("quantity", 0)) for _, d in batches)
            if total_avail < qty:
                raise ValueError(
                    f"Insufficient stock for {sku_id}: requested {qty}, available {total_avail}"
                )
            remaining = qty
            updated_ids: list[str] = []
            for ref, data in batches:
                avail = int(data.get("quantity", 0))
                if avail <= 0 or remaining <= 0:
                    continue
                take = min(avail, remaining)
                transaction.update(ref, {"quantity": avail - take})
                remaining -= take
                updated_ids.append(data.get("batch_id", ref.id))
            return {
                "sku_id": sku_id,
                "deducted": qty,
                "remaining_total": total_avail - qty,
                "batches_updated": updated_ids,
            }

        txn = self._fs_client.transaction()
        return _txn_deduct(txn)

    def reserve_stock(
        self,
        sku_id: str,
        qty: int,
        customer_phone: str,
        agreed_price: float,
        item_name: str = "",
        source: str = "whatsapp_clearance",
    ) -> dict[str, Any]:
        """Deduct stock and create a reserved order for a customer."""
        deduction = self.decrement_inventory(sku_id, qty)
        order_id = f"ord_{uuid.uuid4().hex[:10]}"
        order = {
            "order_id": order_id,
            "customer_phone": customer_phone,
            "items": [
                {
                    "sku_id": sku_id,
                    "name": item_name or sku_id,
                    "qty": qty,
                    "agreed_price": round(float(agreed_price), 2),
                }
            ],
            "total_amount": round(float(agreed_price) * qty, 2),
            "source": source,
            "status": "reserved",
            "created_at": utc_now_iso(),
        }
        self.set_doc("orders", order_id, order)
        return {"order": order, "inventory": deduction}


_db_instance: DatabaseClient | None = None
_db_lock = threading.Lock()


def get_db(use_mock: bool | None = None) -> DatabaseClient:
    """Return singleton DatabaseClient instance."""
    global _db_instance
    with _db_lock:
        if _db_instance is None or (use_mock is not None and _db_instance.use_mock != use_mock):
            _db_instance = DatabaseClient(use_mock=use_mock)
        return _db_instance
