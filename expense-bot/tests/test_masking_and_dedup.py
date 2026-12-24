"""Tests for PII masking, deduplication, and rule priority protection."""

from __future__ import annotations

from pathlib import Path

from expense_bot.db.database import Database
from expense_bot.db.repo import ExpenseRepository
from expense_bot.mail.cleaner import html_to_clean_text, mask_pii, parse_raw_eml
from expense_bot.parser.pipeline import ExpensePipeline

FIXTURES = Path(__file__).parent / "fixtures"


def test_mask_pii_strips_sensitive_vpbank_fields() -> None:
    msg = parse_raw_eml((FIXTURES / "vpbank_purchase_gs25.eml").read_bytes())
    clean = html_to_clean_text(msg.html_body)
    masked = mask_pii(clean)

    assert "NGUYEN VAN A" not in masked
    assert "25,000,000" not in masked
    assert "111122223333" not in masked
    assert "[REDACTED_NAME]" in masked
    assert "[REDACTED_LIMIT]" in masked
    assert "[REDACTED_TX_CODE]" in masked
    # Non-sensitive transaction facts should remain intact for LLM parsing.
    assert "- 14,000 VND" in masked
    assert "GS25 VN0123 HCM" in masked


def test_mask_pii_inline_labels_cards_phone_email() -> None:
    raw = (
        "Kính gửi Trần Văn Mẫu\n"
        "Hạn mức còn lại: 18,500,000 VND\n"
        "Mã giao dịch: 555566667777\n"
        "Số thẻ: 4111 2222 3333 4444\n"
        "Liên hệ: test@example.com hoặc 0912345678\n"
    )
    masked = mask_pii(raw)
    assert "Trần Văn Mẫu" not in masked
    assert "18,500,000" not in masked
    assert "555566667777" not in masked
    assert "4111 2222 3333" not in masked
    assert "****4444" in masked
    assert "test@example.com" not in masked
    assert "0912345678" not in masked


async def test_dedup_by_message_id_and_tx_code(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    await db.connect()
    try:
        repo = ExpenseRepository(db.conn)
        pipeline = ExpensePipeline(repo, llm_client=None)

        raw_bytes = (FIXTURES / "vpbank_purchase_gs25.eml").read_bytes()
        msg1 = parse_raw_eml(raw_bytes)
        r1 = await pipeline.process_email(msg1)
        assert r1.status == "inserted"

        # Same Message-ID -> duplicate
        r2 = await pipeline.process_email(msg1)
        assert r2.status == "duplicate"
        assert r2.reason == "message_id_exists"

        # Different Message-ID, same tx_code -> duplicate by dedup_key
        msg3 = parse_raw_eml(raw_bytes.replace(b"fixture-gs25-001", b"fixture-gs25-copy"))
        r3 = await pipeline.process_email(msg3)
        assert r3.status == "duplicate"
        assert r3.reason == "dedup_key_exists"
    finally:
        await db.close()


async def test_user_rule_not_overwritten_by_llm(tmp_path: Path) -> None:
    db = Database(tmp_path / "rules.db")
    await db.connect()
    try:
        repo = ExpenseRepository(db.conn)
        saved_user = await repo.upsert_category_rule(
            pattern="HIGHLANDS",
            alias="Highlands Coffee",
            category="giai_tri",
            source="user",
        )
        assert saved_user is True

        overwritten = await repo.upsert_category_rule(
            pattern="HIGHLANDS",
            alias="Highlands Other",
            category="an_uong",
            source="llm",
        )
        assert overwritten is False

        matched = await repo.find_matching_rule("HIGHLANDS COFFEE HCM")
        assert matched is not None
        assert matched["category"] == "giai_tri"
        assert matched["source"] == "user"
        assert matched["merchant_alias"] == "Highlands Coffee"
    finally:
        await db.close()
