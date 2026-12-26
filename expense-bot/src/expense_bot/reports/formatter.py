"""HTML-safe Telegram message formatters, VN amount parser, and CSV exporter."""

from __future__ import annotations

import csv
import html
import io
import re
from datetime import date, datetime
from typing import Any

from expense_bot.cashback import (
    REDEEM_MINIMUM_VND,
    TOTAL_CYCLE_CAP_VND,
    CashbackSummary,
    CategoryCashback,
    TxCashbackEstimate,
)
from expense_bot.categories import format_category, get_category
from expense_bot.db.repo import PeriodSummary, SpenderTotals
from expense_bot.spenders import SPENDER_ORDER, SpenderInfo, get_spender

_CSV_COLUMNS = (
    "id",
    "tx_time",
    "tx_type",
    "amount_vnd",
    "original_amount",
    "original_currency",
    "card_brand",
    "card_last4",
    "merchant_clean",
    "merchant_raw",
    "category",
    "spender",
    "note",
    "tx_code",
    "is_manual",
)

_AMOUNT_MULTIPLIERS = {
    "k": 1_000,
    "nghin": 1_000,
    "ngan": 1_000,
    "tr": 1_000_000,
    "trieu": 1_000_000,
    "m": 1_000_000,
}


def format_vnd(amount: int) -> str:
    """Format integer VND using Vietnamese dot separators, e.g. 14000 -> '14.000đ'."""
    sign = "-" if amount < 0 else ""
    digits = f"{abs(int(amount)):,}".replace(",", ".")
    return f"{sign}{digits}đ"


def format_tx_amount(tx: dict[str, Any]) -> str:
    """Format transaction amount including foreign currency when applicable."""
    currency = str(tx.get("original_currency") or "VND").upper()
    amount_vnd = int(tx.get("amount_vnd") or 0)
    orig = tx.get("original_amount")
    if currency != "VND" and orig is not None:
        orig_str = f"{float(orig):,.2f} {currency}"
        if amount_vnd > 0:
            return f"{format_vnd(amount_vnd)} ({orig_str})"
        return orig_str
    return format_vnd(amount_vnd)


def parse_vn_amount(raw: str) -> int | None:
    """Parse shorthand Vietnamese amounts like '45k', '45.5k', '1.5tr', '45.000đ'."""
    text = (raw or "").strip().lower().replace(" ", "")
    text = re.sub(r"(?:vnd|vnđ|đ|d)$", "", text)
    if not text:
        return None

    match = re.fullmatch(r"([0-9][0-9.,]*)(k|nghin|ngan|tr|trieu|m)?", text)
    if not match:
        return None

    num_str, unit = match.group(1), match.group(2)
    if unit:
        normalized = num_str.replace(",", ".")
        if normalized.count(".") > 1:
            return None
        try:
            value = float(normalized) * _AMOUNT_MULTIPLIERS[unit]
        except ValueError:
            return None
    else:
        digits = re.sub(r"[.,]", "", num_str)
        if not digits:
            return None
        value = int(digits)

    result = int(round(value))
    return result if result > 0 else None


def progress_bar(used: int, total: int, width: int = 10) -> str:
    """Render a compact unicode progress bar."""
    if total <= 0:
        return "░" * width
    ratio = max(0.0, min(1.0, used / total))
    filled = int(round(ratio * width))
    return "▓" * filled + "░" * (width - filled)


def _format_card_tag(tx: dict[str, Any]) -> str:
    if tx.get("is_manual"):
        return "Tiền mặt / Nhập tay"
    brand = str(tx.get("card_brand") or "").strip()
    last4 = str(tx.get("card_last4") or "").strip()
    if brand and last4:
        return f"VPBank {brand} *{last4}"
    if last4:
        return f"VPBank *{last4}"
    return "VPBank"


def _format_tx_time(tx_time_iso: str, fmt: str = "%H:%M (%d/%m)") -> str:
    try:
        dt = datetime.fromisoformat(tx_time_iso)
        return dt.strftime(fmt)
    except ValueError:
        return tx_time_iso


