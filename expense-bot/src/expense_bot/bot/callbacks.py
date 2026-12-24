"""Inline button callback handlers for transaction editing and rule learning."""

from __future__ import annotations

import html

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from expense_bot.bot.auth import authorized_only
from expense_bot.bot.keyboards import category_picker_keyboard, tx_action_keyboard
from expense_bot.categories import VALID_CATEGORY_KEYS, format_category
from expense_bot.parser.vpbank_regex import derive_merchant_pattern


@authorized_only
async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Dispatch inline keyboard actions: cat_menu, set_cat, toggle_ign, note_prompt, back."""
    query = update.callback_query
    if query is None or not query.data:
        return

    runtime = context.bot_data["runtime"]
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

    if action == "cat_menu":
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=category_picker_keyboard(tx_id))
        return

    if action == "back":
        await query.answer()
        await query.edit_message_reply_markup(
            reply_markup=tx_action_keyboard(tx_id, str(tx["tx_type"]))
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
        await query.edit_message_text(
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=tx_action_keyboard(tx_id, str(updated_tx["tx_type"])),
        )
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
        await query.edit_message_text(
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=tx_action_keyboard(tx_id, new_type),
        )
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
