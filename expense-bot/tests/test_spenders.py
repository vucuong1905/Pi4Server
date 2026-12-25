"""Unit and integration tests for shared-card multi-user mode and spender split."""

from __future__ import annotations

from pathlib import Path

import aiosqlite
import pytest

from expense_bot.bot.app import build_application
from expense_bot.bot.keyboards import tx_action_keyboard
from expense_bot.config import Settings
from expense_bot.db.database import Database
from expense_bot.db.migrations import init_db
from expense_bot.db.repo import ExpenseRepository
from expense_bot.reports.formatter import (
    export_transactions_csv,
    format_instant_alert,
    format_period_report,
)
from expense_bot.spenders import parse_spender_alias


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("oc", "oc"),
        ("Ốc", "oc"),
        ("primary", "oc"),
        ("ech", "ech"),
        ("Ếch", "ech"),
        ("partner", "ech"),
        ("ban gai", "ech"),
        ("chung", "shared"),
        ("Dùng chung", "shared"),
        ("shared", "shared"),
        ("both", "shared"),
        ("khongro", None),
        ("", None),
    ],
)
def test_parse_spender_alias(raw: str, expected: str | None) -> None:
    assert parse_spender_alias(raw) == expected


def test_settings_multi_user_targets() -> None:
    s_single = Settings(telegram_allowed_user_id=111)
    assert s_single.get_allowed_user_ids() == {111}
    assert s_single.get_notification_chat_ids() == [111]

    s_two_dms = Settings(telegram_allowed_user_id=111, telegram_partner_user_id=222)
    assert s_two_dms.get_allowed_user_ids() == {111, 222}
    assert s_two_dms.get_notification_chat_ids() == [111, 222]

    s_group = Settings(
        telegram_allowed_user_id=111,
        telegram_partner_user_id=222,
        telegram_report_chat_id=-100999888,
    )
    assert s_group.get_allowed_user_ids() == {111, 222}
    assert s_group.get_notification_chat_ids() == [-100999888]


async def test_legacy_db_migration_adds_spender_and_tx_messages(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute(
            """
            CREATE TABLE transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email_id INTEGER,
                tx_code TEXT,
                card_brand TEXT NOT NULL DEFAULT '',
                card_last4 TEXT NOT NULL DEFAULT '',
                tx_time TEXT NOT NULL,
                amount_vnd INTEGER NOT NULL,
                original_amount REAL,
                original_currency TEXT NOT NULL DEFAULT 'VND',
                available_limit_vnd INTEGER,
                tx_type TEXT NOT NULL,
                merchant_raw TEXT NOT NULL,
                merchant_clean TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'khac',
                note TEXT NOT NULL DEFAULT '',
                dedup_key TEXT NOT NULL UNIQUE,
                is_manual INTEGER NOT NULL DEFAULT 0,
                notified_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            INSERT INTO transactions
                (tx_time, amount_vnd, tx_type, merchant_raw, merchant_clean, category, dedup_key, created_at)
            VALUES ('2026-12-20T10:00:00+07:00', 50000, 'purchase', 'GS25', 'GS25', 'sieu_thi', 'k1', '2026-12-20T10:00:00+00:00')
            """
        )
        await conn.commit()

        await init_db(conn)
        conn.row_factory = aiosqlite.Row
        async with conn.execute("SELECT spender FROM transactions WHERE dedup_key = 'k1'") as cur:
            row = await cur.fetchone()
        assert row is not None
        assert row["spender"] == "shared"

        async with conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='tx_messages'"
        ) as cur:
            assert (await cur.fetchone()) is not None


