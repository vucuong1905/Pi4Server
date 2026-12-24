"""Tier-1 deterministic parser tailored for VPBank credit card balance change emails."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from expense_bot.mail.cleaner import RawEmailMessage
from expense_bot.parser.models import ParsedTransaction, TxType

_VPBANK_DOMAIN_RE = re.compile(r"@(?:[a-z0-9\-]+\.)*(?:vpb|vpbank)\.com\.vn\b", re.IGNORECASE)

_ALLOWLIST_KEYWORDS = (
    "bien dong so du",
    "biến động số dư",
    "balance change",
    "giao dich the",
    "giao dịch thẻ",
    "credit card transaction",
    "the tin dung cua quy khach",
)

_IGNORE_KEYWORDS = (
    "otp",
    "ma xac thuc",
    "mã xác thực",
    "uu dai",
    "ưu đãi",
    "khuyen mai",
    "khuyến mãi",
    "giam ngay",
    "giảm ngay",
    "sao ke",
    "sao kê",
    "e-statement",
    "estatement",
    "statement",
    "nang cap he thong",
    "nâng cấp hệ thống",
    "bao tri",
    "bảo trì",
    "chinh sach",
    "chính sách",
)

_FEE_KEYWORDS = (
    "PHI THUONG NIEN",
    "ANNUAL FEE",
    "LAI SUAT",
    "INTEREST",
    "PHI NGOAI TE",
    "FX FEE",
    "PHI QUAN LY",
    "PHI CHAM TRA",
    "LATE FEE",
    "PHI RUT TIEN",
    "CASH ADVANCE FEE",
    "SMS FEE",
    "PHI DICH VU",
    "BAO HIEM THE",
)

_REPAYMENT_KEYWORDS = (
    "THANH TOAN",
    "TRA NO",
    "TT DU NO",
    "AUTO DEBIT",
    "AUTOPAY",
    "PAYMENT RECEIVED",
    "PAYMENT THANK",
    "REPAYMENT",
    "NOP TIEN",
    "CREDIT PAYMENT",
)

_BRANCH_NOISE_TOKENS = frozenset({"STORE", "BRANCH", "HCM", "HNI", "HN", "BTL", "VN", "OCB", "T1"})


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _norm_label(text: str) -> str:
    text = text.replace("\xa0", " ").replace("\u200b", "")
    return " ".join(text.lower().split())


def is_vpbank_sender(sender: str) -> bool:
    """Return True if email sender belongs to vpb.com.vn or vpbank.com.vn."""
    return bool(_VPBANK_DOMAIN_RE.search(sender or ""))


def should_ignore_email(sender: str, subject: str, clean_text: str) -> tuple[bool, str]:
    """Filter out OTPs, promotions, statements, and system notices."""
    subj_low = (subject or "").lower()
    body_low = (clean_text or "").lower()[:1500]
    combined = f"{subj_low}\n{body_low}"
    combined_ascii = _strip_accents(combined)

    # Allowlist first so real transaction alerts are never dropped by stray promo words.
    for kw in _ALLOWLIST_KEYWORDS:
        if kw in combined or _strip_accents(kw) in combined_ascii:
            return False, ""

    for kw in _IGNORE_KEYWORDS:
        if kw in subj_low or _strip_accents(kw) in _strip_accents(subj_low):
            return True, f"non_transaction_subject:{kw}"

    if "sao kê" in body_low or "e-statement" in body_low or "mã otp" in body_low:
        return True, "non_transaction_body"

    return False, ""


def _classify_label(label_text: str) -> str | None:
    norm = _norm_label(label_text)
    if "số tiền thay đổi" in norm or "so tien thay doi" in norm or "changed amount" in norm:
        return "amount"
    if "nội dung" in norm or "noi dung" in norm or "transaction content" in norm:
        return "content"
    if "thời gian" in norm or "thoi gian" in norm or ("time" in norm and "/" in norm):
        return "time"
    if (
        "hạn mức còn lại" in norm
        or "han muc con lai" in norm
        or "available limit" in norm
    ):
        return "available_limit"
    if (
        norm in ("thẻ", "the", "card", "số thẻ", "so the")
        or (("thẻ" in norm or "the " in norm) and "card" in norm)
    ):
        return "card"
    if "mã giao dịch" in norm or "ma giao dich" in norm or "transaction code" in norm:
        return "tx_code"
    return None


def extract_vpbank_fields(html_body: str, clean_text: str) -> dict[str, str]:
    """Extract key VPBank email fields via HTML DOM first, then plain-text fallback."""
    fields: dict[str, str] = {}

    # Strategy A: Exact VPBank HTML layout (<td> containing <h5> value above <p> bilingual label).
    if html_body:
        soup = BeautifulSoup(html_body, "html.parser")
        for td in soup.find_all("td"):
            p_tag = td.find("p")
            if p_tag is None:
                continue
            label_key = _classify_label(p_tag.get_text(" ", strip=True))
            if not label_key or label_key in fields:
                continue
            val_tag = td.find("h5") or td.find("strong") or td.find("b")
            if val_tag is None:
                continue
            val_text = " ".join(val_tag.get_text(" ", strip=True).replace("\xa0", " ").split())
            if val_text:
                fields[label_key] = val_text

    # Strategy B: Plain text fallback (value-above-label and label: value).
    if clean_text:
        lines = [" ".join(line.replace("\xa0", " ").split()) for line in clean_text.splitlines()]
        lines = [line for line in lines if line]
        for idx, line in enumerate(lines):
            if ":" in line:
                left, right = line.split(":", 1)
                key = _classify_label(left)
                val = right.strip()
                if key and val and key not in fields:
                    fields[key] = val
                    continue
            if idx > 0:
                key = _classify_label(line)
                if key and key not in fields:
                    candidate = lines[idx - 1].strip()
                    if candidate and _classify_label(candidate) is None:
                        fields[key] = candidate

    return fields


def _parse_number(num_str: str, currency: str) -> float:
    cleaned = num_str.strip().replace(" ", "")
    if currency in ("VND", "VNĐ", "Đ"):
        # Handle "14,000", "14.000", "1.250.000", or rare "14,000.00".
        if "." in cleaned and "," in cleaned:
            last_dot = cleaned.rfind(".")
            last_comma = cleaned.rfind(",")
            sep = "." if last_dot > last_comma else ","
            int_part, frac_part = cleaned.rsplit(sep, 1)
            if len(frac_part) in (1, 2):
                int_digits = re.sub(r"\D", "", int_part)
                return float(f"{int_digits}.{frac_part}")
        if "." in cleaned or "," in cleaned:
            sep = "." if cleaned.rfind(".") > cleaned.rfind(",") else ","
            int_part, tail = cleaned.rsplit(sep, 1)
            if len(tail) in (1, 2) and cleaned.count(sep) == 1:
                int_digits = re.sub(r"\D", "", int_part)
                return float(f"{int_digits}.{tail}")
        return float(re.sub(r"\D", "", cleaned) or "0")

    # Non-VND (e.g., USD, EUR, JPY): standard decimal parsing.
    if "." in cleaned and "," in cleaned:
        if cleaned.rfind(".") > cleaned.rfind(","):
            return float(cleaned.replace(",", ""))
        return float(cleaned.replace(".", "").replace(",", "."))
    if "," in cleaned and "." not in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            return float(cleaned.replace(",", "."))
        return float(cleaned.replace(",", ""))
    return float(cleaned)


def parse_signed_amount(raw: str) -> tuple[str, int, float | None, str]:
    """Parse signed amount like '- 14,000 VND' -> (sign, amount_vnd, original_amount, currency)."""
    match = re.search(
        r"([+\-])?\s*([0-9][0-9.,\s]*)\s*(VND|VNĐ|USD|EUR|JPY|GBP|SGD|AUD|THB|KRW|đ|Đ)?",
        raw.replace("\xa0", " ").strip(),
        re.IGNORECASE,
    )
    if not match:
        raise ValueError(f"Không parse được số tiền từ: {raw!r}")
    sign = match.group(1) or "-"
    num_str = match.group(2)
    raw_cur = (match.group(3) or "VND").upper()
    currency = "VND" if raw_cur in ("VNĐ", "Đ") else raw_cur
    value = _parse_number(num_str, currency)
    if currency == "VND":
        return sign, int(round(value)), float(round(value)), "VND"
    return sign, 0, value, currency


def parse_card(raw: str) -> tuple[str, str]:
    """Parse card string like 'JCB *9999' -> ('JCB', '9999')."""
    if not raw:
        return "", ""
    cleaned = " ".join(raw.replace("\xa0", " ").split())
    brand_match = re.search(r"\b(JCB|VISA|MASTERCARD|MASTER|AMEX|NAPAS|UNIONPAY)\b", cleaned, re.I)
    last4_match = re.search(r"[*xX]?\s*(\d{4})\b", cleaned)
    brand = brand_match.group(1).upper() if brand_match else ""
    if brand == "MASTER":
        brand = "MASTERCARD"
    last4 = last4_match.group(1) if last4_match else ""
    return brand, last4


def parse_vpbank_datetime(raw: str, tz_name: str) -> datetime:
    """Parse VPBank timestamp 'DD/MM/YYYY HH:MM:SS' (or without seconds)."""
    tz = ZoneInfo(tz_name)
    cleaned = " ".join(raw.replace("\xa0", " ").split())
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    match = re.search(r"(\d{2}/\d{2}/\d{4})\s+(\d{2}:\d{2}(?::\d{2})?)", cleaned)
    if match:
        dt_str = f"{match.group(1)} {match.group(2)}"
        fmt = "%d/%m/%Y %H:%M:%S" if dt_str.count(":") == 2 else "%d/%m/%Y %H:%M"
        return datetime.strptime(dt_str, fmt).replace(tzinfo=tz)
    raise ValueError(f"Không parse được thời gian từ: {raw!r}")


def infer_tx_type(sign: str, merchant_raw: str) -> TxType:
    """Infer transaction type from sign (+/-) and VPBank merchant content."""
    norm = _strip_accents(merchant_raw).upper()
    if sign == "+":
        for kw in _REPAYMENT_KEYWORDS:
            if kw in norm:
                return "card_payment"
        return "refund"
    for kw in _FEE_KEYWORDS:
        if kw in norm:
            return "fee_interest"
    return "purchase"


def derive_merchant_pattern(merchant_raw: str) -> str:
    """Derive a clean uppercase substring pattern for user-learned category rules."""
    cleaned = " ".join(merchant_raw.upper().split())
    if not cleaned:
        return ""
    tokens = cleaned.split()
    while len(tokens) > 1:
        tail = tokens[-1]
        is_code = (
            tail in _BRANCH_NOISE_TOKENS
            or len(tail) == 1
            or bool(re.match(r"^[#*]?\d+[A-Z]?$", tail))
            or bool(re.match(r"^[A-Z]{1,3}\d{1,6}$", tail))
        )
        if not is_code:
            break
        candidate = " ".join(tokens[:-1])
        if len(candidate) < 3:
            break
        tokens.pop()
    result = " ".join(tokens)
    return result if len(result) >= 3 else cleaned


def parse_vpbank_email(
    email_msg: RawEmailMessage,
    clean_text: str,
    tz_name: str = "Asia/Ho_Chi_Minh",
) -> ParsedTransaction | None:
    """Attempt Tier-1 deterministic extraction for a VPBank credit card email."""
    fields = extract_vpbank_fields(email_msg.html_body, clean_text)
    if "amount" not in fields or "content" not in fields:
        return None

    try:
        sign, amount_vnd, original_amount, currency = parse_signed_amount(fields["amount"])
    except ValueError:
        return None

    merchant_raw = " ".join(fields["content"].split())
    if not merchant_raw:
        return None

    if "time" in fields:
        try:
            tx_time = parse_vpbank_datetime(fields["time"], tz_name)
        except ValueError:
            tx_time = email_msg.received_at
    else:
        tx_time = email_msg.received_at

    available_limit_vnd: int | None = None
    if "available_limit" in fields:
        try:
            _, lim_vnd, _, lim_cur = parse_signed_amount(fields["available_limit"])
            if lim_cur == "VND" and lim_vnd > 0:
                available_limit_vnd = lim_vnd
        except ValueError:
            available_limit_vnd = None

    card_brand, card_last4 = parse_card(fields.get("card", ""))
    tx_code = re.sub(r"\s+", "", fields.get("tx_code", "")) or None
    tx_type = infer_tx_type(sign, merchant_raw)
    default_category = "phi_ngan_hang" if tx_type == "fee_interest" else "khac"

    return ParsedTransaction(
        tx_code=tx_code,
        card_brand=card_brand,
        card_last4=card_last4,
        tx_time=tx_time,
        amount_vnd=amount_vnd,
        original_amount=original_amount,
        original_currency=currency,
        available_limit_vnd=available_limit_vnd,
        tx_type=tx_type,
        merchant_raw=merchant_raw,
        merchant_clean=merchant_raw,
        category=default_category,
        parse_tier="regex",
    )
