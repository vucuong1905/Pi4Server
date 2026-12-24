"""Inline keyboard builders for transaction alert cards."""

from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from expense_bot.categories import CATEGORIES


def tx_action_keyboard(tx_id: int, tx_type: str) -> InlineKeyboardMarkup:
    """Action row attached to instant transaction alerts."""
    if tx_type in ("ignored", "card_payment"):
        toggle_btn = InlineKeyboardButton(
            "↩️ Tính lại chi tiêu",
            callback_data=f"toggle_ign:{tx_id}",
        )
    else:
        toggle_btn = InlineKeyboardButton(
            "🚫 Bỏ qua / Trả nợ",
            callback_data=f"toggle_ign:{tx_id}",
        )
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✏️ Đổi danh mục", callback_data=f"cat_menu:{tx_id}"),
                toggle_btn,
            ],
            [
                InlineKeyboardButton("📝 Ghi chú", callback_data=f"note_prompt:{tx_id}"),
            ],
        ]
    )


def category_picker_keyboard(tx_id: int) -> InlineKeyboardMarkup:
    """2-column category grid for reassigning a transaction and teaching rules."""
    rows: list[list[InlineKeyboardButton]] = []
    for idx in range(0, len(CATEGORIES), 2):
        chunk = CATEGORIES[idx : idx + 2]
        rows.append(
            [
                InlineKeyboardButton(
                    cat.display,
                    callback_data=f"set_cat:{tx_id}:{cat.key}",
                )
                for cat in chunk
            ]
        )
    rows.append([InlineKeyboardButton("⬅️ Quay lại", callback_data=f"back:{tx_id}")])
    return InlineKeyboardMarkup(rows)