def _tx_header(tx_type: str) -> str:
    headers = {
        "purchase": "💳 GIAO DỊCH MỚI",
        "refund": "↩️ HOÀN TIỀN",
        "card_payment": "✅ THANH TOÁN DƯ NỢ THẺ",
        "fee_interest": "🏦 PHÍ / LÃI NGÂN HÀNG",
        "ignored": "🚫 ĐÃ BỎ QUA",
    }
    return headers.get(tx_type, "💳 GIAO DỊCH")


def _esc(value: Any) -> str:
    return html.escape(str(value or ""))


def format_category_limit_line(cb: CategoryCashback) -> str:
    """Format a single HTML-safe status line for a cashback category's spend limit."""
    cat_label = _esc(get_category(cb.category_key).display)
    spend = format_vnd(cb.eligible_spend_vnd)
    limit = format_vnd(cb.spend_limit_vnd)
    if cb.limit_status == "exceeded":
        cap_note = (
            f" — đủ trần hoàn {format_vnd(cb.cap_vnd)}, phần vượt 0%"
            if cb.remaining_cap_vnd == 0
            else ""
        )
        return (
            f"🚨 <b>Vượt hạn mức {cat_label}:</b> <b>{spend}</b> / {limit} "
            f"({cb.spend_limit_pct}%, vượt {format_vnd(cb.over_spend_limit_vnd)}{cap_note})"
        )
    if cb.limit_status == "reached":
        cap_note = (
            f" — đủ trần hoàn {format_vnd(cb.cap_vnd)}, chi thêm 0%"
            if cb.remaining_cap_vnd == 0
            else " — đạt hạn mức đã đặt"
        )
        return f"🛑 <b>Chạm hạn mức {cat_label}:</b> <b>{spend}</b> / {limit} (100%{cap_note})"
    if cb.limit_status == "warning":
        return (
            f"⚠️ <b>Sắp chạm hạn mức {cat_label}:</b> <b>{spend}</b> / {limit} "
            f"({cb.spend_limit_pct}%, chỉ còn {format_vnd(cb.remaining_spend_limit_vnd)})"
        )
    return (
        f"🎯 Hạn mức {cat_label}: <b>{spend}</b> / {limit} "
        f"({cb.spend_limit_pct}%, còn {format_vnd(cb.remaining_spend_limit_vnd)})"
    )


