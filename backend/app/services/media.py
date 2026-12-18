import hashlib
import logging
import mimetypes
from pathlib import Path
from typing import Any
import uuid

import httpx

from app.config import get_settings
from app.services.security import is_safe_media_url

logger = logging.getLogger(__name__)

MAX_MEDIA_BYTES = 25 * 1024 * 1024
ALLOWED_UPLOAD_PREFIXES = ("image/", "audio/", "video/", "application/pdf", "text/plain", "application/zip")


def _media_root() -> Path:
    root = Path(get_settings().local_media_dir)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _try_upload_s3(storage_key: str, data: bytes, content_type: str) -> str | None:
    """
    Upload media to S3 / Cloudflare R2 / MinIO when credentials are configured
    and boto3 is installed. Returns object key/URL or None if falling back locally.
    """
    s = get_settings()
    if not (s.s3_endpoint_url and s.s3_access_key_id and s.s3_secret_access_key):
        return None
    try:
        import boto3

        client = boto3.client(
            "s3",
            endpoint_url=s.s3_endpoint_url,
            aws_access_key_id=s.s3_access_key_id,
            aws_secret_access_key=s.s3_secret_access_key,
            region_name=s.s3_region,
        )
        client.put_object(
            Bucket=s.s3_bucket_name,
            Key=storage_key,
            Body=data,
            ContentType=content_type,
        )
        return f"{s.s3_endpoint_url.rstrip('/')}/{s.s3_bucket_name}/{storage_key}"
    except Exception as exc:
        logger.warning("S3 upload unavailable (%s) — storing locally", exc)
        return None


def save_bytes_media(
    data: bytes,
    *,
    content_type: str = "application/octet-stream",
    filename_hint: str | None = None,
    max_bytes: int = MAX_MEDIA_BYTES,
) -> dict[str, Any]:
    """Validate and persist binary media to S3/R2/MinIO (when configured) or local store."""
    if len(data) > max_bytes:
        raise ValueError(f"Media exceeds size limit ({max_bytes} bytes)")

    safe_ct = content_type.split(";")[0].strip().lower() or "application/octet-stream"
    ext = Path(filename_hint).suffix if filename_hint and Path(filename_hint).suffix else (
        mimetypes.guess_extension(safe_ct) or ".bin"
    )
    sha = hashlib.sha256(data).hexdigest()[:12]
    storage_key = f"{uuid.uuid4().hex[:12]}_{sha}{ext}"

    s3_url = _try_upload_s3(storage_key, data, safe_ct)
    if s3_url:
        return {
            "storage_key": storage_key,
            "url": s3_url,
            "mime_type": safe_ct,
            "size_bytes": len(data),
            "filename": Path(filename_hint or storage_key).name,
            "backend": "s3",
        }

    dest = _media_root() / storage_key
    dest.write_bytes(data)
    return {
        "storage_key": storage_key,
        "url": f"/api/media/{storage_key}",
        "mime_type": safe_ct,
        "size_bytes": len(data),
        "filename": Path(filename_hint or storage_key).name,
        "backend": "local",
    }


async def archive_remote_media(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    filename_hint: str | None = None,
    max_bytes: int = MAX_MEDIA_BYTES,
) -> dict[str, Any]:
    """
    Download expiring provider media safely (HTTPS + SSRF host allowlist)
    and persist to S3/R2/MinIO or local media store.
    """
    if not is_safe_media_url(url):
        raise ValueError(f"Blocked unsafe or non-allowlisted media URL: {url}")

    async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
        resp = await client.get(url, headers=headers or {})
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "application/octet-stream")
        data = resp.content

    return save_bytes_media(
        data,
        content_type=content_type,
        filename_hint=filename_hint,
        max_bytes=max_bytes,
    )


def resolve_local_media_path(storage_key: str) -> Path | None:
    """Safely resolve a stored media key without allowing path traversal."""
    if "/" in storage_key or "\\" in storage_key or ".." in storage_key:
        return None
    candidate = (_media_root() / storage_key).resolve()
    root = _media_root().resolve()
    if candidate.parent != root or not candidate.is_file():
        return None
    return candidate
