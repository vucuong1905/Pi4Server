"""Telegram command handlers and pending note reply handler."""

from __future__ import annotations

import calendar
import html
import io
import unicodedata
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import InputFile, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from expense_bot.bot.auth import authorized_only
from expense_bot.bot.keyboards import tx_action_keyboard
from expense_bot.cashback import calculate_cashback_summary
from expense_bot.categories import format_category
from expense_bot.reports.formatter import (
    export_transactions_csv,
    format_cashback_report,
    format_period_report,
    format_vnd,
    parse_vn_amount,
)

_MANUAL_CATEGORY_HINTS: tuple[tuple[str, str], ...] = (
    ("grabfood", "di_chuyen"),
    ("shopeefood", "di_chuyen"),
    ("befood", "di_chuyen"),
    ("kfc", "di_chuyen"),
    ("an uong", "an_uong"),
    ("ca phe", "an_uong"),
    ("cafe", "an_uong"),
    ("coffee", "an_uong"),
    ("tra sua", "an_uong"),
    ("com", "an_uong"),
    ("pho", "an_uong"),
    ("sieu thi", "sieu_thi"),
    ("tap hoa", "sieu_thi"),
    ("di chuyen", "di_chuyen"),
    ("xang", "di_chuyen"),
    ("grab", "di_chuyen"),
    ("gui xe", "di_chuyen"),
    ("mua sam", "mua_sam"),
    ("hoa don", "hoa_don"),
    ("dien", "hoa_don"),
    ("nuoc", "hoa_don"),
    ("internet", "hoa_don"),
    ("giai tri", "giai_tri"),
    ("xem phim", "giai_tri"),
    ("gym", "giai_tri"),
    ("fitness", "giai_tri"),
    ("suc khoe", "suc_khoe"),
    ("thuoc", "suc_khoe"),
    ("kham", "suc_khoe"),
    ("phi", "phi_ngan_hang"),
)


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _guess_manual_category(desc: str) -> str:
    norm = _strip_accents(desc).lower()
    for phrase, cat_key in _MANUAL_CATEGORY_HINTS:
        if phrase in norm:
            return cat_key
    return "khac"


def _help_text() -> str:
    return (
        "<b>💳 Bot Báo Cáo Chi Tiêu VPBank</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• /today — Báo cáo chi tiêu hôm nay (kèm hoàn tiền dự kiến)\n"
        "• /cycle — Báo cáo theo kỳ sao kê thẻ tín dụng\n"
        "• /cashback — Chi tiết hoàn tiền VPBank Z JCB theo danh mục kỳ này\n"
        "• /month — Báo cáo tháng dương lịch hiện tại\n"
        "• /add &lt;số tiền&gt; &lt;mô tả&gt; — Nhập tay tiền mặt (vd: <code>/add 45k ca phe</code>)\n"
        "• /budget [số tiền] — Xem / đặt hạn mức kỳ sao kê\n"
        "• /setcycle [1-28] — Xem / đặt ngày chốt sao kê (VPBank Z JCB: 26)\n"
        "• /sync — Quét Gmail ngay lập tức\n"
        "• /failed — Xem email lỗi chưa parse được\n"
        "• /export — Xuất file CSV kỳ hiện tại\n"
        "• /status — Kiểm tra kết nối IMAP &amp; thống kê DB\n"
        "• /cancel — Hủy thao tác đang nhập ghi chú"
    )