def format_instant_alert(
    tx: dict[str, Any],
    *,
    today_net: int,
    cycle_net: int,
    budget_vnd: int,
    cycle_start: date | None = None,
    cycle_end: date | None = None,
    tx_cashback: TxCashbackEstimate | None = None,
    cycle_cashback: CashbackSummary | None = None,
    spenders: dict[str, SpenderInfo] | None = None,
) -> str:
    """Format HTML instant Telegram notification card for a single transaction."""
    tx_type = str(tx.get("tx_type") or "purchase")
    header = _tx_header(tx_type)
    card_tag = _esc(_format_card_tag(tx))
    merchant = _esc(tx.get("merchant_clean") or tx.get("merchant_raw") or "Không rõ")
    cat_key = str(tx.get("category") or "khac")
    cat_label = _esc(format_category(cat_key))
    amount_text = _esc(format_tx_amount(tx))
    sign_prefix = "+" if tx_type in ("refund", "card_payment") else "-"
    time_text = _esc(_format_tx_time(str(tx.get("tx_time") or "")))
    spender_key = str(tx.get("spender") or "shared")
    spender_info = get_spender(spender_key, spenders)
    spender_suffix = "<i>(mặc định)</i>" if spender_info.key == "shared" else "<i>(tính riêng)</i>"

    lines = [
        f"<b>{header} • {card_tag}</b>",
        f"🏪 {merchant}",
        f"💸 <b>{sign_prefix}{amount_text}</b>  •  📂 {cat_label}",
        f"👤 Người chi: <b>{_esc(spender_info.display)}</b> {spender_suffix}",
        f"🕒 {time_text}",
    ]

    note = str(tx.get("note") or "").strip()
    if note:
        lines.append(f"📝 {_esc(note)}")

    if tx_type == "card_payment":
        lines.append("<i>(Không cộng vào tổng chi tiêu để tránh đếm trùng.)</i>")
    elif tx_type == "ignored":
        lines.append("<i>(Đã loại khỏi thống kê chi tiêu.)</i>")

    if tx_cashback is not None:
        if tx_cashback.eligible and tx_cashback.amount_vnd > 0:
            cb_line = (
                f"🎁 Hoàn tiền dự kiến: <b>+{format_vnd(tx_cashback.amount_vnd)}</b> "
                f"({tx_cashback.rate_pct}%)"
            )
        elif tx_type == "refund" and tx_cashback.eligible:
            cb_line = f"🎁 Hoàn tiền: <i>({_esc(tx_cashback.reason)})</i>"
        else:
            cb_line = f"🎁 Hoàn tiền: 0đ <i>({_esc(tx_cashback.reason)})</i>"
        if cycle_cashback is not None:
            cb_line += (
                f" • Kỳ này: <b>{format_vnd(cycle_cashback.total_cashback_vnd)}</b> "
                f"/ {format_vnd(cycle_cashback.total_cap_vnd)}"
            )
        lines.append(cb_line)

    if (
        cycle_cashback is not None
        and tx_type in ("purchase", "refund")
        and not tx.get("is_manual")
        and cat_key in cycle_cashback.by_category
    ):
        cat_cb = cycle_cashback.by_category[cat_key]
        lines.append(format_category_limit_line(cat_cb))
        if cycle_cashback.total_remaining_cap_vnd == 0 and cat_cb.limit_status in ("ok", "warning"):
            lines.append(
                f"🛑 <i>Tổng hoàn tiền kỳ đã chạm trần {format_vnd(TOTAL_CYCLE_CAP_VND)} — "
                "chi thêm kỳ này được 0%.</i>"
            )

    cycle_line = f"Hôm nay: <b>{format_vnd(today_net)}</b> | Kỳ sao kê: <b>{format_vnd(cycle_net)}</b>"
    if budget_vnd > 0:
        pct = int(round((cycle_net / budget_vnd) * 100))
        cycle_line += f" / {format_vnd(budget_vnd)} ({pct}%)"
    lines.append(f"📊 {cycle_line}")

    if cycle_start and cycle_end:
        lines.append(
            f"📅 Chu kỳ: {cycle_start.strftime('%d/%m')}–{cycle_end.strftime('%d/%m')}"
        )

    return "\n".join(lines)


def format_backfill_summary(
    transactions: list[dict[str, Any]],
    *,
    failed_count: int = 0,
) -> str:
    """Format compact single-message summary for backfilled or stale transactions."""
    lines = [
        f"🔄 <b>Đã đồng bộ bù {len(transactions)} giao dịch</b>",
    ]
    total_net = 0
    for tx in transactions[:15]:
        tx_type = str(tx.get("tx_type") or "purchase")
        amount = int(tx.get("amount_vnd") or 0)
        if tx_type in ("purchase", "fee_interest"):
            total_net += amount
            sign = "-"
        elif tx_type == "refund":
            total_net -= amount
            sign = "+"
        else:
            sign = "⇄ "
        t_str = _esc(_format_tx_time(str(tx.get("tx_time") or ""), "%d/%m %H:%M"))
        merchant = _esc(tx.get("merchant_clean") or tx.get("merchant_raw") or "")
        cat = _esc(get_category(str(tx.get("category") or "khac")).emoji)
        amt_str = _esc(format_tx_amount(tx))
        lines.append(f"• {t_str} • {cat} {merchant}: <b>{sign}{amt_str}</b>")

    if len(transactions) > 15:
        lines.append(f"<i>... và {len(transactions) - 15} giao dịch khác.</i>")

    lines.append(f"📊 Chi tiêu ròng của đợt bù: <b>{format_vnd(total_net)}</b>")
    if failed_count > 0:
        lines.append(f"⚠️ Có {failed_count} email chưa parse được (xem bằng /failed).")
    return "\n".join(lines)


