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
from expense_bot.cashback import (
    DEFAULT_CATEGORY_SPEND_LIMITS_VND,
    VPBANK_Z_JCB_RULES,
    calculate_cashback_summary,
    parse_cashback_category_alias,
)
from expense_bot.categories import format_category
from expense_bot.reports.formatter import (
    export_transactions_csv,
    format_budget_report,
    format_cashback_report,
    format_period_report,
    format_vnd,
    parse_vn_amount,
)
from expense_bot.spenders import get_spender, parse_spender_alias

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


def _parse_optional_spender(args: list[str] | None, runtime: object) -> tuple[str | None, bool]:
    """Parse optional spender filter arg. Returns (spender_key_or_none, valid)."""
    if not args:
        return None, True
    raw = " ".join(args).strip()
    key = parse_spender_alias(
        raw,
        runtime.settings.owner_primary_name,  # type: ignore[attr-defined]
        runtime.settings.owner_partner_name,  # type: ignore[attr-defined]
    )
    return key, key is not None


def _help_text() -> str:
    return (
        "<b>💳 Bot Báo Cáo Chi Tiêu VPBank</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• /today [oc|ech|chung] — Báo cáo hôm nay (lọc được theo người chi)\n"
        "• /cycle [oc|ech|chung] — Báo cáo kỳ sao kê (kèm chia 50/50 phần chung)\n"
        "• /cashback — Chi tiết hoàn tiền VPBank Z JCB theo danh mục kỳ này\n"
        "• /month [oc|ech|chung] — Báo cáo tháng dương lịch hiện tại\n"
        "• /tag &lt;id&gt; &lt;oc|ech|chung&gt; — Đổi người chi cho giao dịch cũ (vd: <code>/tag 12 ech</code>)\n"
        "• /add &lt;số tiền&gt; &lt;mô tả&gt; — Nhập tay tiền mặt (vd: <code>/add 45k ca phe</code>)\n"
        "• /budget [số tiền | nhóm số_tiền | reset] — Xem / đặt hạn mức tổng &amp; 3 nhóm hoàn 15% (mặc định 3.333.334đ)\n"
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
    spender, valid = _parse_optional_spender(context.args, runtime)
    if not valid:
        await update.message.reply_text(
            "Không hiểu tên người chi. Thử: <code>/today oc</code>, <code>/today ech</code>, <code>/today chung</code>.",
            parse_mode=ParseMode.HTML,
        )
        return
    text = await runtime.build_daily_report(spender=spender)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_cycle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    spenders = runtime.settings.get_spenders()
    spender, valid = _parse_optional_spender(context.args, runtime)
    if not valid:
        await update.message.reply_text(
            "Không hiểu tên người chi. Thử: <code>/cycle oc</code>, <code>/cycle ech</code>, <code>/cycle chung</code>.",
            parse_mode=ParseMode.HTML,
        )
        return
    tz = ZoneInfo(runtime.settings.timezone)
    today = datetime.now(tz).date()
    start, end = await runtime.get_current_cycle(today)
    start_iso, end_iso = runtime.date_range_iso(start, end)
    txs = await runtime.repo.get_transactions_in_range(start_iso, end_iso, spender=spender)
    summary = await runtime.repo.get_summary_in_range(start_iso, end_iso, spender=spender)
    category_limits = await runtime.get_category_budgets()
    cashback = calculate_cashback_summary(txs, category_limits=category_limits)
    budget = await runtime.get_budget_vnd() if spender is None else None
    failed = len(await runtime.repo.get_failed_emails(limit=50))
    title = f"KỲ SAO KÊ ({start.strftime('%d/%m')}–{end.strftime('%d/%m/%Y')})"
    if spender is not None:
        title += f" — {get_spender(spender, spenders).display}"
    text = format_period_report(
        title,
        txs,
        summary,
        budget_vnd=budget,
        cycle_start=start,
        cycle_end=end,
        failed_count=failed,
        today=today,
        cashback=cashback,
        show_cashback_caps=(spender is None),
        spenders=spenders,
        filtered_spender=spender,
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
    category_limits = await runtime.get_category_budgets()
    cashback = calculate_cashback_summary(txs, category_limits=category_limits)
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
    spenders = runtime.settings.get_spenders()
    spender, valid = _parse_optional_spender(context.args, runtime)
    if not valid:
        await update.message.reply_text(
            "Không hiểu tên người chi. Thử: <code>/month oc</code>, <code>/month ech</code>, <code>/month chung</code>.",
            parse_mode=ParseMode.HTML,
        )
        return
    tz = ZoneInfo(runtime.settings.timezone)
    today = datetime.now(tz).date()
    last_day = calendar.monthrange(today.year, today.month)[1]
    start = today.replace(day=1)
    end = today.replace(day=last_day)
    start_iso, end_iso = runtime.date_range_iso(start, end)
    txs = await runtime.repo.get_transactions_in_range(start_iso, end_iso, spender=spender)
    summary = await runtime.repo.get_summary_in_range(start_iso, end_iso, spender=spender)
    category_limits = await runtime.get_category_budgets()
    cashback = calculate_cashback_summary(txs, category_limits=category_limits)
    budget = await runtime.get_budget_vnd() if spender is None else None
    failed = len(await runtime.repo.get_failed_emails(limit=50))
    title = f"BÁO CÁO THÁNG {today.strftime('%m/%Y')}"
    if spender is not None:
        title += f" — {get_spender(spender, spenders).display}"
    text = format_period_report(
        title,
        txs,
        summary,
        budget_vnd=budget,
        failed_count=failed,
        today=today,
        cashback=cashback,
        show_cashback_caps=(spender is None),
        spenders=spenders,
        filtered_spender=spender,
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@authorized_only
async def cmd_tag(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Cách dùng: <code>/tag &lt;id&gt; &lt;oc|ech|chung&gt;</code>\n"
            "Ví dụ: <code>/tag 12 ech</code> (xem mã #id trong báo cáo /today, /cycle)",
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        tx_id = int(args[0].lstrip("#"))
    except ValueError:
        await update.message.reply_text("Mã giao dịch không hợp lệ. Ví dụ: <code>/tag 12 ech</code>", parse_mode=ParseMode.HTML)
        return
    runtime = context.bot_data["runtime"]
    spender_key = parse_spender_alias(
        " ".join(args[1:]),
        runtime.settings.owner_primary_name,
        runtime.settings.owner_partner_name,
    )
    if spender_key is None:
        await update.message.reply_text(
            "Tên người chi không hợp lệ. Chọn: <code>oc</code>, <code>ech</code>, hoặc <code>chung</code>.",
            parse_mode=ParseMode.HTML,
        )
        return
    tx = await runtime.repo.get_transaction(tx_id)
    if tx is None:
        await update.message.reply_text(f"Không tìm thấy giao dịch #{tx_id}.")
        return
    await runtime.repo.update_transaction_spender(tx_id, spender_key)
    updated_tx = await runtime.repo.get_transaction(tx_id)
    spenders = runtime.settings.get_spenders()
    text = await runtime.render_tx_card(updated_tx)
    markup = tx_action_keyboard(
        tx_id,
        str(updated_tx["tx_type"]),
        spender=spender_key,
        spenders=spenders,
    )
    await runtime.sync_tx_cards(tx_id)
    msg = await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
    await runtime.repo.save_tx_message(tx_id, msg.chat_id, msg.message_id)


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
        spender="shared",
        is_manual=True,
        notified_at=now_iso,
    )
    tx = await runtime.repo.get_transaction(tx_id)
    text = await runtime.render_tx_card(tx)
    markup = tx_action_keyboard(
        tx_id,
        "purchase",
        spender="shared",
        spenders=runtime.settings.get_spenders(),
    )
    msg = await update.message.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )
    await runtime.repo.save_tx_message(tx_id, msg.chat_id, msg.message_id)


_RESET_TOKENS = frozenset({"reset", "default", "mac_dinh"})


@authorized_only
async def cmd_budget(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    runtime = context.bot_data["runtime"]
    args = context.args or []

    if not args:
        tz = ZoneInfo(runtime.settings.timezone)
        today = datetime.now(tz).date()
        start, end = await runtime.get_current_cycle(today)
        start_iso, end_iso = runtime.date_range_iso(start, end)
        txs = await runtime.repo.get_transactions_in_range(start_iso, end_iso)
        summary = await runtime.repo.get_summary_in_range(start_iso, end_iso)
        category_limits = await runtime.get_category_budgets()
        cashback = calculate_cashback_summary(txs, category_limits=category_limits)
        total_budget = await runtime.get_budget_vnd()
        text = format_budget_report(
            total_budget,
            summary.net_spend,
            cashback,
            cycle_start=start,
            cycle_end=end,
        )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
        return

    if len(args) == 1:
        token = args[0].strip().lower()
        if token in _RESET_TOKENS:
            await runtime.reset_category_budgets()
            default_lim = format_vnd(next(iter(DEFAULT_CATEGORY_SPEND_LIMITS_VND.values())))
            await update.message.reply_text(
                f"✅ Đã đưa cả 3 nhóm hoàn 15% về hạn mức mặc định <b>{default_lim}</b> "
                "(đủ nhận tối đa 500.000đ hoàn tiền/nhóm).",
                parse_mode=ParseMode.HTML,
            )
            return

        amount = parse_vn_amount(args[0])
        if amount is not None:
            await runtime.repo.set_setting("monthly_budget_vnd", str(amount))
            await update.message.reply_text(
                f"✅ Đã cập nhật hạn mức tổng kỳ sao kê thành <b>{format_vnd(amount)}</b>.",
                parse_mode=ParseMode.HTML,
            )
            return

        cat_key = parse_cashback_category_alias(args[0])
        if cat_key is not None:
            limits = await runtime.get_category_budgets()
            default_lim = DEFAULT_CATEGORY_SPEND_LIMITS_VND[cat_key]
            cur_lim = limits[cat_key]
            tag = "mặc định" if cur_lim == default_lim else f"tùy chỉnh; mặc định {format_vnd(default_lim)}"
            await update.message.reply_text(
                f"🎯 Hạn mức <b>{html.escape(format_category(cat_key))}</b>: "
                f"<b>{format_vnd(cur_lim)}</b> ({tag})\n"
                f"Để đổi: <code>/budget {cat_key} 2.5tr</code>\n"
                f"Để reset: <code>/budget {cat_key} reset</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        await update.message.reply_text(
            "Không hiểu tham số. Ví dụ:\n"
            "• <code>/budget</code> — Xem hạn mức tổng &amp; 3 nhóm hoàn tiền\n"
            "• <code>/budget 15tr</code> — Đổi hạn mức tổng kỳ sao kê\n"
            "• <code>/budget an_uong 2.5tr</code> — Đổi hạn mức 1 nhóm\n"
            "• <code>/budget an_uong reset</code> hoặc <code>/budget reset</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    cat_raw = " ".join(args[:-1])
    val_raw = args[-1].strip()
    cat_key = parse_cashback_category_alias(cat_raw)
    if cat_key is None:
        await update.message.reply_text(
            "Nhóm hoàn tiền không hợp lệ. Chọn: <code>an_uong</code>, <code>di_chuyen</code>, "
            "hoặc <code>giai_tri</code>.\nVí dụ: <code>/budget an_uong 2.5tr</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    if val_raw.lower() in _RESET_TOKENS:
        await runtime.reset_category_budgets(cat_key)
        default_lim = DEFAULT_CATEGORY_SPEND_LIMITS_VND[cat_key]
        await update.message.reply_text(
            f"✅ Đã đưa hạn mức <b>{html.escape(format_category(cat_key))}</b> về mặc định "
            f"<b>{format_vnd(default_lim)}</b> (đủ nhận tối đa 500.000đ hoàn tiền).",
            parse_mode=ParseMode.HTML,
        )
        return

    amount = parse_vn_amount(val_raw)
    if amount is None:
        await update.message.reply_text(
            f"Số tiền không hợp lệ: <code>{html.escape(val_raw)}</code>. "
            f"Ví dụ: <code>/budget {cat_key} 2.5tr</code> hoặc <code>/budget {cat_key} reset</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    await runtime.set_category_budget(cat_key, amount)
    cap_spend = VPBANK_Z_JCB_RULES[cat_key].spend_cap_vnd
    msg = (
        f"✅ Đã đặt hạn mức <b>{html.escape(format_category(cat_key))}</b> thành "
        f"<b>{format_vnd(amount)}</b> / kỳ sao kê."
    )
    if amount > cap_spend:
        msg += (
            f"\n⚠️ <i>Lưu ý: Vượt mốc <b>{format_vnd(cap_spend)}</b> sẽ không được hoàn thêm "
            "(đã đủ trần 500.000đ/nhóm).</i>"
        )
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)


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
    cat_limits = await runtime.get_category_budgets()
    cat_limits_text = " | ".join(
        f"{html.escape(format_category(k))}: {format_vnd(cat_limits[k])}"
        for k in VPBANK_Z_JCB_RULES
    )
    day = await runtime.get_statement_day()
    spenders = runtime.settings.get_spenders()
    user_parts = [f"{spenders['oc'].display} ✅"]
    if runtime.settings.telegram_partner_user_id > 0:
        user_parts.append(f"{spenders['ech'].display} ✅")
    else:
        user_parts.append(f"{spenders['ech'].display} (chưa cấu hình)")
    if runtime.settings.telegram_report_chat_id != 0:
        target_mode = f"Group chung (<code>{runtime.settings.telegram_report_chat_id}</code>)"
    else:
        target_mode = f"Tin nhắn riêng ({len(runtime.settings.get_notification_chat_ids())} chat)"
    lines = [
        "🩺 <b>Trạng thái expense-bot</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• Nhãn Gmail: <code>{html.escape(runtime.settings.imap_folder)}</code>",
        f"• IMAP IDLE: {'🟢 Đang kết nối' if idle_connected else '🟡 Chưa kết nối'}",
        f"• Lần sync cuối: <code>{html.escape(str(last_sync))}</code>",
        f"• Hybrid LLM: {llm_status}",
        f"• Người dùng: {', '.join(user_parts)}",
        f"• Nơi gửi báo cáo: {target_mode}",
        f"• Giao dịch đã lưu: <b>{stats['transactions']}</b>",
        f"• Quy tắc đã học: <b>{stats['learned_rules']}</b> (từ bạn: {stats['user_rules']})",
        f"• Email lỗi parse: <b>{stats['failed_emails']}</b>",
        f"• Hạn mức kỳ: <b>{format_vnd(budget)}</b> | Chốt ngày <b>{day}</b>",
        f"• Hạn mức 3 nhóm hoàn 15%: {cat_limits_text}",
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
    spenders = runtime.settings.get_spenders()
    card = await runtime.render_tx_card(updated_tx)
    markup = tx_action_keyboard(
        int(tx_id),
        str(updated_tx["tx_type"]),
        spender=str(updated_tx.get("spender") or "shared"),
        spenders=spenders,
    )
    await runtime.sync_tx_cards(int(tx_id))
    msg = await update.message.reply_text(
        f"✅ Đã lưu ghi chú cho giao dịch #{tx_id} ({html.escape(format_category(str(updated_tx['category'])))}):\n\n{card}",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )
    await runtime.repo.save_tx_message(int(tx_id), msg.chat_id, msg.message_id)
