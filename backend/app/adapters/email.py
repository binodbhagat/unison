import html
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr
from html.parser import HTMLParser
import smtplib
from typing import Any
import uuid

from app.adapters.base import ProviderSendResult
from app.config import get_settings
from app.schemas.canonical import CanonicalInboundEvent, CanonicalStatusEvent
from app.services.security import verify_hmac_sha256

_DANGEROUS_TAGS = {"script", "style", "iframe", "object", "embed", "svg", "noscript"}
_MSG_ID_RE = re.compile(r"<[^>]+>")


class _SafeHTMLSanitizer(HTMLParser):
    """Strip scripts, iframes, inline event handlers, javascript: URLs, and 1x1 tracking pixels."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _DANGEROUS_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if tag == "img":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            if attr_map.get("width") in {"0", "1"} and attr_map.get("height") in {"0", "1"}:
                return
            # Strip remote tracking images for privacy
            return
        if tag in {"p", "br", "div", "b", "strong", "i", "em", "u", "ul", "ol", "li", "blockquote"}:
            self.parts.append(f"<{tag}>")
        elif tag == "a":
            href = dict((k.lower(), v or "") for k, v in attrs).get("href", "")
            if href.startswith(("https://", "http://", "mailto:")):
                self.parts.append(f'<a href="{html.escape(href, quote=True)}" rel="noopener noreferrer">')

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _DANGEROUS_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if tag in {"p", "div", "b", "strong", "i", "em", "u", "ul", "ol", "li", "blockquote", "a"}:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(html.escape(data))


def sanitize_email_html(raw_html: str) -> str:
    sanitizer = _SafeHTMLSanitizer()
    sanitizer.feed(raw_html or "")
    return "".join(sanitizer.parts).strip()


def extract_message_ids(header_value: str | None) -> list[str]:
    if not header_value:
        return []
    found = _MSG_ID_RE.findall(header_value)
    if found:
        return [m.strip() for m in found]
    return [tok.strip() for tok in header_value.split() if "@" in tok or tok.startswith("<")]


def resolve_email_thread_id(
    message_id: str | None,
    in_reply_to: str | None,
    references: str | None,
) -> str | None:
    """
    Deterministic thread root: first ID in References -> In-Reply-To -> Message-ID.
    Guarantees every reply attaches to the original conversation thread.
    """
    refs = extract_message_ids(references)
    if refs:
        return refs[0]
    replies = extract_message_ids(in_reply_to)
    if replies:
        return replies[0]
    mids = extract_message_ids(message_id)
    return mids[0] if mids else None


class EmailAdapter:
    """Email adapter supporting header-preserving threading, HTML sanitization, and SMTP dispatch."""

    channel = "email"

    async def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        secret = get_settings().email_webhook_secret
        sig = headers.get("x-socify-signature") or headers.get("X-Socify-Signature")
        if not sig:
            return False
        return verify_hmac_sha256(secret, raw_body, sig)

    async def parse_inbound(
        self, payload: dict[str, Any]
    ) -> tuple[list[CanonicalInboundEvent], list[CanonicalStatusEvent]]:
        raw_from = str(payload.get("from", ""))
        display_name, addr = parseaddr(raw_from)
        sender_email = (payload.get("from_email") or addr or raw_from).strip().lower()
        sender_name = payload.get("from_name") or display_name or sender_email

        hdrs = payload.get("headers") or {}
        message_id = payload.get("message_id") or hdrs.get("Message-ID") or hdrs.get("message-id")
        in_reply_to = payload.get("in_reply_to") or hdrs.get("In-Reply-To") or hdrs.get("in-reply-to")
        references = payload.get("references") or hdrs.get("References") or hdrs.get("references")

        thread_id = resolve_email_thread_id(message_id, in_reply_to, references)
        if not message_id:
            message_id = f"<in_{uuid.uuid4().hex}@socify.local>"
            thread_id = thread_id or message_id

        body_text = str(payload.get("body_text") or payload.get("body") or "")
        body_html = payload.get("body_html")
        sanitized_html = sanitize_email_html(body_html) if body_html else None
        if not body_text and sanitized_html:
            body_text = re.sub(r"<[^>]+>", " ", sanitized_html).strip()

        event = CanonicalInboundEvent(
            channel="email",
            external_account_id=payload.get("to") or "email-default",
            external_message_id=message_id.strip(),
            external_thread_id=thread_id,
            sender_external_id=sender_email,
            sender_name=sender_name,
            sender_email=sender_email,
            subject=payload.get("subject") or "(No Subject)",
            message_type="email",
            body=body_text,
            metadata={
                "email_headers": {
                    "message_id": message_id.strip(),
                    "in_reply_to": (in_reply_to or "").strip() or None,
                    "references": (references or "").strip() or None,
                },
                "sanitized_html": sanitized_html,
                "subject": payload.get("subject") or "(No Subject)",
            },
            created_at=datetime.now(timezone.utc),
        )
        return [event], []

    async def send_outbound(
        self,
        *,
        recipient_external_id: str,
        body: str,
        message_type: str,
        metadata: dict[str, Any],
        credentials: dict[str, Any],
    ) -> ProviderSendResult:
        settings = get_settings()
        outbound_id = f"<msg_{uuid.uuid4().hex}@socify.local>"
        subject = metadata.get("subject") or "Support Reply"
        if not subject.lower().startswith("re:") and metadata.get("in_reply_to"):
            subject = f"Re: {subject}"

        msg = EmailMessage()
        msg["From"] = credentials.get("from_email") or settings.smtp_from_email
        msg["To"] = recipient_external_id
        msg["Subject"] = subject
        msg["Message-ID"] = outbound_id
        if metadata.get("in_reply_to"):
            msg["In-Reply-To"] = metadata["in_reply_to"]
        if metadata.get("references"):
            msg["References"] = metadata["references"]
        msg.set_content(body)

        smtp_host = credentials.get("smtp_host") or settings.smtp_host
        if not smtp_host:
            # Dev-safe capture when SMTP server is not configured
            return ProviderSendResult(
                ok=True,
                external_message_id=outbound_id,
                raw_response={
                    "simulated_smtp": True,
                    "headers": {
                        "Message-ID": outbound_id,
                        "In-Reply-To": metadata.get("in_reply_to"),
                        "References": metadata.get("references"),
                        "Subject": subject,
                    },
                },
            )

        try:
            port = int(credentials.get("smtp_port") or settings.smtp_port)
            username = credentials.get("smtp_username") or settings.smtp_username
            password = credentials.get("smtp_password") or settings.smtp_password
            with smtplib.SMTP(smtp_host, port, timeout=15) as server:
                if settings.smtp_use_tls:
                    server.starttls()
                if username and password:
                    server.login(username, password)
                server.send_message(msg)
            return ProviderSendResult(
                ok=True,
                external_message_id=outbound_id,
                raw_response={"smtp_host": smtp_host, "to": recipient_external_id},
            )
        except Exception as exc:
            return ProviderSendResult(ok=False, error_message=str(exc))