def format_period_report(
    title: str,
    transactions: list[dict[str, Any]],
    summary: PeriodSummary,
    *,
    budget_vnd: int | None = None,
    cycle_start: date | None = None,
    cycle_end: date | None = None,
    failed_count: int = 0,
    today: date | None = None,
    max_items: int = 25,
    cashback: CashbackSummary | None = None,
    show_cashback_caps: bool = False,
    spenders: dict[str, SpenderInfo] | None = None,
    filtered_spender: str | None = None,
) -> str:
    """Format HTML summary report for daily, billing-cycle, or monthly windows."""
    lines = [
        f"📊 <b>{_esc(title)}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"💸 Chi tiêu ròng: <b>{format_vnd(summary.net_spend)}</b>",
    ]
    if summary.total_refund > 0:
        lines.append(
            f"   • Mua sắm/chi tiêu: {format_vnd(summary.total_purchase)}"
            + (f" | Phí: {format_vnd(summary.total_fee)}" if summary.total_fee > 0 else "")
        )
        lines.append(f"   • Hoàn tiền: +{format_vnd(summary.total_refund)}")
    elif summary.total_fee > 0:
        lines.append(
            f"   • Mua sắm: {format_vnd(summary.total_purchase)} | Phí/Lãi: {format_vnd(summary.total_fee)}"
        )

    if filtered_spender is None and summary.tx_count > 0 and summary.by_spender:
        lines.append("")
        lines.append("👥 <b>Theo người chi:</b>")
        for sp_key in SPENDER_ORDER:
            sp_info = get_spender(sp_key, spenders)
            sp_totals = summary.by_spender.get(sp_key, SpenderTotals())
            suffix = "" if sp_key == "shared" else " (riêng)"
            lines.append(
                f"• {_esc(sp_info.display)}{suffix}: "
                f"<b>{format_vnd(sp_totals.net_vnd)}</b> ({sp_totals.count} GD)"
            )
        oc_net = summary.by_spender.get("oc", SpenderTotals()).net_vnd
        ech_net = summary.by_spender.get("ech", SpenderTotals()).net_vnd
        shared_net = summary.by_spender.get("shared", SpenderTotals()).net_vnd
        if shared_net != 0:
            oc_share = shared_net // 2
            ech_share = shared_net - oc_share
            oc_info = get_spender("oc", spenders)
            ech_info = get_spender("ech", spenders)
            lines.append(
                f"⚖️ <b>Quy đổi 50/50 phần chung:</b> "
                f"{_esc(oc_info.short_display)}: <b>{format_vnd(oc_net + oc_share)}</b> | "
                f"{_esc(ech_info.short_display)}: <b>{format_vnd(ech_net + ech_share)}</b>"
            )

    if summary.by_category:
        lines.append("")
        lines.append("📂 <b>Theo danh mục:</b>")
        ordered = sorted(
            summary.by_category.items(),
            key=lambda kv: kv[1].net_vnd,
            reverse=True,
        )
        for cat_key, totals in ordered:
            cat_info = get_category(cat_key)
            pct_str = ""
            if summary.net_spend > 0 and totals.net_vnd >= 0:
                pct = int(round((totals.net_vnd / summary.net_spend) * 100))
                pct_str = f" ({pct}%)"
            cb_suffix = ""
            if cashback is not None:
                if cat_key in cashback.by_category:
                    cb = cashback.by_category[cat_key]
                    if show_cashback_caps:
                        cap_note = (
                            " (đạt trần)"
                            if cb.remaining_cap_vnd == 0 and cb.capped_cashback_vnd > 0
                            else ""
                        )
                        cb_suffix = (
                            f" • 🎁 Hoàn ~<b>{format_vnd(cb.capped_cashback_vnd)}</b>"
                            f" / {format_vnd(cb.cap_vnd)}{cap_note}"
                        )
                    elif cb.raw_cashback_vnd > 0:
                        cb_suffix = f" • 🎁 Hoàn ~<b>{format_vnd(cb.raw_cashback_vnd)}</b>"
                    elif cb.excluded_spend_vnd > 0:
                        cb_suffix = " • 🎁 0đ (loại trừ)"
                    else:
                        cb_suffix = " • 🎁 0đ"
                else:
                    cb_suffix = " • <i>0% hoàn</i>"
            lines.append(
                f"• {_esc(cat_info.display)}: <b>{format_vnd(totals.net_vnd)}</b>{pct_str}{cb_suffix}"
            )
            if cashback is not None and show_cashback_caps and cat_key in cashback.by_category:
                cb = cashback.by_category[cat_key]
                if cb.limit_status == "exceeded":
                    lim_icon = "🚨"
                    lim_tail = f", vượt {format_vnd(cb.over_spend_limit_vnd)}"
                elif cb.limit_status == "reached":
                    lim_icon = "🛑"
                    lim_tail = ", đạt trần"
                elif cb.limit_status == "warning":
                    lim_icon = "⚠️"
                    lim_tail = f", còn {format_vnd(cb.remaining_spend_limit_vnd)}"
                else:
                    lim_icon = "🎯"
                    lim_tail = f", còn {format_vnd(cb.remaining_spend_limit_vnd)}"
                lines.append(
                    f"  └ {lim_icon} Hạn mức hoàn tiền: "
                    f"{format_vnd(cb.eligible_spend_vnd)} / {format_vnd(cb.spend_limit_vnd)} "
                    f"({cb.spend_limit_pct}%{lim_tail})"
                )

    active_txs = [t for t in transactions if t.get("tx_type") != "ignored"]
    if active_txs:
        lines.append("")
        lines.append(f"🧾 <b>Chi tiết ({len(active_txs)} giao dịch):</b>")
        for idx, tx in enumerate(active_txs[:max_items], 1):
            tx_type = str(tx.get("tx_type") or "purchase")
            t_str = _esc(_format_tx_time(str(tx.get("tx_time") or ""), "%d/%m %H:%M"))
            merchant = _esc(tx.get("merchant_clean") or tx.get("merchant_raw") or "")
            cat_info = get_category(str(tx.get("category") or "khac"))
            sp_info = get_spender(str(tx.get("spender") or "shared"), spenders)
            amt_str = _esc(format_tx_amount(tx))
            if tx_type == "refund":
                badge = f"+{amt_str} (hoàn)"
            elif tx_type == "card_payment":
                badge = f"⇄ {amt_str} (trả nợ)"
            else:
                badge = amt_str
            note = str(tx.get("note") or "").strip()
            note_suffix = f" — <i>{_esc(note)}</i>" if note else ""
            id_suffix = f" #{tx['id']}" if tx.get("id") is not None else ""
            lines.append(
                f"{idx}. {t_str} • {merchant} • <b>{badge}</b> [{_esc(cat_info.label)}]"
                f" • {sp_info.emoji}{id_suffix}{note_suffix}"
            )
        if len(active_txs) > max_items:
            lines.append(f"<i>... và {len(active_txs) - max_items} giao dịch khác (/export để xem đủ).</i>")
    else:
        lines.append("")
        lines.append("✨ Không có giao dịch phát sinh trong kỳ này.")

    if cashback is not None and show_cashback_caps:
        lines.append("")
        lines.append("🎁 <b>Hoàn tiền dự kiến (VPBank Z JCB):</b>")
        lines.append(
            f"• Tổng chi 3 nhóm hoàn tiền: <b>{format_vnd(cashback.total_eligible_spend_vnd)}</b> "
            f"/ {format_vnd(cashback.total_spend_cap_vnd)}"
        )
        lines.append(
            f"• Tổng theo danh mục: {format_vnd(cashback.sum_category_cashback_vnd)}"
        )
        lines.append(
            f"• Dự kiến nhận sau trần kỳ: <b>{format_vnd(cashback.total_cashback_vnd)}</b> "
            f"/ {format_vnd(cashback.total_cap_vnd)} (xem /cashback)"
        )

    if budget_vnd is not None and budget_vnd > 0:
        pct = int(round((summary.net_spend / budget_vnd) * 100))
        bar = progress_bar(summary.net_spend, budget_vnd)
        lines.append("")
        lines.append(
            f"📈 <b>Ngân sách kỳ:</b> {format_vnd(summary.net_spend)} / {format_vnd(budget_vnd)} ({pct}%)\n"
            f"<code>{bar}</code>"
        )
        if cycle_start and cycle_end:
            days_left = (cycle_end - (today or date.today())).days
            if days_left >= 0:
                lines.append(
                    f"📅 Chu kỳ {cycle_start.strftime('%d/%m')}–{cycle_end.strftime('%d/%m')} "
                    f"(còn {days_left} ngày đến chốt sao kê)"
                )

    if failed_count > 0:
        lines.append("")
        lines.append(f"⚠️ Có {failed_count} email chưa parse được (xem bằng /failed).")

    return "\n".join(lines)