async def test_repo_by_spender_summary_filters_and_tx_messages(tmp_path: Path) -> None:
    db = Database(tmp_path / "spenders.db")
    await db.connect()
    try:
        repo = ExpenseRepository(db.conn)
        tx1, _ = await repo.insert_transaction(
            email_id=None,
            tx_code="t1",
            card_brand="JCB",
            card_last4="9999",
            tx_time="2026-12-24T10:00:00+07:00",
            amount_vnd=100_000,
            original_amount=100_000.0,
            original_currency="VND",
            available_limit_vnd=None,
            tx_type="purchase",
            merchant_raw="HIGHLANDS",
            merchant_clean="Highlands",
            category="an_uong",
            note="",
            dedup_key="d1",
            spender="oc",
        )
        tx2, _ = await repo.insert_transaction(
            email_id=None,
            tx_code="t2",
            card_brand="JCB",
            card_last4="9999",
            tx_time="2026-12-24T11:00:00+07:00",
            amount_vnd=200_000,
            original_amount=200_000.0,
            original_currency="VND",
            available_limit_vnd=None,
            tx_type="purchase",
            merchant_raw="CGV",
            merchant_clean="CGV",
            category="giai_tri",
            note="",
            dedup_key="d2",
            spender="ech",
        )
        tx3, _ = await repo.insert_transaction(
            email_id=None,
            tx_code="t3",
            card_brand="JCB",
            card_last4="9999",
            tx_time="2026-12-24T12:00:00+07:00",
            amount_vnd=15_001,
            original_amount=15_001.0,
            original_currency="VND",
            available_limit_vnd=None,
            tx_type="purchase",
            merchant_raw="WINMART",
            merchant_clean="WinMart",
            category="sieu_thi",
            note="",
            dedup_key="d3",
        )
        await repo.insert_transaction(
            email_id=None,
            tx_code="t4",
            card_brand="JCB",
            card_last4="9999",
            tx_time="2026-12-24T13:00:00+07:00",
            amount_vnd=20_000,
            original_amount=20_000.0,
            original_currency="VND",
            available_limit_vnd=None,
            tx_type="refund",
            merchant_raw="HIGHLANDS",
            merchant_clean="Highlands",
            category="an_uong",
            note="",
            dedup_key="d4",
            spender="oc",
        )
        await repo.insert_transaction(
            email_id=None,
            tx_code="t5",
            card_brand="JCB",
            card_last4="9999",
            tx_time="2026-12-24T14:00:00+07:00",
            amount_vnd=500_000,
            original_amount=500_000.0,
            original_currency="VND",
            available_limit_vnd=None,
            tx_type="card_payment",
            merchant_raw="THANH TOAN",
            merchant_clean="Thanh toán",
            category="khac",
            note="",
            dedup_key="d5",
            spender="oc",
        )

        assert tx1 and tx2 and tx3
        await repo.save_tx_message(tx1, 111, 1001)
        await repo.save_tx_message(tx1, 222, 2002)
        assert sorted(await repo.get_tx_messages(tx1)) == [(111, 1001), (222, 2002)]

        start = "2026-12-01T00:00:00+07:00"
        end = "2026-12-31T23:59:59+07:00"
        summary = await repo.get_summary_in_range(start, end)
        assert summary.by_spender["oc"].net_vnd == 80_000
        assert summary.by_spender["ech"].net_vnd == 200_000
        assert summary.by_spender["shared"].net_vnd == 15_001
        assert summary.net_spend == 295_001

        ech_txs = await repo.get_transactions_in_range(start, end, spender="ech")
        assert len(ech_txs) == 1
        assert ech_txs[0]["merchant_clean"] == "CGV"

        # Verify exact 50/50 split rounding (80000 + 7500 = 87500, 200000 + 7501 = 207501, sum = 295001)
        all_txs = await repo.get_transactions_in_range(start, end)
        report = format_period_report("KỲ SAO KÊ", all_txs, summary)
        assert "Theo người chi:" in report
        assert "🐚 Ốc (riêng): <b>80.000đ</b>" in report
        assert "🐸 Ếch (riêng): <b>200.000đ</b>" in report
        assert "💑 Dùng chung: <b>15.001đ</b>" in report
        assert "87.500đ" in report
        assert "207.501đ" in report
        assert f"• 🐸 #{tx2}" in report

        alert = format_instant_alert(
            all_txs[0],
            today_net=295_001,
            cycle_net=295_001,
            budget_vnd=15_000_000,
        )
        assert "👤 Người chi: <b>🐚 Ốc</b> <i>(tính riêng)</i>" in alert

        csv_text = export_transactions_csv(all_txs).decode("utf-8-sig")
        assert "spender" in csv_text.splitlines()[0]
        assert ",oc," in csv_text
        assert ",ech," in csv_text
        assert ",shared," in csv_text
    finally:
        await db.close()


def test_tx_action_keyboard_spender_checkmark_and_tag_command(tmp_path: Path) -> None:
    kb_shared = tx_action_keyboard(12, "purchase", spender="shared")
    row_shared = [btn.text for btn in kb_shared.inline_keyboard[0]]
    assert row_shared == ["🐚 Ốc", "🐸 Ếch", "✓ 💑 Chung"]

    kb_ech = tx_action_keyboard(12, "purchase", spender="ech")
    row_ech = [btn.text for btn in kb_ech.inline_keyboard[0]]
    assert row_ech == ["🐚 Ốc", "✓ 🐸 Ếch", "💑 Chung"]
    assert kb_ech.inline_keyboard[0][1].callback_data == "set_sp:12:ech"

    settings = Settings(
        telegram_bot_token="123456:TESTTOKEN",
        telegram_allowed_user_id=111,
        telegram_partner_user_id=222,
        database_path=tmp_path / "bot.db",
    )
    app, _ = build_application(
        settings, Database(settings.database_path), None, None, start_idle_watcher=False
    )
    commands = set()
    for handler_list in app.handlers.values():
        for h in handler_list:
            if hasattr(h, "commands"):
                commands.update(h.commands)
    assert "tag" in commands
