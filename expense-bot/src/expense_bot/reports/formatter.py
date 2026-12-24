"""HTML-safe Telegram message formatters, VN amount parser, and CSV exporter."""

from __future__ import annotations

import csv
import html
import io
import re
from datetime import date, datetime
from typing import Any

from expense_bot.categories import format_category, get_category
from expense_bot.db.repo import PeriodSummary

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


def format_instant_alert(
    tx: dict[str, Any],
    *,
    today_net: int,
    cycle_net: int,
    budget_vnd: int,
    cycle_start: date | None = None,
    cycle_end: date | None = None,
) -> str:
    """Format HTML instant Telegram notification card for a single transaction."""
    tx_type = str(tx.get("tx_type") or "purchase")
    header = _tx_header(tx_type)
    card_tag = _esc(_format_card_tag(tx))
    merchant = _esc(tx.get("merchant_clean") or tx.get("merchant_raw") or "Không rõ")
    cat_label = _esc(format_category(str(tx.get("category") or "khac")))
    amount_text = _esc(format_tx_amount(tx))
    sign_prefix = "+" if tx_type in ("refund", "card_payment") else "-"
    time_text = _esc(_format_tx_time(str(tx.get("tx_time") or "")))

    lines = [
        f"<b>{header} • {card_tag}</b>",
        f"🏪 {merchant}",
        f"💸 <b>{sign_prefix}{amount_text}</b>  •  📂 {cat_label}",
        f"🕒 {time_text}",
    ]

    note = str(tx.get("note") or "").strip()
    if note:
        lines.append(f"📝 {_esc(note)}")

    if tx_type == "card_payment":
        lines.append("<i>(Không cộng vào tổng chi tiêu để tránh đếm trùng.)</i>")
    elif tx_type == "ignored":
        lines.append("<i>(Đã loại khỏi thống kê chi tiêu.)</i>")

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
            lines.append(
                f"• {_esc(cat_info.display)}: <b>{format_vnd(totals.net_vnd)}</b>{pct_str}"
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
            amt_str = _esc(format_tx_amount(tx))
            if tx_type == "refund":
                badge = f"+{amt_str} (hoàn)"
            elif tx_type == "card_payment":
                badge = f"⇄ {amt_str} (trả nợ)"
            else:
                badge = amt_str
            note = str(tx.get("note") or "").strip()
            note_suffix = f" — <i>{_esc(note)}</i>" if note else ""
            lines.append(
                f"{idx}. {t_str} • {merchant} • <b>{badge}</b> [{_esc(cat_info.label)}]{note_suffix}"
            )
        if len(active_txs) > max_items:
            lines.append(f"<i>... và {len(active_txs) - max_items} giao dịch khác (/export để xem đủ).</i>")
    else:
        lines.append("")
        lines.append("✨ Không có giao dịch phát sinh trong kỳ này.")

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


def export_transactions_csv(transactions: list[dict[str, Any]]) -> bytes:
    """Export transactions as UTF-8 BOM CSV bytes so Excel opens Vietnamese cleanly."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(_CSV_COLUMNS), extrasaction="ignore")
    writer.writeheader()
    for tx in transactions:
        writer.writerow(tx)
    return buf.getvalue().encode("utf-8-sig")