def format_cashback_limits_compact(cashback: CashbackSummary) -> str:
    """Format compact progress block for the 3 cashback category spend limits."""
    lines = ["🎯 <b>Hạn mức 3 nhóm hoàn 15% (kỳ này):</b>"]
    for cat_key, cb in cashback.by_category.items():
        cat_label = _esc(get_category(cat_key).display)
        spend = format_vnd(cb.eligible_spend_vnd)
        limit = format_vnd(cb.spend_limit_vnd)
        if cb.limit_status == "exceeded":
            tail = f"🚨 vượt {format_vnd(cb.over_spend_limit_vnd)}"
        elif cb.limit_status == "reached":
            tail = "🛑 đạt trần"
        elif cb.limit_status == "warning":
            tail = f"⚠️ còn {format_vnd(cb.remaining_spend_limit_vnd)}"
        else:
            tail = f"còn {format_vnd(cb.remaining_spend_limit_vnd)}"
        lines.append(f"• {cat_label}: <b>{spend}</b> / {limit} ({cb.spend_limit_pct}%, {tail})")
    if cashback.total_remaining_cap_vnd == 0:
        lines.append(
            f"🛑 Tổng hoàn tiền kỳ đã chạm trần {format_vnd(cashback.total_cap_vnd)}!"
        )
    return "\n".join(lines)


