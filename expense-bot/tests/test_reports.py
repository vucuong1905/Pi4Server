"""Tests for Telegram HTML report formatting, CSV export, and JobQueue scheduling."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from expense_bot.bot.app import build_application
from expense_bot.config import Settings
from expense_bot.db.database import Database
from expense_bot.db.repo import CategoryTotals, PeriodSummary
from expense_bot.reports.formatter import (
    export_transactions_csv,
    format_backfill_summary,
    format_instant_alert,
    format_period_report,
    format_vnd,
)


def test_format_vnd() -> None:
    assert format_vnd(0) == "0đ"
    assert format_vnd(14000) == "14.000đ"
    assert format_vnd(15000000) == "15.000.000đ"
    assert format_vnd(-20000) == "-20.000đ"


def test_instant_alert_html_escaping_and_fx() -> None:
    tx = {
        "id": 1,
        "tx_type": "purchase",
        "card_brand": "JCB",
        "card_last4": "9999",
        "tx_time": "2026-12-23T12:22:33+07:00",
        "amount_vnd": 0,
        "original_amount": 9.99,
        "original_currency": "USD",
        "merchant_clean": "WM+ <script>&Co",
        "merchant_raw": "WM+ <script>&Co",
        "category": "sieu_thi",
        "note": "A & B <test>",
    }
    text = format_instant_alert(
        tx,
        today_net=25500,
        cycle_net=1500000,
        budget_vnd=15000000,
        cycle_start=date(2026, 12, 21),
        cycle_end=date(2027, 1, 20),
    )
    assert "<script>" not in text
    assert "&lt;script&gt;&amp;Co" in text
    assert "A &amp; B &lt;test&gt;" in text
    assert "9.99 USD" in text
    assert "25.500đ" in text
    assert "10%" in text


def test_period_report_zero_and_populated() -> None:
    empty = format_period_report(
        "BÁO CÁO NGÀY",
        [],
        PeriodSummary(),
        budget_vnd=10_000_000,
        cycle_start=date(2026, 12, 21),
        cycle_end=date(2027, 1, 20),
        today=date(2026, 12, 23),
    )
    assert "0đ" in empty
    assert "Không có giao dịch" in empty

    txs = [
        {
            "tx_type": "purchase",
            "tx_time": "2026-12-23T10:00:00+07:00",
            "merchant_clean": "GS25",
            "category": "sieu_thi",
            "amount_vnd": 14000,
            "original_currency": "VND",
            "note": "",
        },
        {
            "tx_type": "refund",
            "tx_time": "2026-12-23T11:00:00+07:00",
            "merchant_clean": "Google",
            "category": "hoa_don",
            "amount_vnd": 20000,
            "original_currency": "VND",
            "note": "",
        },
    ]
    summary = PeriodSummary(
        total_purchase=14000,
        total_refund=20000,
        net_spend=-6000,
        tx_count=2,
        by_category={
            "sieu_thi": CategoryTotals(net_vnd=14000, count=1),
            "hoa_don": CategoryTotals(net_vnd=-20000, count=1),
        },
    )
    report = format_period_report("BÁO CÁO NGÀY", txs, summary, failed_count=1)
    assert "-6.000đ" in report
    assert "Hoàn tiền: +20.000đ" in report
    assert "/failed" in report


def test_backfill_summary_and_csv_bom() -> None:
    txs = [
        {
            "id": 1,
            "tx_time": "2026-12-22T13:09:00+07:00",
            "tx_type": "purchase",
            "amount_vnd": 11500,
            "original_amount": 11500.0,
            "original_currency": "VND",
            "card_brand": "JCB",
            "card_last4": "9999",
            "merchant_clean": "WinMart+",
            "merchant_raw": "WM+ HNI",
            "category": "sieu_thi",
            "note": "nước suối",
            "tx_code": "222233334444",
            "is_manual": 0,
        }
    ]
    summary_text = format_backfill_summary(txs, failed_count=0)
    assert "1 giao dịch" in summary_text
    assert "WinMart+" in summary_text
    assert "11.500đ" in summary_text

    csv_bytes = export_transactions_csv(txs)
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    decoded = csv_bytes.decode("utf-8-sig")
    assert "nước suối" in decoded
    assert "WinMart+" in decoded


def test_application_job_queue_daily_timezone(tmp_path: Path) -> None:
    settings = Settings(
        telegram_bot_token="123456:TESTTOKEN",
        telegram_allowed_user_id=987654321,
        gmail_email="test@example.com",
        gmail_app_password="abcd efgh ijkl mnop",
        daily_report_time="21:30",
        timezone="Asia/Ho_Chi_Minh",
        database_path=tmp_path / "bot.db",
    )
    assert settings.gmail_app_password == "abcdefghijklmnop"
    db = Database(settings.database_path)
    app, _ = build_application(settings, db, None, None, start_idle_watcher=False)
    daily_jobs = app.job_queue.get_jobs_by_name("daily_expense_report")
    poll_jobs = app.job_queue.get_jobs_by_name("imap_poll_fallback")
    assert len(daily_jobs) == 1
    assert len(poll_jobs) == 1
    trigger = daily_jobs[0].job.trigger
    assert str(trigger.timezone) == str(ZoneInfo("Asia/Ho_Chi_Minh"))


def test_normalized_telegram_base_url() -> None:
    assert Settings(telegram_api_base_url="").normalized_telegram_base_url() is None
    assert (
        Settings(telegram_api_base_url="https://x.workers.dev").normalized_telegram_base_url()
        == "https://x.workers.dev/bot"
    )
    assert (
        Settings(telegram_api_base_url="https://x.workers.dev/").normalized_telegram_base_url()
        == "https://x.workers.dev/bot"
    )
    assert (
        Settings(telegram_api_base_url="https://x.workers.dev/bot/").normalized_telegram_base_url()
        == "https://x.workers.dev/bot"
    )


def test_build_application_with_base_url_and_proxies(tmp_path: Path) -> None:
    base_kwargs = {
        "telegram_bot_token": "123456:TESTTOKEN",
        "telegram_allowed_user_id": 987654321,
        "gmail_email": "test@example.com",
        "gmail_app_password": "abcd efgh ijkl mnop",
        "database_path": tmp_path / "bot.db",
    }

    s_base = Settings(**base_kwargs, telegram_api_base_url="https://x.workers.dev")
    app_base, _ = build_application(
        s_base,
        Database(s_base.database_path),
        None,
        None,
        start_idle_watcher=False,
    )
    assert app_base.bot.base_url == "https://x.workers.dev/bot123456:TESTTOKEN"

    for proxy_url in ("http://127.0.0.1:7890", "socks5://127.0.0.1:1080"):
        s_proxy = Settings(**base_kwargs, telegram_proxy_url=proxy_url)
        app_proxy, _ = build_application(
            s_proxy,
            Database(s_proxy.database_path),
            None,
            None,
            start_idle_watcher=False,
        )
        assert app_proxy.bot is not None
