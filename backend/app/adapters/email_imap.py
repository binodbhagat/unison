import email
from email.header import decode_header
import imaplib
from typing import Any

from app.adapters.email import EmailAdapter
from app.config import get_settings
from app.services.messaging import ingest_canonical_inbound


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    out: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            out.append(str(chunk))
    return "".join(out)


def parse_rfc5322_email(raw_bytes: bytes) -> dict[str, Any]:
    """Parse raw RFC 5322 bytes into the dict format accepted by EmailAdapter.parse_inbound."""
    msg = email.message_from_bytes(raw_bytes)
    body_text = ""
    body_html = ""
    if msg.is_multipart():
        for part in msg.walk():
            ct = part.get_content_type()
            disp = str(part.get("Content-Disposition", "")).lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ct == "text/plain" and not body_text:
                body_text = decoded
            elif ct == "text/html" and not body_html:
                body_html = decoded
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                body_html = decoded
            else:
                body_text = decoded

    return {
        "from": _decode_mime_header(msg.get("From")),
        "to": _decode_mime_header(msg.get("To")),
        "subject": _decode_mime_header(msg.get("Subject")) or "(No Subject)",
        "message_id": msg.get("Message-ID"),
        "in_reply_to": msg.get("In-Reply-To"),
        "references": msg.get("References"),
        "body_text": body_text,
        "body_html": body_html or None,
    }


async def poll_imap_unseen(db, workspace_id: str, limit: int = 25) -> int:
    """Poll configured IMAP mailbox for UNSEEN emails and ingest them into SOCIFY."""
    s = get_settings()
    if not (s.imap_host and s.imap_username and s.imap_password):
        return 0

    adapter = EmailAdapter()
    ingested = 0
    with imaplib.IMAP4_SSL(s.imap_host, s.imap_port) as client:
        client.login(s.imap_username, s.imap_password)
        client.select(s.imap_mailbox)
        status, data = client.search(None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            return 0
        msg_ids = data[0].split()[:limit]
        for num in msg_ids:
            typ, msg_data = client.fetch(num, "(RFC822)")
            if typ != "OK" or not msg_data:
                continue
            raw_bytes = msg_data[0][1]
            if not isinstance(raw_bytes, bytes):
                continue
            parsed = parse_rfc5322_email(raw_bytes)
            inbound, _ = await adapter.parse_inbound(parsed)
            for ev in inbound:
                _, created = await ingest_canonical_inbound(db, workspace_id, ev)
                if created:
                    ingested += 1
    return ingested