def format_budget_report(
    total_budget_vnd: int,
    cycle_net: int,
    cashback: CashbackSummary,
    *,
    cycle_start: date,
    cycle_end: date,
) -> str:
    """Format /budget overview with total cycle budget and 3 cashback category spend limits."""
    lines = [
        "💰 <b>HẠN MỨC CHI TIÊU KỲ SAO KÊ</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📅 Chu kỳ: <b>{cycle_start.strftime('%d/%m')}–{cycle_end.strftime('%d/%m/%Y')}</b>",
        "",
    ]
    if total_budget_vnd > 0:
        pct = int(round((cycle_net / total_budget_vnd) * 100))
        bar = progress_bar(cycle_net, total_budget_vnd)
        lines.append(
            f"📊 <b>Tổng kỳ sao kê:</b> <b>{format_vnd(cycle_net)}</b> / "
            f"{format_vnd(total_budget_vnd)} ({pct}%)\n"
            f"<code>{bar}</code>"
        )
    else:
        lines.append(f"📊 <b>Tổng kỳ sao kê:</b> <b>{format_vnd(cycle_net)}</b> (chưa đặt trần tổng)")

    lines.append("")
    lines.append("🎯 <b>Hạn mức 3 nhóm hoàn 15% (VPBank Z JCB):</b>")
    for cat_key, cb in cashback.by_category.items():
        cat_label = _esc(get_category(cat_key).display)
        custom_note = (
            f" <i>(tùy chỉnh; trần 500k = {format_vnd(cb.cashback_spend_cap_vnd)})</i>"
            if cb.spend_limit_vnd != cb.cashback_spend_cap_vnd
            else " <i>(mặc định đủ 500k hoàn)</i>"
        )
        bar = progress_bar(cb.eligible_spend_vnd, cb.spend_limit_vnd)
        lines.append(f"• <b>{cat_label}</b>{custom_note}")
        lines.append(
            f"  <b>{format_vnd(cb.eligible_spend_vnd)}</b> / {format_vnd(cb.spend_limit_vnd)} "
            f"({cb.spend_limit_pct}%)"
        )
        if cb.limit_status == "exceeded":
            tail = f"🚨 Vượt {format_vnd(cb.over_spend_limit_vnd)}"
        elif cb.limit_status == "reached":
            tail = "🛑 Đã chạm hạn mức"
        elif cb.limit_status == "warning":
            tail = f"⚠️ Sắp chạm, còn {format_vnd(cb.remaining_spend_limit_vnd)}"
        else:
            tail = f"Còn {format_vnd(cb.remaining_spend_limit_vnd)}"
        lines.append(f"  <code>{bar}</code> {tail}")

    lines.append("")
    lines.append(
        f"💡 <i>Lưu ý: Tổng hoàn tiền cả kỳ tối đa {format_vnd(cashback.total_cap_vnd)} "
        f"(tương đương ~{format_vnd(cashback.total_spend_cap_vnd)} chi ở 2 nhóm full).</i>"
    )
    lines.append("")
    lines.append("<b>Cách chỉnh hạn mức:</b>")
    lines.append("• <code>/budget 15tr</code> — Đổi hạn mức tổng kỳ sao kê")
    lines.append("• <code>/budget an_uong 2.5tr</code> — Đổi riêng 1 nhóm (<code>an_uong</code>, <code>di_chuyen</code>, <code>giai_tri</code>)")
    lines.append("• <code>/budget an_uong reset</code> — Đưa 1 nhóm về mặc định 3.333.334đ")
    lines.append("• <code>/budget reset</code> — Đưa cả 3 nhóm về mặc định 3.333.334đ")
    return "\n".join(lines)