@authorized_only
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(_help_text(), parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(_help_text(), parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    text = await runtime.build_daily_report()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_cycle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    tz = ZoneInfo(runtime.settings.timezone)
    today = datetime.now(tz).date()
    start, end = await runtime.get_current_cycle(today)
    start_iso, end_iso = runtime.date_range_iso(start, end)
    txs = await runtime.repo.get_transactions_in_range(start_iso, end_iso)
    summary = await runtime.repo.get_summary_in_range(start_iso, end_iso)
    cashback = calculate_cashback_summary(txs)
    budget = await runtime.get_budget_vnd()
    failed = len(await runtime.repo.get_failed_emails(limit=50))
    text = format_period_report(
        f"KỲ SAO KÊ ({start.strftime('%d/%m')}–{end.strftime('%d/%m/%Y')})",
        txs,
        summary,
        budget_vnd=budget,
        cycle_start=start,
        cycle_end=end,
        failed_count=failed,
        today=today,
        cashback=cashback,
        show_cashback_caps=True,
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_cashback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    tz = ZoneInfo(runtime.settings.timezone)
    today = datetime.now(tz).date()
    start, end = await runtime.get_current_cycle(today)
    start_iso, end_iso = runtime.date_range_iso(start, end)
    txs = await runtime.repo.get_transactions_in_range(start_iso, end_iso)
    cashback = calculate_cashback_summary(txs)
    text = format_cashback_report(
        cashback,
        cycle_start=start,
        cycle_end=end,
        today=today,
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_month(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    tz = ZoneInfo(runtime.settings.timezone)
    today = datetime.now(tz).date()
    last_day = calendar.monthrange(today.year, today.month)[1]
    start = today.replace(day=1)
    end = today.replace(day=last_day)
    start_iso, end_iso = runtime.date_range_iso(start, end)
    txs = await runtime.repo.get_transactions_in_range(start_iso, end_iso)
    summary = await runtime.repo.get_summary_in_range(start_iso, end_iso)
    cashback = calculate_cashback_summary(txs)
    budget = await runtime.get_budget_vnd()
    failed = len(await runtime.repo.get_failed_emails(limit=50))
    text = format_period_report(
        f"BÁO CÁO THÁNG {today.strftime('%m/%Y')}",
        txs,
        summary,
        budget_vnd=budget,
        failed_count=failed,
        today=today,
        cashback=cashback,
        show_cashback_caps=True,
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Cách dùng: <code>/add &lt;số tiền&gt; &lt;mô tả&gt;</code>\n"
            "Ví dụ: <code>/add 45k ca phe sang</code> hoặc <code>/add 1.5tr sua xe</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    amount_vnd = parse_vn_amount(args[0])
    if amount_vnd is None:
        await update.message.reply_text(
            f"Không hiểu số tiền: <code>{html.escape(args[0])}</code>. "
            "Thử ví dụ: <code>45k</code>, <code>120000</code>, <code>1.5tr</code>.",
            parse_mode=ParseMode.HTML,
        )
        return

    desc = " ".join(args[1:]).strip()
    runtime = context.bot_data["runtime"]
    rule = await runtime.repo.find_matching_rule(desc)
    if rule:
        merchant_clean = str(rule["merchant_alias"])
        category = str(rule["category"])
    else:
        merchant_clean = desc
        category = _guess_manual_category(desc)

    tz = ZoneInfo(runtime.settings.timezone)
    now_iso = datetime.now(tz).isoformat()
    dedup_key = f"manual:{update.update_id}:{uuid.uuid4().hex[:8]}"
    tx_id, _ = await runtime.repo.insert_transaction(
        email_id=None,
        tx_code=None,
        card_brand="CASH",
        card_last4="",
        tx_time=now_iso,
        amount_vnd=amount_vnd,
        original_amount=float(amount_vnd),
        original_currency="VND",
        available_limit_vnd=None,
        tx_type="purchase",
        merchant_raw=desc,
        merchant_clean=merchant_clean,
        category=category,
        note="",
        dedup_key=dedup_key,
        is_manual=True,
        notified_at=now_iso,
    )
    tx = await runtime.repo.get_transaction(tx_id)
    text = await runtime.render_tx_card(tx)
    await update.message.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=tx_action_keyboard(tx_id, "purchase"),
    )


@authorized_only
async def cmd_budget(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    if not context.args:
        current = await runtime.get_budget_vnd()
        await update.message.reply_text(
            f"💰 Hạn mức kỳ sao kê hiện tại: <b>{format_vnd(current)}</b>\n"
            "Để đổi: <code>/budget 15tr</code> hoặc <code>/budget 15000000</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    amount = parse_vn_amount(context.args[0])
    if amount is None:
        await update.message.reply_text(
            "Số tiền không hợp lệ. Ví dụ: <code>/budget 15tr</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await runtime.repo.set_setting("monthly_budget_vnd", str(amount))
    await update.message.reply_text(
        f"✅ Đã cập nhật hạn mức kỳ sao kê thành <b>{format_vnd(amount)}</b>.",
        parse_mode=ParseMode.HTML,
    )


@authorized_only
async def cmd_setcycle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    if not context.args:
        day = await runtime.get_statement_day()
        await update.message.reply_text(
            f"📅 Ngày chốt sao kê hiện tại: ngày <b>{day}</b> hằng tháng.\n"
            "Để đổi: <code>/setcycle 20</code> (từ 1 đến 28)",
            parse_mode=ParseMode.HTML,
        )
        return

    try:
        day = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Vui lòng nhập số nguyên từ 1 đến 28.")
        return
    if not (1 <= day <= 28):
        await update.message.reply_text("Ngày chốt sao kê nên nằm trong khoảng 1–28.")
        return
    await runtime.repo.set_setting("statement_day", str(day))
    await update.message.reply_text(
        f"✅ Đã cập nhật ngày chốt sao kê thành ngày <b>{day}</b> hằng tháng.",
        parse_mode=ParseMode.HTML,
    )


@authorized_only
async def cmd_sync(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    wait_msg = await update.message.reply_text("🔄 Đang quét Gmail...")
    stats = await runtime.run_sync(notify_realtime=True)
    await wait_msg.edit_text(
        "✅ <b>Đồng bộ hoàn tất</b>\n"
        f"• Mail quét: {stats['fetched']}\n"
        f"• Giao dịch mới: {stats['inserted']}\n"
        f"• Trùng lặp: {stats['duplicate']}\n"
        f"• Bỏ qua (quảng cáo/OTP): {stats['ignored']}\n"
        f"• Lỗi parse: {stats['failed']}",
        parse_mode=ParseMode.HTML,
    )


@authorized_only
async def cmd_failed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    rows = await runtime.repo.get_failed_emails(limit=10)
    if not rows:
        await update.message.reply_text("✅ Hiện không có email nào bị lỗi parse.")
        return
    lines = [f"⚠️ <b>{len(rows)} email lỗi gần nhất:</b>"]
    for row in rows:
        subj = html.escape(str(row.get("subject") or "(không tiêu đề)"))
        err = html.escape(str(row.get("error_msg") or "unknown"))
        lines.append(f"• #{row['id']}: {subj}\n  <i>Lý do: {err}</i>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    tz = ZoneInfo(runtime.settings.timezone)
    today = datetime.now(tz).date()
    start, end = await runtime.get_current_cycle(today)
    start_iso, end_iso = runtime.date_range_iso(start, end)
    txs = await runtime.repo.get_transactions_in_range(start_iso, end_iso)
    csv_bytes = export_transactions_csv(txs)
    filename = f"vpbank_expenses_{start.strftime('%Y%m%d')}_{end.strftime('%Y%m%d')}.csv"
    await update.message.reply_document(
        document=InputFile(io.BytesIO(csv_bytes), filename=filename),
        caption=(
            f"📤 Xuất {len(txs)} giao dịch kỳ "
            f"{start.strftime('%d/%m/%Y')}–{end.strftime('%d/%m/%Y')}."
        ),
    )


@authorized_only
async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    stats = await runtime.repo.get_stats()
    sync_state = await runtime.repo.get_sync_state(runtime.settings.imap_folder)
    last_sync = (sync_state or {}).get("last_sync_at") or "chưa đồng bộ"
    idle_connected = runtime.idle_watcher.connected if runtime.idle_watcher else False
    idle_err = runtime.idle_watcher.last_error if runtime.idle_watcher else None
    llm_status = (
        f"Bật ({html.escape(runtime.settings.gemini_model)})"
        if runtime.llm_client is not None
        else "Tắt (chỉ Regex)"
    )
    budget = await runtime.get_budget_vnd()
    day = await runtime.get_statement_day()
    lines = [
        "🩺 <b>Trạng thái expense-bot</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• Nhãn Gmail: <code>{html.escape(runtime.settings.imap_folder)}</code>",
        f"• IMAP IDLE: {'🟢 Đang kết nối' if idle_connected else '🟡 Chưa kết nối'}",
        f"• Lần sync cuối: <code>{html.escape(str(last_sync))}</code>",
        f"• Hybrid LLM: {llm_status}",
        f"• Giao dịch đã lưu: <b>{stats['transactions']}</b>",
        f"• Quy tắc đã học: <b>{stats['learned_rules']}</b> (từ bạn: {stats['user_rules']})",
        f"• Email lỗi parse: <b>{stats['failed_emails']}</b>",
        f"• Hạn mức kỳ: <b>{format_vnd(budget)}</b> | Chốt ngày <b>{day}</b>",
    ]
    if idle_err:
        lines.append(f"• Lỗi IDLE gần nhất: <i>{html.escape(idle_err[:150])}</i>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if context.user_data.pop("pending_note_tx_id", None) is not None:
        await update.message.reply_text("Đã hủy nhập ghi chú.")
    else:
        await update.message.reply_text("Không có thao tác nào cần hủy.")


@authorized_only
async def handle_text_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Capture reply text when the user clicked the 'Ghi chú' inline button."""
    if not update.message or not update.message.text:
        return
    tx_id = context.user_data.pop("pending_note_tx_id", None)
    if tx_id is None:
        return
    runtime = context.bot_data["runtime"]
    tx = await runtime.repo.get_transaction(int(tx_id))
    if tx is None:
        await update.message.reply_text("Không tìm thấy giao dịch để ghi chú.")
        return
    note_text = update.message.text.strip()[:300]
    await runtime.repo.update_transaction_note(int(tx_id), note_text)
    updated_tx = await runtime.repo.get_transaction(int(tx_id))
    card = await runtime.render_tx_card(updated_tx)
    await update.message.reply_text(
        f"✅ Đã lưu ghi chú cho giao dịch #{tx_id} ({html.escape(format_category(str(updated_tx['category'])))}):\n\n{card}",
        parse_mode=ParseMode.HTML,
        reply_markup=tx_action_keyboard(int(tx_id), str(updated_tx["tx_type"])),
    )
