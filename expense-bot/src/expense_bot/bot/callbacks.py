"""Inline button callback handlers for spender attribution, category learning, and notes."""

from __future__ import annotations

import html
import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from expense_bot.bot.auth import authorized_only
from expense_bot.bot.keyboards import category_picker_keyboard, tx_action_keyboard
from expense_bot.categories import VALID_CATEGORY_KEYS, format_category
from expense_bot.parser.vpbank_regex import derive_merchant_pattern
from expense_bot.spenders import VALID_SPENDER_KEYS, get_spender

logger = logging.getLogger(__name__)


async def _safe_edit_card(
    query: object,
    *,
    text: str,
    reply_markup: object,
) -> None:
    try:
        await query.edit_message_text(  # type: ignore[attr-defined]
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
        )
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


@authorized_only
async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Dispatch inline keyboard actions: set_sp, cat_menu, set_cat, toggle_ign, note_prompt, back."""
    query = update.callback_query
    if query is None or not query.data:
        return

    runtime = context.bot_data["runtime"]
    spenders = runtime.settings.get_spenders()
    parts = query.data.split(":")
    action = parts[0]

    try:
        tx_id = int(parts[1])
    except (IndexError, ValueError):
        await query.answer("Dữ liệu nút không hợp lệ.", show_alert=True)
        return

    tx = await runtime.repo.get_transaction(tx_id)
    if tx is None:
        await query.answer("Không tìm thấy giao dịch.", show_alert=True)
        return

    current_chat_id = query.message.chat_id if query.message else None

    if action == "set_sp":
        spender_key = parts[2] if len(parts) > 2 else "shared"
        if spender_key not in VALID_SPENDER_KEYS:
            await query.answer("Người chi không hợp lệ.", show_alert=True)
            return
        await runtime.repo.update_transaction_spender(tx_id, spender_key)
        updated_tx = await runtime.repo.get_transaction(tx_id)
        text = await runtime.render_tx_card(updated_tx)
        markup = tx_action_keyboard(
            tx_id,
            str(updated_tx["tx_type"]),
            spender=str(updated_tx.get("spender") or "shared"),
            spenders=spenders,
        )
        await _safe_edit_card(query, text=text, reply_markup=markup)
        await runtime.sync_tx_cards(tx_id, exclude_chat_id=current_chat_id)
        info = get_spender(spender_key, spenders)
        if spender_key == "shared":
            toast = f"Đã chọn: {info.display}"
        else:
            toast = f"Đã chọn: {info.display} (tính riêng)"
        await query.answer(toast)
        return

    if action == "cat_menu":
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=category_picker_keyboard(tx_id))
        return

    if action == "back":
        await query.answer()
        await query.edit_message_reply_markup(
            reply_markup=tx_action_keyboard(
                tx_id,
                str(tx["tx_type"]),
                spender=str(tx.get("spender") or "shared"),
                spenders=spenders,
            )
        )
        return

    if action == "set_cat":
        cat_key = parts[2] if len(parts) > 2 else "khac"
        if cat_key not in VALID_CATEGORY_KEYS:
            await query.answer("Danh mục không hợp lệ.", show_alert=True)
            return
        await runtime.repo.update_transaction_category(tx_id, cat_key)
        learned = False
        if not tx.get("is_manual"):
            pattern = derive_merchant_pattern(str(tx.get("merchant_raw") or ""))
            if pattern:
                learned = await runtime.repo.upsert_category_rule(
                    pattern=pattern,
                    alias=str(tx.get("merchant_clean") or pattern),
                    category=cat_key,
                    source="user",
                )
        updated_tx = await runtime.repo.get_transaction(tx_id)
        text = await runtime.render_tx_card(updated_tx)
        markup = tx_action_keyboard(
            tx_id,
            str(updated_tx["tx_type"]),
            spender=str(updated_tx.get("spender") or "shared"),
            spenders=spenders,
        )
        await _safe_edit_card(query, text=text, reply_markup=markup)
        await runtime.sync_tx_cards(tx_id, exclude_chat_id=current_chat_id)
        toast = f"Đã đổi sang {format_category(cat_key)}"
        if learned:
            toast += " & đã học quy tắc!"
        await query.answer(toast)
        return

    if action == "toggle_ign":
        current_type = str(tx.get("tx_type") or "purchase")
        new_type = "purchase" if current_type in ("ignored", "card_payment") else "ignored"
        await runtime.repo.update_transaction_type(tx_id, new_type)
        updated_tx = await runtime.repo.get_transaction(tx_id)
        text = await runtime.render_tx_card(updated_tx)
        markup = tx_action_keyboard(
            tx_id,
            new_type,
            spender=str(updated_tx.get("spender") or "shared"),
            spenders=spenders,
        )
        await _safe_edit_card(query, text=text, reply_markup=markup)
        await runtime.sync_tx_cards(tx_id, exclude_chat_id=current_chat_id)
        msg = "Đã tính lại vào chi tiêu" if new_type == "purchase" else "Đã bỏ qua khỏi chi tiêu"
        await query.answer(msg)
        return

    if action == "note_prompt":
        context.user_data["pending_note_tx_id"] = tx_id
        await query.answer()
        await query.message.reply_text(
            f"📝 Gửi nội dung ghi chú cho giao dịch #{tx_id} "
            f"(<b>{html.escape(str(tx.get('merchant_clean') or ''))}</b>).\nGõ /cancel để hủy.",
            parse_mode=ParseMode.HTML,
        )
        return

    await query.answer()
