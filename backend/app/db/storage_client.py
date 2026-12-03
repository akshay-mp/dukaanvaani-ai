"""Cloud Storage helper for vendor intake product photos."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from app.config import get_settings


def upload_product_photo(
    filename: str,
    content_bytes: bytes,
    content_type: str = "image/jpeg",
) -> str:
    """Upload intake photo to GCS when live, or return a local mock URI offline."""
    settings = get_settings()
    safe_name = filename.replace("/", "_").replace(" ", "_") or "product.jpg"
    object_name = f"intake/{datetime.now(timezone.utc).strftime('%Y%m%d')}/{uuid.uuid4().hex[:8]}_{safe_name}"

    if settings.USE_MOCK_DB:
        return f"mock://gcs/{settings.GCS_BUCKET_NAME}/{object_name}"

    from google.cloud import storage

    client = storage.Client(project=settings.GOOGLE_CLOUD_PROJECT)
    bucket = client.bucket(settings.GCS_BUCKET_NAME)
    blob = bucket.blob(object_name)
    blob.upload_from_string(content_bytes, content_type=content_type)
    return f"gs://{settings.GCS_BUCKET_NAME}/{object_name}"
