"""Unit and integration tests for VPBank Z JCB cashback rules and reporting."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from expense_bot.bot.app import build_application
from expense_bot.cashback import (
    calculate_cashback_summary,
    estimate_tx_cashback,
    is_excluded_merchant,
)
from expense_bot.config import Settings
from expense_bot.db.database import Database
from expense_bot.db.migrations import init_db
from expense_bot.db.repo import CategoryTotals, PeriodSummary
from expense_bot.reports.formatter import (
    format_cashback_report,
    format_instant_alert,
    format_period_report,
)


def _tx(
    tx_id: int,
    *,
    category: str,
    amount_vnd: int,
    tx_type: str = "purchase",
    merchant_raw: str = "MERCHANT",
    merchant_clean: str | None = None,
    is_manual: int = 0,
    tx_time: str = "2026-10-15T12:00:00+07:00",
) -> dict[str, Any]:
    return {
        "id": tx_id,
        "category": category,
        "amount_vnd": amount_vnd,
        "tx_type": tx_type,
        "merchant_raw": merchant_raw,
        "merchant_clean": merchant_clean or merchant_raw,
        "is_manual": is_manual,
        "original_currency": "VND",
        "tx_time": tx_time,
        "note": "",
    }


def test_pdf_worked_example_cashback_summary() -> None:
    """Reproduces the exact official example on page 6 of VPBank Z JCB 10/2026 terms."""
    txs = [
        _tx(1, category="an_uong", amount_vnd=1_800_000, merchant_raw="NHA HANG ABC"),
        _tx(2, category="giai_tri", amount_vnd=3_000_000, merchant_raw="CGV CINEMAS"),
        _tx(3, category="giai_tri", amount_vnd=1_000_000, merchant_raw="CALIFORNIA FITNESS"),
        _tx(4, category="di_chuyen", amount_vnd=1_000_000, merchant_raw="GRAB CAR"),
        _tx(5, category="di_chuyen", amount_vnd=2_000_000, merchant_raw="GRABFOOD"),
        _tx(6, category="khac", amount_vnd=5_000_000, merchant_raw="SHOP KHAC"),
    ]
    summary = calculate_cashback_summary(txs)

    assert summary.by_category["an_uong"].eligible_spend_vnd == 1_800_000
    assert summary.by_category["an_uong"].raw_cashback_vnd == 270_000
    assert summary.by_category["an_uong"].capped_cashback_vnd == 270_000

    assert summary.by_category["giai_tri"].eligible_spend_vnd == 4_000_000
    assert summary.by_category["giai_tri"].raw_cashback_vnd == 600_000
    assert summary.by_category["giai_tri"].capped_cashback_vnd == 500_000
    assert summary.by_category["giai_tri"].remaining_cap_vnd == 0

    assert summary.by_category["di_chuyen"].eligible_spend_vnd == 3_000_000
    assert summary.by_category["di_chuyen"].raw_cashback_vnd == 450_000
    assert summary.by_category["di_chuyen"].capped_cashback_vnd == 450_000

    assert summary.sum_category_cashback_vnd == 1_220_000
    assert summary.total_cashback_vnd == 1_000_000
    assert summary.total_remaining_cap_vnd == 0
    assert summary.excluded_tx_count == 0
    assert summary.excluded_spend_vnd == 0
    assert summary.reached_redeem_min is True


def test_exclusions_and_refunds() -> None:
    assert is_excluded_merchant("VI MOMO HCM")
    assert is_excluded_merchant("ZALOPAY TOPUP")
    assert is_excluded_merchant("VNPAY QR")
    assert is_excluded_merchant("VPBANK NEO BILL")
    assert is_excluded_merchant("PAYPAL *STORE")
    assert is_excluded_merchant("TRẢ GÓP THẺ")
    assert is_excluded_merchant("RÚT TIỀN ATM")
    assert is_excluded_merchant("NỘP THUẾ")
    assert not is_excluded_merchant("HIGHLANDS COFFEE")

    txs = [
        # Manual cash inside an_uong -> excluded
        _tx(1, category="an_uong", amount_vnd=100_000, is_manual=1, merchant_raw="Com trua"),
        # E-wallets inside eligible categories -> excluded
        _tx(2, category="an_uong", amount_vnd=200_000, merchant_raw="VI MOMO COFFEE"),
        _tx(3, category="di_chuyen", amount_vnd=150_000, merchant_raw="ZALOPAY GRAB"),
        _tx(4, category="an_uong", amount_vnd=120_000, merchant_raw="VNPAY REST"),
        _tx(5, category="giai_tri", amount_vnd=80_000, merchant_raw="VPBANK NEO GAME"),
        _tx(6, category="giai_tri", amount_vnd=90_000, merchant_raw="PAYPAL *MUSIC"),
        # Non-spend / fee / repayment
        _tx(7, category="phi_ngan_hang", amount_vnd=50_000, tx_type="fee_interest", merchant_raw="PHI THUONG NIEN"),
        _tx(8, category="khac", amount_vnd=5_000_000, tx_type="card_payment", merchant_raw="TRA NO"),
        _tx(9, category="an_uong", amount_vnd=300_000, tx_type="ignored", merchant_raw="IGNORED"),
        # Eligible purchase + refund in an_uong (refund > purchase clamps to 0)
        _tx(10, category="an_uong", amount_vnd=200_000, merchant_raw="PHUC LONG"),
        _tx(11, category="an_uong", amount_vnd=250_000, tx_type="refund", merchant_raw="PHUC LONG"),
        # Eligible purchase in di_chuyen
        _tx(12, category="di_chuyen", amount_vnd=100_000, merchant_raw="XANH SM"),
    ]
    summary = calculate_cashback_summary(txs)

    assert summary.by_category["an_uong"].eligible_spend_vnd == 0
    assert summary.by_category["an_uong"].capped_cashback_vnd == 0
    assert summary.by_category["an_uong"].excluded_spend_vnd == 420_000

    assert summary.by_category["di_chuyen"].eligible_spend_vnd == 100_000
    assert summary.by_category["di_chuyen"].capped_cashback_vnd == 15_000
    assert summary.by_category["di_chuyen"].excluded_spend_vnd == 150_000

    assert summary.by_category["giai_tri"].eligible_spend_vnd == 0
    assert summary.by_category["giai_tri"].excluded_spend_vnd == 170_000

    # Excluded = 100k + 200k + 150k + 120k + 80k + 90k + 50k (fee) = 790k across 7 txs
    assert summary.excluded_tx_count == 7
    assert summary.excluded_spend_vnd == 790_000
    assert summary.total_cashback_vnd == 15_000
    assert summary.reached_redeem_min is False


def test_marginal_estimate_tx_cashback_caps() -> None:
    # Stateless estimate
    stateless = estimate_tx_cashback(_tx(1, category="an_uong", amount_vnd=200_000))
    assert stateless.eligible is True
    assert stateless.amount_vnd == 30_000
    assert stateless.rate_pct == 15

    # Partial category cap crossover (already earned 450k from 3M; new 1M earns only 50k more)
    existing_cat = [_tx(1, category="an_uong", amount_vnd=3_000_000, merchant_raw="RESTAURANT")]
    crossover_tx = _tx(2, category="an_uong", amount_vnd=1_000_000, merchant_raw="HIGHLANDS")
    cross_est = estimate_tx_cashback(crossover_tx, existing_cat)
    assert cross_est.amount_vnd == 50_000

    # Already hit 500k category cap
    capped_cat = [*existing_cat, _tx(2, category="an_uong", amount_vnd=500_000, merchant_raw="CAFE")]
    after_cat_cap = estimate_tx_cashback(
        _tx(3, category="an_uong", amount_vnd=200_000, merchant_raw="BAKERY"),
        capped_cat,
    )
    assert after_cat_cap.amount_vnd == 0
    assert "500.000đ" in after_cat_cap.reason

    # Already hit 1,000,000đ total cycle cap across two other categories
    cycle_full = [
        _tx(1, category="an_uong", amount_vnd=4_000_000, merchant_raw="RESTAURANT"),
        _tx(2, category="giai_tri", amount_vnd=4_000_000, merchant_raw="CGV"),
    ]
    after_cycle_cap = estimate_tx_cashback(
        _tx(3, category="di_chuyen", amount_vnd=200_000, merchant_raw="GRAB"),
        cycle_full,
    )
    assert after_cycle_cap.amount_vnd == 0
    assert "1.000.000đ" in after_cycle_cap.reason

    # Refund message
    refund_est = estimate_tx_cashback(_tx(9, category="an_uong", amount_vnd=50_000, tx_type="refund"))
    assert refund_est.eligible is True
    assert refund_est.amount_vnd == 0
    assert "trừ ngược" in refund_est.reason


async def test_migration_updates_default_rules_and_preserves_user_rules(tmp_path: Path) -> None:
    db = Database(tmp_path / "migrate.db")
    await db.connect()
    try:
        # Simulate older DB state where GRABFOOD was 'an_uong' (default) and KFC was customized by user.
        await db.conn.execute(
            "UPDATE category_rules SET category = 'an_uong' WHERE merchant_pattern = 'GRABFOOD' AND source = 'default'"
        )
        await db.conn.execute(
            """
            UPDATE category_rules
            SET category = 'khac', source = 'user', merchant_alias = 'KFC Custom'
            WHERE merchant_pattern = 'KFC'
            """
        )
        await db.conn.commit()

        # Re-run migrations as on bot restart.
        await init_db(db.conn)

        async with db.conn.execute(
            "SELECT category, source FROM category_rules WHERE merchant_pattern = 'GRABFOOD'"
        ) as cur:
            grab_row = await cur.fetchone()
        assert grab_row["category"] == "di_chuyen"
        assert grab_row["source"] == "default"

        async with db.conn.execute(
            "SELECT category, source, merchant_alias FROM category_rules WHERE merchant_pattern = 'KFC'"
        ) as cur:
            kfc_row = await cur.fetchone()
        assert kfc_row["category"] == "khac"
        assert kfc_row["source"] == "user"
        assert kfc_row["merchant_alias"] == "KFC Custom"
    finally:
        await db.close()


def test_cashback_reports_and_command_registration(tmp_path: Path) -> None:
    txs = [
        _tx(1, category="an_uong", amount_vnd=1_000_000, merchant_raw="HIGHLANDS"),
        _tx(2, category="an_uong", amount_vnd=100_000, is_manual=1, merchant_raw="Com bui"),
        _tx(3, category="sieu_thi", amount_vnd=50_000, merchant_raw="GS25"),
    ]
    summary = PeriodSummary(
        total_purchase=1_150_000,
        net_spend=1_150_000,
        tx_count=3,
        by_category={
            "an_uong": CategoryTotals(net_vnd=1_100_000, count=2),
            "sieu_thi": CategoryTotals(net_vnd=50_000, count=1),
        },
    )
    daily_cb = calculate_cashback_summary(txs, apply_caps=False)
    daily_text = format_period_report("BÁO CÁO NGÀY", txs, summary, cashback=daily_cb)
    assert "Hoàn ~<b>150.000đ</b>" in daily_text
    assert "0% hoàn" in daily_text

    cycle_cb = calculate_cashback_summary(txs, apply_caps=True)
    cycle_text = format_period_report(
        "KỲ SAO KÊ",
        txs,
        summary,
        cashback=cycle_cb,
        show_cashback_caps=True,
    )
    assert "150.000đ</b> / 500.000đ" in cycle_text
    assert "Hoàn tiền dự kiến (VPBank Z JCB):" in cycle_text
    assert "/cashback" in cycle_text

    cb_report = format_cashback_report(
        cycle_cb,
        cycle_start=date(2026, 11, 27),
        cycle_end=date(2026, 12, 26),
        today=date(2026, 12, 24),
    )
    assert "Ăn uống" in cb_report
    assert "Di chuyển &amp; Đặt đồ ăn" in cb_report
    assert "Giải trí &amp; Fitness" in cb_report
    assert "Còn thiếu <b>350.000đ</b>" in cb_report
    assert "1.000.000đ" in cb_report

    alert_tx = _tx(1, category="an_uong", amount_vnd=100_000, merchant_raw="A & <B>")
    alert_text = format_instant_alert(
        alert_tx,
        today_net=100_000,
        cycle_net=1_150_000,
        budget_vnd=15_000_000,
        tx_cashback=estimate_tx_cashback(alert_tx, txs),
        cycle_cashback=cycle_cb,
    )
    assert "+15.000đ" in alert_text
    assert "150.000đ</b> / 1.000.000đ" in alert_text
    assert "A &amp; &lt;B&gt;" in alert_text

    settings = Settings(
        telegram_bot_token="123456:TESTTOKEN",
        telegram_allowed_user_id=987654321,
        gmail_email="test@example.com",
        gmail_app_password="abcd efgh ijkl mnop",
        database_path=tmp_path / "bot.db",
    )
    assert settings.default_statement_day == 26
    app, _ = build_application(settings, Database(settings.database_path), None, None, start_idle_watcher=False)
    commands = set()
    for handler_list in app.handlers.values():
        for h in handler_list:
            if hasattr(h, "commands"):
                commands.update(h.commands)
    assert "cashback" in commands


def test_default_spend_limits_aliases_and_statuses() -> None:
    from expense_bot.cashback import (
        DEFAULT_CATEGORY_SPEND_LIMITS_VND,
        TOTAL_CYCLE_SPEND_CAP_VND,
        parse_cashback_category_alias,
    )

    assert DEFAULT_CATEGORY_SPEND_LIMITS_VND == {
        "an_uong": 3_333_334,
        "di_chuyen": 3_333_334,
        "giai_tri": 3_333_334,
    }
    assert TOTAL_CYCLE_SPEND_CAP_VND == 6_666_667

    assert parse_cashback_category_alias("an_uong") == "an_uong"
    assert parse_cashback_category_alias("Ăn uống") == "an_uong"
    assert parse_cashback_category_alias("cafe") == "an_uong"
    assert parse_cashback_category_alias("di-chuyen") == "di_chuyen"
    assert parse_cashback_category_alias("Đặt đồ ăn") == "di_chuyen"
    assert parse_cashback_category_alias("Di chuyển & Đặt đồ ăn") == "di_chuyen"
    assert parse_cashback_category_alias("grab") == "di_chuyen"
    assert parse_cashback_category_alias("giai tri") == "giai_tri"
    assert parse_cashback_category_alias("gym") == "giai_tri"
    assert parse_cashback_category_alias("unknown_cat") is None

    # ok (<80%), warning (80%-99%), reached at 3,333,333 (rounding cap boundary)
    s_ok_warn_reach = calculate_cashback_summary(
        [
            _tx(1, category="an_uong", amount_vnd=1_000_000),
            _tx(2, category="di_chuyen", amount_vnd=2_700_000),  # ~81%
            _tx(3, category="giai_tri", amount_vnd=3_333_333),  # raw_cb = 500,000 exact cap
        ]
    )
    assert s_ok_warn_reach.by_category["an_uong"].limit_status == "ok"
    assert s_ok_warn_reach.by_category["di_chuyen"].limit_status == "warning"
    assert s_ok_warn_reach.by_category["giai_tri"].limit_status == "reached"
    assert s_ok_warn_reach.by_category["giai_tri"].remaining_spend_limit_vnd == 0
    assert s_ok_warn_reach.by_category["giai_tri"].remaining_cap_vnd == 0

    # exact 3,333,334 reached
    s_exact = calculate_cashback_summary([_tx(1, category="an_uong", amount_vnd=3_333_334)])
    assert s_exact.by_category["an_uong"].limit_status == "reached"
    assert s_exact.by_category["an_uong"].over_spend_limit_vnd == 0

    # exceeded category does NOT artificially eat remaining cycle spend allowance
    s_exceed = calculate_cashback_summary([_tx(1, category="giai_tri", amount_vnd=5_000_000)])
    assert s_exceed.by_category["giai_tri"].limit_status == "exceeded"
    assert s_exceed.by_category["giai_tri"].over_spend_limit_vnd == 1_666_666
    assert s_exceed.total_eligible_spend_vnd == 5_000_000
    assert s_exceed.total_cashback_vnd == 500_000
    assert s_exceed.total_remaining_cap_vnd == 500_000
    assert s_exceed.total_remaining_spend_to_cap_vnd == 3_333_334


def test_spend_limit_formatters_all_states() -> None:
    from expense_bot.reports.formatter import (
        format_budget_report,
        format_cashback_limits_compact,
    )

    txs_ok = [_tx(1, category="an_uong", amount_vnd=500_000)]
    cb_ok = calculate_cashback_summary(txs_ok)
    alert_ok = format_instant_alert(
        txs_ok[0], today_net=500_000, cycle_net=500_000, budget_vnd=15_000_000, cycle_cashback=cb_ok
    )
    assert "🎯 Hạn mức" in alert_ok
    assert "500.000đ</b> / 3.333.334đ" in alert_ok

    txs_warn = [_tx(1, category="an_uong", amount_vnd=2_800_000)]
    cb_warn = calculate_cashback_summary(txs_warn)
    alert_warn = format_instant_alert(
        txs_warn[0], today_net=2_800_000, cycle_net=2_800_000, budget_vnd=15_000_000, cycle_cashback=cb_warn
    )
    assert "⚠️ <b>Sắp chạm hạn mức" in alert_warn
    assert "chỉ còn 533.334đ" in alert_warn

    txs_reach = [_tx(1, category="an_uong", amount_vnd=3_333_334)]
    cb_reach = calculate_cashback_summary(txs_reach)
    alert_reach = format_instant_alert(
        txs_reach[0], today_net=3_333_334, cycle_net=3_333_334, budget_vnd=15_000_000, cycle_cashback=cb_reach
    )
    assert "🛑 <b>Chạm hạn mức" in alert_reach
    assert "chi thêm 0%" in alert_reach

    txs_exceed = [_tx(1, category="an_uong", amount_vnd=4_000_000)]
    cb_exceed = calculate_cashback_summary(txs_exceed)
    alert_exceed = format_instant_alert(
        txs_exceed[0], today_net=4_000_000, cycle_net=4_000_000, budget_vnd=15_000_000, cycle_cashback=cb_exceed
    )
    assert "🚨 <b>Vượt hạn mức" in alert_exceed
    assert "vượt 666.666đ" in alert_exceed
    assert "phần vượt 0%" in alert_exceed

    # Total cycle cap reached while new transaction's own category is still "ok"
    txs_cycle_full = [
        _tx(1, category="an_uong", amount_vnd=3_500_000),
        _tx(2, category="giai_tri", amount_vnd=3_500_000),
        _tx(3, category="di_chuyen", amount_vnd=100_000),
    ]
    cb_full = calculate_cashback_summary(txs_cycle_full)
    alert_full = format_instant_alert(
        txs_cycle_full[2],
        today_net=100_000,
        cycle_net=7_100_000,
        budget_vnd=15_000_000,
        cycle_cashback=cb_full,
    )
    assert "🎯 Hạn mức" in alert_full
    assert "Tổng hoàn tiền kỳ đã chạm trần 1.000.000đ" in alert_full

    # Custom lower limit shows custom annotation in budget & cashback reports
    cb_custom = calculate_cashback_summary(
        [_tx(1, category="an_uong", amount_vnd=2_000_000)],
        category_limits={"an_uong": 2_000_000},
    )
    assert cb_custom.by_category["an_uong"].limit_status == "reached"
    budget_text = format_budget_report(
        15_000_000,
        2_000_000,
        cb_custom,
        cycle_start=date(2026, 11, 27),
        cycle_end=date(2026, 12, 26),
    )
    assert "tùy chỉnh; trần 500k = 3.333.334đ" in budget_text
    assert "6.666.667đ" in budget_text

    cb_text = format_cashback_report(
        cb_custom,
        cycle_start=date(2026, 11, 27),
        cycle_end=date(2026, 12, 26),
        today=date(2026, 12, 24),
    )
    assert "tùy chỉnh; trần 500k = 3.333.334đ" in cb_text
    assert "Đạt hạn mức đã đặt!" in cb_text
    assert "Tổng chi 3 nhóm hoàn tiền:" in cb_text

    compact = format_cashback_limits_compact(cb_full)
    assert "Hạn mức 3 nhóm hoàn 15%" in compact
    assert "Tổng hoàn tiền kỳ đã chạm trần 1.000.000đ!" in compact

    period_text = format_period_report(
        "KỲ SAO KÊ",
        txs_exceed,
        PeriodSummary(
            total_purchase=4_000_000,
            net_spend=4_000_000,
            tx_count=1,
            by_category={"an_uong": CategoryTotals(net_vnd=4_000_000, count=1)},
        ),
        cashback=cb_exceed,
        show_cashback_caps=True,
    )
    assert "Hạn mức hoàn tiền: 4.000.000đ / 3.333.334đ" in period_text
    assert "Tổng chi 3 nhóm hoàn tiền: <b>4.000.000đ</b> / 6.666.667đ" in period_text


async def test_category_budgets_persistence_daily_report_and_cmd_budget(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from expense_bot.bot.handlers import cmd_budget

    db = Database(tmp_path / "budget.db")
    await db.connect()
    try:
        settings = Settings(
            telegram_bot_token="123456:TESTTOKEN",
            telegram_allowed_user_id=111222333,
            gmail_email="test@example.com",
            gmail_app_password="abcd efgh ijkl mnop",
            database_path=tmp_path / "budget.db",
        )
        from expense_bot.db.repo import ExpenseRepository

        repo = ExpenseRepository(db.conn)
        _, runtime = build_application(settings, db, repo, None, start_idle_watcher=False)

        assert await runtime.get_category_budgets() == {
            "an_uong": 3_333_334,
            "di_chuyen": 3_333_334,
            "giai_tri": 3_333_334,
        }

        await runtime.set_category_budget("an_uong", 2_500_000)
        assert (await runtime.get_category_budgets())["an_uong"] == 2_500_000

        await runtime.reset_category_budgets("an_uong")
        assert (await runtime.get_category_budgets())["an_uong"] == 3_333_334

        await repo.set_setting("tmp_key", "val")
        assert await repo.get_setting("tmp_key") == "val"
        await repo.delete_setting("tmp_key")
        assert await repo.get_setting("tmp_key") is None

        # Verify build_daily_report includes compact cashback limits footer
        daily = await runtime.build_daily_report(date(2026, 12, 24))
        assert "Hạn mức 3 nhóm hoàn 15%" in daily
        assert "3.333.334đ" in daily

        replies: list[str] = []

        class FakeMessage:
            async def reply_text(self, text: str, **kwargs: Any) -> None:
                replies.append(text)

        async def run_budget(args: list[str]) -> str:
            update = SimpleNamespace(
                effective_user=SimpleNamespace(id=111222333),
                message=FakeMessage(),
                callback_query=None,
            )
            context = SimpleNamespace(args=args, bot_data={"runtime": runtime})
            await cmd_budget(update, context)
            return replies[-1]

        out_view = await run_budget([])
        assert "HẠN MỨC CHI TIÊU KỲ SAO KÊ" in out_view
        assert "3.333.334đ" in out_view

        out_total = await run_budget(["12tr"])
        assert "12.000.000đ" in out_total
        assert await runtime.get_budget_vnd() == 12_000_000

        out_cat = await run_budget(["an_uong", "2.5tr"])
        assert "2.500.000đ" in out_cat
        assert (await runtime.get_category_budgets())["an_uong"] == 2_500_000

        out_multi = await run_budget(["an", "uong", "2tr"])
        assert "2.000.000đ" in out_multi
        assert (await runtime.get_category_budgets())["an_uong"] == 2_000_000

        out_over_warn = await run_budget(["di_chuyen", "4tr"])
        assert "4.000.000đ" in out_over_warn
        assert "không được hoàn thêm" in out_over_warn

        out_cat_info = await run_budget(["giai_tri"])
        assert "3.333.334đ" in out_cat_info

        out_reset_one = await run_budget(["an_uong", "reset"])
        assert "3.333.334đ" in out_reset_one
        assert (await runtime.get_category_budgets())["an_uong"] == 3_333_334
        assert (await runtime.get_category_budgets())["di_chuyen"] == 4_000_000

        out_reset_all = await run_budget(["reset"])
        assert "cả 3 nhóm" in out_reset_all
        assert (await runtime.get_category_budgets())["di_chuyen"] == 3_333_334

        out_bad = await run_budget(["abcxyz"])
        assert "Không hiểu tham số" in out_bad

        out_bad_cat = await run_budget(["khac", "1tr"])
        assert "Nhóm hoàn tiền không hợp lệ" in out_bad_cat
    finally:
        await db.close()

