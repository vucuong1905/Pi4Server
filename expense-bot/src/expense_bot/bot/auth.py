"""Strict multi-user Telegram user ID whitelist decorator."""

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
    """Silently ignore updates from any Telegram user outside the configured whitelist."""

    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE) -> Any:
        runtime = context.bot_data.get("runtime")
        allowed_ids: set[int] = runtime.settings.get_allowed_user_ids() if runtime else set()
        user = update.effective_user
        if user is None or not allowed_ids or user.id not in allowed_ids:
            logger.warning(
                "Ignored unauthorized Telegram update from user_id=%s",
                user.id if user else None,
            )
            if update.callback_query:
                await update.callback_query.answer()
            return None
        return await func(update, context)

    return wrapper
