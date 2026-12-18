import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from typing import Any
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


# --- Password hashing (scrypt via stdlib — zero extra C deps) ---

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt_b64, dk_b64 = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64.encode())
        expected = base64.b64decode(dk_b64.encode())
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


# --- Lightweight HMAC-signed JWT (HS256, stdlib) ---

def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


def create_access_token(
    subject: str,
    workspace_id: str,
    role: str,
    ttl_seconds: int | None = None,
    token_type: str = "access",
) -> str:
    settings = get_settings()
    exp = int(time.time()) + (ttl_seconds or settings.access_token_ttl_minutes * 60)
    header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url_encode(
        json.dumps(
            {
                "sub": subject,
                "ws": workspace_id,
                "role": role,
                "typ": token_type,
                "exp": exp,
            }
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = hmac.new(settings.secret_key.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url_encode(sig)}"


def decode_access_token(token: str, expected_type: str = "access") -> dict[str, Any] | None:
    try:
        settings = get_settings()
        header_b64, payload_b64, sig_b64 = token.split(".", 2)
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(
            settings.secret_key.encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        if not hmac.compare_digest(_b64url_decode(sig_b64), expected_sig):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if payload.get("typ") != expected_type:
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


# --- Webhook HMAC-SHA256 verification ---

def compute_hmac_sha256(secret: str, raw_body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_hmac_sha256(secret: str, raw_body: bytes, signature_header: str | None) -> bool:
    if not secret or not signature_header:
        return False
    expected = compute_hmac_sha256(secret, raw_body)
    return hmac.compare_digest(expected, signature_header.strip())


# --- Credential encryption at rest (Fernet) ---

def _get_fernet() -> Fernet:
    settings = get_settings()
    if settings.credentials_encryption_key:
        key = settings.credentials_encryption_key.encode("utf-8")
    else:
        # Derive deterministic dev key from SECRET_KEY when explicit Fernet key is unset
        derived = hashlib.sha256(settings.secret_key.encode("utf-8")).digest()
        key = base64.urlsafe_b64encode(derived)
    return Fernet(key)


def encrypt_credentials(data: dict[str, Any]) -> str:
    return _get_fernet().encrypt(json.dumps(data).encode("utf-8")).decode("utf-8")


def decrypt_credentials(token: str) -> dict[str, Any]:
    try:
        raw = _get_fernet().decrypt(token.encode("utf-8"))
        return json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError):
        return {}


# --- SSRF Guard for external media archival ---

DEFAULT_ALLOWED_MEDIA_SUFFIXES = (
    ".fbcdn.net",
    ".fbsbx.com",
    ".cdninstagram.com",
    ".whatsapp.net",
    ".tiktokcdn.com",
    ".twilio.com",
    ".telnyx.com",
)


def is_safe_media_url(url: str, allowed_suffixes: tuple[str, ...] = DEFAULT_ALLOWED_MEDIA_SUFFIXES) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    # Reject raw IP literals and private/loopback targets
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast:
            return False
    except ValueError:
        pass
    return any(host == suffix.lstrip(".") or host.endswith(suffix) for suffix in allowed_suffixes)