def format_cashback_report(
    cashback: CashbackSummary,
    *,
    cycle_start: date,
    cycle_end: date,
    today: date | None = None,
) -> str:
    """Format detailed VPBank Z JCB cashback progress report for a billing cycle."""
    days_left = (cycle_end - (today or date.today())).days
    cycle_line = f"📅 Chu kỳ: <b>{cycle_start.strftime('%d/%m')}–{cycle_end.strftime('%d/%m/%Y')}</b>"
    if days_left >= 0:
        cycle_line += f" (còn {days_left} ngày đến chốt sao kê)"

    lines = [
        "🎁 <b>HOÀN TIỀN VPBANK Z JCB</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        cycle_line,
        "",
    ]

    for cat_key, cb in cashback.by_category.items():
        cat_info = get_category(cat_key)
        custom_note = (
            f" <i>(tùy chỉnh; trần 500k = {format_vnd(cb.cashback_spend_cap_vnd)})</i>"
            if cb.spend_limit_vnd != cb.cashback_spend_cap_vnd
            else ""
        )
        cat_bar = progress_bar(cb.eligible_spend_vnd, cb.spend_limit_vnd)
        lines.append(
            f"• <b>{_esc(cat_info.display)}</b> ({cb.rate_pct}% — tối đa {format_vnd(cb.cap_vnd)})"
        )
        lines.append(
            f"  Hạn mức chi: <b>{format_vnd(cb.eligible_spend_vnd)}</b> / "
            f"{format_vnd(cb.spend_limit_vnd)} ({cb.spend_limit_pct}%){custom_note}"
        )
        lines.append(f"  <code>{cat_bar}</code>")
        lines.append(
            f"  Hoàn dự kiến: <b>{format_vnd(cb.capped_cashback_vnd)}</b> / {format_vnd(cb.cap_vnd)}"
        )
        if cb.limit_status == "exceeded":
            cap_note = (
                f" — đã đủ trần {format_vnd(cb.cap_vnd)}, phần vượt 0%"
                if cb.remaining_cap_vnd == 0
                else ""
            )
            lines.append(
                f"  🚨 Vượt hạn mức {format_vnd(cb.over_spend_limit_vnd)}{cap_note}"
            )
        elif cb.limit_status == "reached":
            if cb.remaining_cap_vnd == 0 and cb.capped_cashback_vnd > 0:
                lines.append("  🛑 Đạt trần danh mục! (chi thêm được 0%)")
            else:
                lines.append(
                    f"  🛑 Đạt hạn mức đã đặt! (còn hoàn được {format_vnd(cb.remaining_cap_vnd)} nếu tăng hạn mức)"
                )
        elif cb.limit_status == "warning":
            lines.append(
                f"  ⚠️ Sắp chạm hạn mức! Còn {format_vnd(cb.remaining_spend_limit_vnd)} "
                f"(hoàn thêm tối đa {format_vnd(cb.remaining_cap_vnd)})"
            )
        else:
            lines.append(
                f"  Còn hoàn được: {format_vnd(cb.remaining_cap_vnd)} "
                f"(còn chi được ~{format_vnd(cb.remaining_spend_limit_vnd)} trong hạn mức)"
            )
        if cb.excluded_spend_vnd > 0:
            lines.append(
                f"  <i>Loại trừ trong nhóm: {format_vnd(cb.excluded_spend_vnd)}</i>"
            )
        lines.append("")

    bar = progress_bar(cashback.total_cashback_vnd, cashback.total_cap_vnd)
    lines.append(
        f"🎯 Tổng chi 3 nhóm hoàn tiền: <b>{format_vnd(cashback.total_eligible_spend_vnd)}</b> "
        f"/ {format_vnd(cashback.total_spend_cap_vnd)}"
    )
    if cashback.total_remaining_cap_vnd == 0:
        lines.append(
            f"  🛑 Đã chạm trần hoàn tiền cả kỳ ({format_vnd(cashback.total_cap_vnd)}) — chi thêm được 0%."
        )
    else:
        lines.append(
            f"  <i>Còn chi tối đa ~{format_vnd(cashback.total_remaining_spend_to_cap_vnd)} "
            f"ở các nhóm chưa đầy để nhận đủ {format_vnd(cashback.total_cap_vnd)}.</i>"
        )
    lines.append(f"🧮 Tổng theo danh mục: {format_vnd(cashback.sum_category_cashback_vnd)}")
    lines.append(
        f"💰 Dự kiến nhận sau trần kỳ: <b>{format_vnd(cashback.total_cashback_vnd)}</b> "
        f"/ {format_vnd(cashback.total_cap_vnd)}"
    )
    lines.append(f"<code>{bar}</code>")

    if cashback.excluded_tx_count > 0:
        lines.append(
            f"🚫 Loại trừ (tiền mặt/ví/phí): {cashback.excluded_tx_count} GD "
            f"({format_vnd(cashback.excluded_spend_vnd)})"
        )

    lines.append("")
    if cashback.reached_redeem_min:
        lines.append("✅ Đã đạt ngưỡng quy đổi 500.000đ trên VPBank NEO.")
    else:
        missing = REDEEM_MINIMUM_VND - cashback.total_cashback_vnd
        lines.append(
            f"⏳ Còn thiếu <b>{format_vnd(missing)}</b> để đạt ngưỡng quy đổi 500.000đ trên VPBank NEO."
        )

    lines.append(
        "<i>Lưu ý: VPBank ghi nhận tiền hoàn chậm nhất ngày 20 tháng sau kỳ chốt sao kê. "
        "Số liệu mang tính ước tính theo danh mục (thực tế phụ thuộc mã ngành MCC của điểm bán).</i>"
    )
    return "\n".join(lines)


def export_transactions_csv(transactions: list[dict[str, Any]]) -> bytes:
    """Export transactions as UTF-8 BOM CSV bytes so Excel opens Vietnamese cleanly."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(_CSV_COLUMNS), extrasaction="ignore")
    writer.writeheader()
    for tx in transactions:
        writer.writerow(tx)
    return buf.getvalue().encode("utf-8-sig")
