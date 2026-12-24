"""Raw email decoding, HTML text extraction, and PII masking before LLM calls."""

from __future__ import annotations

import email
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from email.header import decode_header
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup


@dataclass(frozen=True)
class RawEmailMessage:
    """Normalized representation of an incoming email."""

    uid: int | None
    message_id: str
    sender: str
    subject: str
    received_at: datetime
    html_body: str
    text_body: str


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _decode_part(part: email.message.Message) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def parse_raw_eml(
    raw_bytes: bytes,
    uid: int | None = None,
    tz_name: str = "Asia/Ho_Chi_Minh",
) -> RawEmailMessage:
    """Parse RFC822 bytes into a RawEmailMessage."""
    tz = ZoneInfo(tz_name)
    msg = email.message_from_bytes(raw_bytes)
    sender = _decode_mime_header(msg.get("From"))
    subject = _decode_mime_header(msg.get("Subject"))
    message_id = _decode_mime_header(msg.get("Message-ID"))
    if not message_id:
        digest = hashlib.sha256(raw_bytes).hexdigest()[:24]
        message_id = f"<sha256-{digest}@local>"

    raw_date = msg.get("Date")
    if raw_date:
        try:
            dt = parsedate_to_datetime(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz)
            else:
                dt = dt.astimezone(tz)
        except (TypeError, ValueError):
            dt = datetime.now(tz)
    else:
        dt = datetime.now(tz)

    html_parts: list[str] = []
    text_parts: list[str] = []
    for part in msg.walk():
        cdisp = str(part.get("Content-Disposition") or "").lower()
        if "attachment" in cdisp:
            continue
        ctype = part.get_content_type()
        if ctype == "text/html":
            html_parts.append(_decode_part(part))
        elif ctype == "text/plain":
            text_parts.append(_decode_part(part))

    return RawEmailMessage(
        uid=uid,
        message_id=message_id,
        sender=sender,
        subject=subject,
        received_at=dt,
        html_body="\n".join(html_parts),
        text_body="\n".join(text_parts),
    )


def html_to_clean_text(html: str) -> str:
    """Convert HTML email body to compact, line-preserving plain text."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "head", "noscript"]):
        tag.decompose()
    raw_text = soup.get_text("\n")
    raw_text = raw_text.replace("\xa0", " ").replace("\u200b", "")
    lines: list[str] = []
    for line in raw_text.splitlines():
        normalized = " ".join(line.split())
        if normalized:
            lines.append(normalized)
    return "\n".join(lines)


_LIMIT_LABEL_RE = re.compile(
    r"(hạn mức còn lại|available limit|hạn mức khả dụng|số dư khả dụng|available balance)",
    re.IGNORECASE,
)
_TX_CODE_LABEL_RE = re.compile(
    r"(mã giao dịch|transaction code|mã tham chiếu|ref(?:erence)?\s*(?:no|code|id))",
    re.IGNORECASE,
)
_GREETING_INLINE_RE = re.compile(
    r"(Dear\s+Mr/Ms\.?|Dear\s+Mr\.?|Dear\s+Ms\.?|Kính chào\s+Quý\s+[Kk]hách(?:\s*/\s*Dear\s+Mr/Ms\.?)?|Kính gửi)"
    r"(\s*[:,\-]?\s*)([^\n/]{2,60})",
    re.IGNORECASE,
)
_LABEL_COLON_LIMIT_RE = re.compile(
    r"((?:hạn mức còn lại|available limit|hạn mức khả dụng|số dư khả dụng|available balance)"
    r"(?:\s*/\s*[^:\n]+)?\s*[:\-]\s*)([0-9][0-9.,\s]*(?:VND|VNĐ|USD|EUR|JPY|GBP|SGD)?)",
    re.IGNORECASE,
)
_LABEL_COLON_TX_CODE_RE = re.compile(
    r"((?:mã giao dịch|transaction code|mã tham chiếu|ref(?:erence)?\s*(?:no|code|id))"
    r"(?:\s*/\s*[^:\n]+)?\s*[:\-]\s*)([A-Za-z0-9\-]{6,})",
    re.IGNORECASE,
)
_AMOUNT_LIKE_RE = re.compile(r"^[+\-]?\s*\d[\d.,\s]*(?:VND|VNĐ|USD|EUR|JPY|GBP|SGD)?$", re.IGNORECASE)
_TX_CODE_LIKE_RE = re.compile(r"^[A-Za-z0-9\-]{6,}$")
_CARD_NUMBER_RE = re.compile(r"\b(?:\d[ \-]?){11,18}(\d{4})\b")
_ACCOUNT_NUMBER_RE = re.compile(r"\b\d{10,16}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_VN_PHONE_RE = re.compile(r"(?<!\d)(?:\+84|84|0)[35789]\d{8}(?!\d)")


def mask_pii(text: str) -> str:
    """Mask personal and sensitive financial fields before sending text to an external LLM."""
    if not text:
        return ""

    # 1. Handle value-above-label layout (common in VPBank balance change emails).
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if i > 0 and _LIMIT_LABEL_RE.search(line) and ":" not in line:
            if _AMOUNT_LIKE_RE.match(lines[i - 1].strip()):
                lines[i - 1] = "[REDACTED_LIMIT]"
        if i > 0 and _TX_CODE_LABEL_RE.search(line) and ":" not in line:
            if _TX_CODE_LIKE_RE.match(lines[i - 1].strip()):
                lines[i - 1] = "[REDACTED_TX_CODE]"

    masked = "\n".join(lines)

    # 2. Handle inline Label: Value layouts.
    masked = _LABEL_COLON_LIMIT_RE.sub(r"\1[REDACTED_LIMIT]", masked)
    masked = _LABEL_COLON_TX_CODE_RE.sub(r"\1[REDACTED_TX_CODE]", masked)

    # 3. Mask customer name in greetings (keep Vietnamese header if followed by / Dear ...).
    def _replace_greeting(match: re.Match[str]) -> str:
        prefix, sep, tail = match.group(1), match.group(2), match.group(3)
        if "dear" in tail.lower():
            return match.group(0)
        return f"{prefix}{sep}[REDACTED_NAME]"

    masked = _GREETING_INLINE_RE.sub(_replace_greeting, masked)
    # Catch second-stage "Kính chào Quý Khách / Dear Mr/Ms.NAME" explicitly.
    masked = re.sub(
        r"(Dear\s+(?:Mr/Ms|Mr|Ms)\.?\s*)([^\n,]+)",
        r"\1[REDACTED_NAME]",
        masked,
        flags=re.IGNORECASE,
    )

    # 4. Mask card numbers (preserving last 4 digits), account numbers, email, phone.
    masked = _CARD_NUMBER_RE.sub(r"****\1", masked)
    masked = _ACCOUNT_NUMBER_RE.sub("[REDACTED_ACCOUNT]", masked)
    masked = _EMAIL_RE.sub("[REDACTED_EMAIL]", masked)
    masked = _VN_PHONE_RE.sub("[REDACTED_PHONE]", masked)

    return masked
