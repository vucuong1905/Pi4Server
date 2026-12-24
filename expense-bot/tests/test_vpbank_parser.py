"""Unit tests for VPBank Tier-1 regex parser, VN amount parsing, and billing cycles."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from expense_bot.db.repo import compute_billing_cycle
from expense_bot.mail.cleaner import RawEmailMessage, html_to_clean_text, parse_raw_eml
from expense_bot.parser.pipeline import preview_email
from expense_bot.parser.vpbank_regex import (
    derive_merchant_pattern,
    is_vpbank_sender,
    parse_signed_amount,
    parse_vpbank_email,
)
from expense_bot.reports.formatter import parse_vn_amount

FIXTURES = Path(__file__).parent / "fixtures"


async def test_fixture_gs25_purchase() -> None:
    msg = parse_raw_eml((FIXTURES / "vpbank_purchase_gs25.eml").read_bytes())
    assert is_vpbank_sender(msg.sender)
    outcome = await preview_email(msg)
    assert outcome.status == "parsed"
    assert outcome.parse_tier == "regex"
    tx = outcome.transaction
    assert tx is not None
    assert tx.tx_type == "purchase"
    assert tx.amount_vnd == 14000
    assert tx.original_currency == "VND"
    assert tx.card_brand == "JCB"
    assert tx.card_last4 == "9999"
    assert tx.tx_code == "111122223333"
    assert tx.available_limit_vnd == 25000000
    assert tx.merchant_clean == "GS25"
    assert tx.category == "sieu_thi"


async def test_fixture_winmart_purchase() -> None:
    msg = parse_raw_eml((FIXTURES / "vpbank_purchase_winmart.eml").read_bytes())
    outcome = await preview_email(msg)
    assert outcome.status == "parsed"
    tx = outcome.transaction
    assert tx is not None
    assert tx.tx_type == "purchase"
    assert tx.amount_vnd == 11500
    assert tx.merchant_clean == "WinMart+"
    assert tx.category == "sieu_thi"
    assert tx.tx_code == "222233334444"


async def test_fixture_google_refund() -> None:
    msg = parse_raw_eml((FIXTURES / "vpbank_refund_google.eml").read_bytes())
    outcome = await preview_email(msg)
    assert outcome.status == "parsed"
    tx = outcome.transaction
    assert tx is not None
    assert tx.tx_type == "refund"
    assert tx.amount_vnd == 20000
    assert tx.merchant_clean == "Google"
    assert tx.tx_code == "333344445555"


async def test_fixture_card_payment() -> None:
    msg = parse_raw_eml((FIXTURES / "vpbank_card_payment.eml").read_bytes())
    outcome = await preview_email(msg)
    assert outcome.status == "parsed"
    tx = outcome.transaction
    assert tx is not None
    assert tx.tx_type == "card_payment"
    assert tx.amount_vnd == 5000000
    assert tx.tx_code == "444455556666"


async def test_fixture_promo_ignored() -> None:
    msg = parse_raw_eml((FIXTURES / "vpbank_promo_ignored.eml").read_bytes())
    outcome = await preview_email(msg)
    assert outcome.status == "ignored"
    assert outcome.transaction is None


def test_plain_text_fallback_and_foreign_currency_and_fee() -> None:
    tz = ZoneInfo("Asia/Ho_Chi_Minh")
    msg = RawEmailMessage(
        uid=10,
        message_id="<plain-fx@care.vpb.com.vn>",
        sender="VPBank <customercare@care.vpb.com.vn>",
        subject="VPBank thong bao bien dong so du",
        received_at=datetime(2026, 12, 23, 8, 0, tzinfo=tz),
        html_body="",
        text_body=(
            "Số tiền thay đổi: - 9.99 USD\n"
            "Nội dung: OPENAI CHATGPT\n"
            "Thời gian: 23/12/2026 07:59:10\n"
            "Thẻ: VISA *1234\n"
            "Mã giao dịch: 999988887777\n"
        ),
    )
    tx = parse_vpbank_email(msg, msg.text_body)
    assert tx is not None
    assert tx.original_currency == "USD"
    assert tx.original_amount == pytest.approx(9.99)
    assert tx.amount_vnd == 0
    assert tx.card_brand == "VISA"
    assert tx.card_last4 == "1234"
    assert tx.tx_type == "purchase"

    fee_msg = RawEmailMessage(
        uid=11,
        message_id="<plain-fee@care.vpb.com.vn>",
        sender="VPBank <customercare@care.vpb.com.vn>",
        subject="VPBank thong bao bien dong so du",
        received_at=datetime(2026, 12, 23, 9, 0, tzinfo=tz),
        html_body="",
        text_body=(
            "- 880,000 VND\n"
            "Số tiền thay đổi / Changed Amount\n"
            "PHI THUONG NIEN THE CHINH\n"
            "Nội dung / Transaction Content\n"
            "23/12/2026 09:00:00\n"
            "Thời gian / Time\n"
        ),
    )
    fee_tx = parse_vpbank_email(fee_msg, html_to_clean_text(fee_msg.html_body) or fee_msg.text_body)
    assert fee_tx is not None
    assert fee_tx.tx_type == "fee_interest"
    assert fee_tx.category == "phi_ngan_hang"
    assert fee_tx.amount_vnd == 880000


def test_parse_signed_amount_variants() -> None:
    assert parse_signed_amount("- 14,000 VND") == ("-", 14000, 14000.0, "VND")
    assert parse_signed_amount("+ 20,000 VND") == ("+", 20000, 20000.0, "VND")
    assert parse_signed_amount("- 1.250.000 VND") == ("-", 1250000, 1250000.0, "VND")
    sign, vnd, orig, cur = parse_signed_amount("- 1,234.56 USD")
    assert (sign, vnd, cur) == ("-", 0, "USD")
    assert orig == pytest.approx(1234.56)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("45k", 45000),
        ("45.5k", 45500),
        ("45,5k", 45500),
        ("1.5tr", 1500000),
        ("1,5m", 1500000),
        ("45000", 45000),
        ("45.000", 45000),
        ("45,000", 45000),
        ("200000đ", 200000),
        ("0", None),
        ("-500", None),
        ("abc", None),
    ],
)
def test_parse_vn_amount(raw: str, expected: int | None) -> None:
    assert parse_vn_amount(raw) == expected


def test_derive_merchant_pattern() -> None:
    assert derive_merchant_pattern("GS25 VN0123 HCM") == "GS25"
    assert derive_merchant_pattern("WM+ HNI N04 T1 ABC BTL") == "WM+ HNI N04 T1 ABC"
    assert derive_merchant_pattern("BB-GOOGLE A") == "BB-GOOGLE"
    assert derive_merchant_pattern("QUAN PHO HA NOI 88") == "QUAN PHO HA NOI"


def test_compute_billing_cycle_boundaries() -> None:
    assert compute_billing_cycle(date(2026, 12, 23), 20) == (
        date(2026, 12, 21),
        date(2027, 1, 20),
    )
    assert compute_billing_cycle(date(2026, 12, 20), 20) == (
        date(2026, 11, 21),
        date(2026, 12, 20),
    )
    # Leap year February
    assert compute_billing_cycle(date(2024, 3, 1), 28) == (
        date(2024, 2, 29),
        date(2024, 3, 28),
    )
    # Non-leap year February
    assert compute_billing_cycle(date(2025, 3, 1), 28) == (
        date(2025, 3, 1),
        date(2025, 3, 28),
    )
