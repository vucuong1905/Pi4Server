"""Hybrid parsing pipeline orchestrating pre-filter, Tier-1 regex, Tier-2 LLM, and dedup."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from expense_bot.categories import DEFAULT_MERCHANT_RULES, VALID_CATEGORY_KEYS
from expense_bot.db.repo import ExpenseRepository
from expense_bot.mail.cleaner import RawEmailMessage, html_to_clean_text, mask_pii
from expense_bot.parser.llm_client import LLMClient
from expense_bot.parser.models import ParsedTransaction, ParseOutcome
from expense_bot.parser.vpbank_regex import (
    parse_vpbank_email,
    should_ignore_email,
)

logger = logging.getLogger(__name__)


@dataclass
class ProcessResult:
    """Outcome of ingesting one email into the database."""

    status: Literal["inserted", "duplicate", "ignored", "failed"]
    transaction: dict[str, Any] | None = None
    raw_email_id: int | None = None
    reason: str = ""


def compute_dedup_key(tx: ParsedTransaction) -> str:
    """Build a deterministic deduplication key for a parsed transaction."""
    if tx.tx_code:
        return f"vpbank:{tx.tx_code.strip()}"
    minute_key = tx.tx_time.strftime("%Y-%m-%dT%H:%M")
    raw = (
        f"{tx.card_last4}|{minute_key}|{tx.amount_vnd}|"
        f"{tx.original_currency.upper()}|{tx.merchant_raw.upper().strip()}|{tx.tx_type}"
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"fp:{digest}"


def _match_default_rule_stateless(merchant_raw: str) -> tuple[str, str] | None:
    needle = merchant_raw.upper().strip()
    matches = [
        (pattern, alias, cat)
        for pattern, alias, cat in DEFAULT_MERCHANT_RULES
        if pattern in needle
    ]
    if not matches:
        return None
    matches.sort(key=lambda item: -len(item[0]))
    _, alias, cat = matches[0]
    return alias, cat


def _parse_iso_datetime(iso_str: str, fallback: datetime, tz_name: str) -> datetime:
    tz = ZoneInfo(tz_name)
    if not iso_str:
        return fallback
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=tz)
        return dt.astimezone(tz)
    except ValueError:
        return fallback


def _get_clean_text(email_msg: RawEmailMessage) -> str:
    return html_to_clean_text(email_msg.html_body) or email_msg.text_body.strip()


async def preview_email(
    email_msg: RawEmailMessage,
    *,
    llm_client: LLMClient | None = None,
    tz_name: str = "Asia/Ho_Chi_Minh",
) -> ParseOutcome:
    """Stateless parse preview used by CLI `parse-eml` (no DB writes)."""
    clean_text = _get_clean_text(email_msg)
    ignore, ignore_reason = should_ignore_email(email_msg.sender, email_msg.subject, clean_text)
    if ignore:
        return ParseOutcome(status="ignored", parse_tier="none", reason=ignore_reason)

    tx = parse_vpbank_email(email_msg, clean_text, tz_name=tz_name)
    if tx is not None:
        matched = _match_default_rule_stateless(tx.merchant_raw)
        if matched:
            tx.merchant_clean, tx.category = matched
            tx.parse_tier = "regex"
        elif llm_client is not None:
            cls = await llm_client.categorize_merchant(
                merchant_raw=tx.merchant_raw,
                amount_vnd=tx.amount_vnd,
                original_currency=tx.original_currency,
                tx_type=tx.tx_type,
            )
            if cls is not None:
                tx.merchant_clean = cls.merchant_clean.strip() or tx.merchant_raw
                tx.category = cls.category if cls.category in VALID_CATEGORY_KEYS else "khac"
                if cls.tx_type_override in ("purchase", "refund", "card_payment", "fee_interest"):
                    tx.tx_type = cls.tx_type_override  # type: ignore[assignment]
                tx.parse_tier = "hybrid"
        elif tx.tx_type == "fee_interest":
            tx.category = "phi_ngan_hang"
        return ParseOutcome(status="parsed", parse_tier=tx.parse_tier, transaction=tx)

    if llm_client is not None:
        masked = mask_pii(clean_text)
        ext = await llm_client.parse_email_fallback(subject=email_msg.subject, masked_text=masked)
        if ext is None:
            return ParseOutcome(status="failed", parse_tier="llm", reason="llm_error")
        if not ext.is_transaction:
            return ParseOutcome(
                status="ignored",
                parse_tier="llm",
                reason=ext.ignore_reason or "llm_non_transaction",
            )
        tx = ParsedTransaction(
            tx_code=ext.tx_code or None,
            card_brand=ext.card_brand.upper(),
            card_last4=ext.card_last4[-4:] if ext.card_last4 else "",
            tx_time=_parse_iso_datetime(ext.tx_time_iso, email_msg.received_at, tz_name),
            amount_vnd=max(0, int(ext.amount_vnd)),
            original_amount=ext.original_amount if ext.original_amount > 0 else None,
            original_currency=(ext.original_currency or "VND").upper(),
            tx_type=ext.tx_type,  # type: ignore[arg-type]
            merchant_raw=ext.merchant_raw or email_msg.subject,
            merchant_clean=ext.merchant_clean or ext.merchant_raw or email_msg.subject,
            category=ext.category if ext.category in VALID_CATEGORY_KEYS else "khac",
            parse_tier="llm",
        )
        return ParseOutcome(status="parsed", parse_tier="llm", transaction=tx)

    return ParseOutcome(status="failed", parse_tier="none", reason="regex_miss_no_llm")


class ExpensePipeline:
    """Persistent ingestion pipeline backed by ExpenseRepository and optional LLMClient."""

    def __init__(
        self,
        repo: ExpenseRepository,
        llm_client: LLMClient | None = None,
        *,
        tz_name: str = "Asia/Ho_Chi_Minh",
        default_statement_day: int = 20,
        default_monthly_budget_vnd: int = 15_000_000,
    ) -> None:
        self._repo = repo
        self._llm = llm_client
        self._tz_name = tz_name
        self._default_statement_day = default_statement_day
        self._default_monthly_budget_vnd = default_monthly_budget_vnd

    async def process_email(self, email_msg: RawEmailMessage) -> ProcessResult:
        """Process a single incoming email end-to-end with dedup and persistence."""
        if await self._repo.email_exists(email_msg.message_id):
            return ProcessResult(status="duplicate", reason="message_id_exists")

        clean_text = _get_clean_text(email_msg)
        received_iso = email_msg.received_at.isoformat()

        ignore, ignore_reason = should_ignore_email(email_msg.sender, email_msg.subject, clean_text)
        if ignore:
            email_id = await self._repo.save_raw_email(
                imap_uid=email_msg.uid,
                message_id=email_msg.message_id,
                sender=email_msg.sender,
                subject=email_msg.subject,
                received_at=received_iso,
                parse_tier="none",
                parse_status="ignored",
                error_msg=ignore_reason,
            )
            return ProcessResult(status="ignored", raw_email_id=email_id, reason=ignore_reason)

        tx = parse_vpbank_email(email_msg, clean_text, tz_name=self._tz_name)
        parse_tier = "regex"

        if tx is not None:
            rule = await self._repo.find_matching_rule(tx.merchant_raw)
            if rule is not None:
                tx.merchant_clean = str(rule["merchant_alias"])
                tx.category = str(rule["category"])
                parse_tier = "regex"
            elif self._llm is not None:
                cls = await self._llm.categorize_merchant(
                    merchant_raw=tx.merchant_raw,
                    amount_vnd=tx.amount_vnd,
                    original_currency=tx.original_currency,
                    tx_type=tx.tx_type,
                )
                if cls is not None:
                    tx.merchant_clean = cls.merchant_clean.strip() or tx.merchant_raw
                    tx.category = cls.category if cls.category in VALID_CATEGORY_KEYS else "khac"
                    if cls.tx_type_override in (
                        "purchase",
                        "refund",
                        "card_payment",
                        "fee_interest",
                    ):
                        tx.tx_type = cls.tx_type_override  # type: ignore[assignment]
                    parse_tier = "hybrid"
                    pattern_key = " ".join(cls.pattern_key.upper().split())
                    if len(pattern_key) >= 3 and pattern_key in tx.merchant_raw.upper():
                        await self._repo.upsert_category_rule(
                            pattern=pattern_key,
                            alias=tx.merchant_clean,
                            category=tx.category,
                            source="llm",
                        )
            elif tx.tx_type == "fee_interest":
                tx.category = "phi_ngan_hang"
            tx.parse_tier = parse_tier  # type: ignore[assignment]
        elif self._llm is not None:
            masked = mask_pii(clean_text)
            ext = await self._llm.parse_email_fallback(
                subject=email_msg.subject,
                masked_text=masked,
            )
            if ext is None:
                email_id = await self._repo.save_raw_email(
                    imap_uid=email_msg.uid,
                    message_id=email_msg.message_id,
                    sender=email_msg.sender,
                    subject=email_msg.subject,
                    received_at=received_iso,
                    parse_tier="llm",
                    parse_status="failed",
                    error_msg="llm_fallback_error",
                )
                return ProcessResult(status="failed", raw_email_id=email_id, reason="llm_error")
            if not ext.is_transaction:
                reason = ext.ignore_reason or "llm_non_transaction"
                email_id = await self._repo.save_raw_email(
                    imap_uid=email_msg.uid,
                    message_id=email_msg.message_id,
                    sender=email_msg.sender,
                    subject=email_msg.subject,
                    received_at=received_iso,
                    parse_tier="llm",
                    parse_status="ignored",
                    error_msg=reason,
                )
                return ProcessResult(status="ignored", raw_email_id=email_id, reason=reason)
            parse_tier = "llm"
            tx = ParsedTransaction(
                tx_code=ext.tx_code or None,
                card_brand=ext.card_brand.upper(),
                card_last4=ext.card_last4[-4:] if ext.card_last4 else "",
                tx_time=_parse_iso_datetime(ext.tx_time_iso, email_msg.received_at, self._tz_name),
                amount_vnd=max(0, int(ext.amount_vnd)),
                original_amount=ext.original_amount if ext.original_amount > 0 else None,
                original_currency=(ext.original_currency or "VND").upper(),
                tx_type=ext.tx_type,  # type: ignore[arg-type]
                merchant_raw=ext.merchant_raw or email_msg.subject,
                merchant_clean=ext.merchant_clean or ext.merchant_raw or email_msg.subject,
                category=ext.category if ext.category in VALID_CATEGORY_KEYS else "khac",
                parse_tier="llm",
            )
        else:
            email_id = await self._repo.save_raw_email(
                imap_uid=email_msg.uid,
                message_id=email_msg.message_id,
                sender=email_msg.sender,
                subject=email_msg.subject,
                received_at=received_iso,
                parse_tier="none",
                parse_status="failed",
                error_msg="regex_miss_no_llm",
            )
            return ProcessResult(
                status="failed",
                raw_email_id=email_id,
                reason="regex_miss_no_llm",
            )

        dedup_key = compute_dedup_key(tx)
        email_id = await self._repo.save_raw_email(
            imap_uid=email_msg.uid,
            message_id=email_msg.message_id,
            sender=email_msg.sender,
            subject=email_msg.subject,
            received_at=received_iso,
            parse_tier=parse_tier,
            parse_status="parsed",
        )
        tx_id, inserted = await self._repo.insert_transaction(
            email_id=email_id,
            tx_code=tx.tx_code,
            card_brand=tx.card_brand,
            card_last4=tx.card_last4,
            tx_time=tx.tx_time.isoformat(),
            amount_vnd=tx.amount_vnd,
            original_amount=tx.original_amount,
            original_currency=tx.original_currency,
            available_limit_vnd=tx.available_limit_vnd,
            tx_type=tx.tx_type,
            merchant_raw=tx.merchant_raw,
            merchant_clean=tx.merchant_clean,
            category=tx.category,
            note=tx.note,
            dedup_key=dedup_key,
            is_manual=False,
        )
        if not inserted or tx_id is None:
            return ProcessResult(status="duplicate", raw_email_id=email_id, reason="dedup_key_exists")

        await self._repo.upsert_credit_card(
            card_last4=tx.card_last4,
            card_brand=tx.card_brand,
            default_statement_day=self._default_statement_day,
            default_budget_vnd=self._default_monthly_budget_vnd,
        )
        saved_tx = await self._repo.get_transaction(tx_id)
        return ProcessResult(status="inserted", transaction=saved_tx, raw_email_id=email_id)
