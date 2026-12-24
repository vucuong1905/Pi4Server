"""Strict Telegram user ID whitelist decorator."""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from telegram import Update
from telegram.ext import ContextTypes

logger = logging.getLogger(__name__)

HandlerFn = Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[Any]]


def authorized_only(func: HandlerFn) -> HandlerFn:
    """Silently ignore updates from any Telegram user other than ALLOWED_USER_ID."""

    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE) -> Any:
        runtime = context.bot_data.get("runtime")
        allowed_id = int(runtime.settings.telegram_allowed_user_id) if runtime else 0
        user = update.effective_user
        if user is None or allowed_id <= 0 or user.id != allowed_id:
            logger.warning(
                "Ignored unauthorized Telegram update from user_id=%s",
                user.id if user else None,
            )
            if update.callback_query:
                await update.callback_query.answer()
            return None
        return await func(update, context)

    return wrapper
