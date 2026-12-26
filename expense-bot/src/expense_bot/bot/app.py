"""Telegram bot Application wiring, IMAP IDLE coordination, and daily scheduler."""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from typing import Any
from zoneinfo import ZoneInfo

from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from expense_bot.bot.callbacks import handle_callback_query
from expense_bot.bot.handlers import (
    cmd_add,
    cmd_budget,
    cmd_cancel,
    cmd_cashback,
    cmd_cycle,
    cmd_export,
    cmd_failed,
    cmd_help,
    cmd_month,
    cmd_setcycle,
    cmd_start,
    cmd_status,
    cmd_sync,
    cmd_tag,
    cmd_today,
    handle_text_reply,
)
from expense_bot.bot.keyboards import tx_action_keyboard
from expense_bot.cashback import (
    DEFAULT_CATEGORY_SPEND_LIMITS_VND,
    VPBANK_Z_JCB_RULES,
    calculate_cashback_summary,
    estimate_tx_cashback,
)
from expense_bot.config import Settings
from expense_bot.db.database import Database
from expense_bot.db.repo import ExpenseRepository, compute_billing_cycle
from expense_bot.mail.imap_watcher import ImapFetcher, ImapIdleWatcher
from expense_bot.parser.llm_client import GeminiLLMClient, LLMClient
from expense_bot.parser.pipeline import ExpensePipeline
from expense_bot.reports.formatter import (
    format_backfill_summary,
    format_cashback_limits_compact,
    format_instant_alert,
    format_period_report,
    format_vnd,
)

logger = logging.getLogger(__name__)


class BotRuntime:
    """Shared runtime state accessible to Telegram handlers, jobs, and IDLE push."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        repo: ExpenseRepository | None,
        llm_client: LLMClient | None,
        application: Application,
    ) -> None:
        self.settings = settings
        self.db = db
        self.repo = repo  # type: ignore[assignment]
        self.llm_client = llm_client
        self.application = application
        self.fetcher = ImapFetcher(settings)
        self.pipeline = (
            ExpensePipeline(
                repo,
                llm_client,
                tz_name=settings.timezone,
                default_statement_day=settings.default_statement_day,
                default_monthly_budget_vnd=settings.default_monthly_budget_vnd,
            )
            if repo is not None
            else None  # type: ignore[assignment]
        )
        self.sync_lock = asyncio.Lock()
        self.idle_watcher: ImapIdleWatcher | None = None
        self._push_task: asyncio.Task[None] | None = None

    async def ensure_ready(self) -> None:
        """Open SQLite on the active event loop if not already connected."""
        if self.repo is None:
            await self.db.connect()
            self.repo = ExpenseRepository(self.db.conn)
            self.pipeline = ExpensePipeline(
                self.repo,
                self.llm_client,
                tz_name=self.settings.timezone,
                default_statement_day=self.settings.default_statement_day,
                default_monthly_budget_vnd=self.settings.default_monthly_budget_vnd,
            )

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.settings.timezone)

    def date_range_iso(self, start: date, end: date) -> tuple[str, str]:
        tz = self.tz
        start_dt = datetime.combine(start, dt_time.min, tzinfo=tz)
        end_dt = datetime.combine(end, dt_time(23, 59, 59, 999999), tzinfo=tz)
        return start_dt.isoformat(), end_dt.isoformat()

    async def get_statement_day(self) -> int:
        raw = await self.repo.get_setting("statement_day")
        if raw is None:
            return self.settings.default_statement_day
        try:
            return max(1, min(28, int(raw)))
        except ValueError:
            return self.settings.default_statement_day

    async def get_budget_vnd(self) -> int:
        raw = await self.repo.get_setting("monthly_budget_vnd")
        if raw is None:
            return self.settings.default_monthly_budget_vnd
        try:
            return max(0, int(raw))
        except ValueError:
            return self.settings.default_monthly_budget_vnd

    async def get_category_budgets(self) -> dict[str, int]:
        """Return per-category spend limits for cashback groups (default: 3,333,334đ)."""
        limits = dict(DEFAULT_CATEGORY_SPEND_LIMITS_VND)
        for cat_key in VPBANK_Z_JCB_RULES:
            raw = await self.repo.get_setting(f"cat_budget_{cat_key}")
            if raw is None:
                continue
            try:
                val = int(raw)
            except ValueError:
                continue
            if val > 0:
                limits[cat_key] = val
        return limits

    async def set_category_budget(self, cat_key: str, amount_vnd: int) -> None:
        """Persist a custom positive spend limit for a cashback category."""
        if cat_key not in VPBANK_Z_JCB_RULES:
            raise ValueError(f"Danh mục hoàn tiền không hợp lệ: {cat_key!r}")
        if amount_vnd <= 0:
            raise ValueError("Hạn mức danh mục phải lớn hơn 0.")
        await self.repo.set_setting(f"cat_budget_{cat_key}", str(int(amount_vnd)))

    async def reset_category_budgets(self, cat_key: str | None = None) -> None:
        """Delete custom limit override(s), reverting to default 500k cashback cap spend."""
        if cat_key is not None:
            if cat_key not in VPBANK_Z_JCB_RULES:
                raise ValueError(f"Danh mục hoàn tiền không hợp lệ: {cat_key!r}")
            await self.repo.delete_setting(f"cat_budget_{cat_key}")
            return
        for key in VPBANK_Z_JCB_RULES:
            await self.repo.delete_setting(f"cat_budget_{key}")

    async def get_current_cycle(self, ref_date: date | None = None) -> tuple[date, date]:
        today = ref_date or datetime.now(self.tz).date()
        return compute_billing_cycle(today, await self.get_statement_day())

    async def send_to_targets(
        self,
        text: str,
        *,
        reply_markup: Any | None = None,
        tx_id: int | None = None,
    ) -> list[tuple[int, int]]:
        """Send HTML message to shared group chat (if set) or each authorized user DM."""
        sent: list[tuple[int, int]] = []
        targets = self.settings.get_notification_chat_ids()
        bot = self.application.bot
        for chat_id in targets:
            try:
                msg = await bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
                sent.append((chat_id, msg.message_id))
                if tx_id is not None:
                    await self.repo.save_tx_message(tx_id, chat_id, msg.message_id)
            except Exception as exc:
                logger.warning("Failed sending Telegram message to chat_id=%s: %s", chat_id, exc)
        return sent

    async def sync_tx_cards(
        self,
        tx_id: int,
        *,
        exclude_chat_id: int | None = None,
    ) -> None:
        """Edit all other tracked Telegram alert messages for tx_id to stay in sync."""
        tx = await self.repo.get_transaction(tx_id)
        if tx is None:
            return
        spenders = self.settings.get_spenders()
        text = await self.render_tx_card(tx)
        markup = tx_action_keyboard(
            tx_id,
            str(tx["tx_type"]),
            spender=str(tx.get("spender") or "shared"),
            spenders=spenders,
        )
        bot = self.application.bot
        for chat_id, msg_id in await self.repo.get_tx_messages(tx_id):
            if exclude_chat_id is not None and chat_id == exclude_chat_id:
                continue
            try:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=msg_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )
            except Exception as exc:
                if "not modified" not in str(exc).lower():
                    logger.warning(
                        "Failed syncing tx card tx_id=%s chat_id=%s msg_id=%s: %s",
                        tx_id,
                        chat_id,
                        msg_id,
                        exc,
                    )

    async def render_tx_card(self, tx: dict[str, Any]) -> str:
        today = datetime.now(self.tz).date()
        t_start, t_end = self.date_range_iso(today, today)
        today_summary = await self.repo.get_summary_in_range(t_start, t_end)
        cycle_start, cycle_end = await self.get_current_cycle(today)
        c_start, c_end = self.date_range_iso(cycle_start, cycle_end)
        cycle_txs = await self.repo.get_transactions_in_range(c_start, c_end)
        cycle_summary = await self.repo.get_summary_in_range(c_start, c_end)
        category_limits = await self.get_category_budgets()
        cycle_cashback = calculate_cashback_summary(cycle_txs, category_limits=category_limits)
        tx_cashback = estimate_tx_cashback(tx, cycle_txs)
        budget = await self.get_budget_vnd()
        return format_instant_alert(
            tx,
            today_net=today_summary.net_spend,
            cycle_net=cycle_summary.net_spend,
            budget_vnd=budget,
            cycle_start=cycle_start,
            cycle_end=cycle_end,
            tx_cashback=tx_cashback,
            cycle_cashback=cycle_cashback,
            spenders=self.settings.get_spenders(),
        )

    async def build_daily_report(
        self,
        target_date: date | None = None,
        *,
        spender: str | None = None,
    ) -> str:
        today = target_date or datetime.now(self.tz).date()
        spenders = self.settings.get_spenders()
        start_iso, end_iso = self.date_range_iso(today, today)
        txs = await self.repo.get_transactions_in_range(start_iso, end_iso, spender=spender)
        summary = await self.repo.get_summary_in_range(start_iso, end_iso, spender=spender)
        category_limits = await self.get_category_budgets()
        daily_cashback = calculate_cashback_summary(
            txs, apply_caps=False, category_limits=category_limits
        )
        cycle_start, cycle_end = await self.get_current_cycle(today)
        c_start, c_end = self.date_range_iso(cycle_start, cycle_end)
        cycle_txs = await self.repo.get_transactions_in_range(c_start, c_end)
        cycle_summary = await self.repo.get_summary_in_range(c_start, c_end)
        cycle_cashback = calculate_cashback_summary(cycle_txs, category_limits=category_limits)
        budget = await self.get_budget_vnd()
        failed = len(await self.repo.get_failed_emails(limit=50))
        title = f"BÁO CÁO CHI TIÊU — {today.strftime('%d/%m/%Y')}"
        if spender is not None:
            title += f" — {spenders[spender].display}"
        report = format_period_report(
            title,
            txs,
            summary,
            failed_count=failed,
            today=today,
            cashback=daily_cashback,
            show_cashback_caps=False,
            spenders=spenders,
            filtered_spender=spender,
        )
        if spender is None:
            if budget > 0:
                pct = int(round((cycle_summary.net_spend / budget) * 100))
                days_left = (cycle_end - today).days
                report += (
                    f"\n\n📈 Kỳ sao kê {cycle_start.strftime('%d/%m')}–{cycle_end.strftime('%d/%m')}: "
                    f"<b>{format_vnd(cycle_summary.net_spend)}</b> / {format_vnd(budget)} "
                    f"({pct}%, còn {max(0, days_left)} ngày)"
                    f"\n🎁 Hoàn tiền dự kiến kỳ {cycle_start.strftime('%d/%m')}–{cycle_end.strftime('%d/%m')}: "
                    f"<b>{format_vnd(cycle_cashback.total_cashback_vnd)}</b> / "
                    f"{format_vnd(cycle_cashback.total_cap_vnd)} (/cashback)"
                )
            else:
                report += (
                    f"\n\n🎁 Hoàn tiền dự kiến kỳ {cycle_start.strftime('%d/%m')}–{cycle_end.strftime('%d/%m')}: "
                    f"<b>{format_vnd(cycle_cashback.total_cashback_vnd)}</b> / "
                    f"{format_vnd(cycle_cashback.total_cap_vnd)} (/cashback)"
                )
            report += "\n\n" + format_cashback_limits_compact(cycle_cashback)
        return report

    def schedule_push_sync(self) -> None:
        if self._push_task is not None and not self._push_task.done():
            return
        self._push_task = asyncio.create_task(self.run_sync(notify_realtime=True))

    async def run_sync(self, *, notify_realtime: bool = True) -> dict[str, int]:
        """Fetch and ingest new emails safely under an async lock."""
        stats = {"fetched": 0, "inserted": 0, "duplicate": 0, "ignored": 0, "failed": 0}
        async with self.sync_lock:
            sync_state = await self.repo.get_sync_state(self.settings.imap_folder)
            try:
                messages, uidvalidity, new_last_uid, is_backfill = await asyncio.to_thread(
                    self.fetcher.fetch_new_emails,
                    sync_state,
                )
            except Exception as exc:
                logger.exception("IMAP fetch failed: %s", exc)
                return stats

            stats["fetched"] = len(messages)
            now = datetime.now(self.tz)
            max_age = timedelta(minutes=self.settings.realtime_alert_max_age_minutes)
            fresh_txs: list[dict[str, Any]] = []
            batch_txs: list[dict[str, Any]] = []
            fresh_failed_subjects: list[str] = []

            for email_msg in messages:
                result = await self.pipeline.process_email(email_msg)
                stats[result.status] += 1
                is_stale = is_backfill or (now - email_msg.received_at) > max_age
                if result.status == "inserted" and result.transaction is not None:
                    if is_stale:
                        batch_txs.append(result.transaction)
                    else:
                        fresh_txs.append(result.transaction)
                elif result.status == "failed" and not is_stale:
                    fresh_failed_subjects.append(email_msg.subject)

            await self.repo.update_sync_state(
                folder=self.settings.imap_folder,
                uidvalidity=uidvalidity,
                last_uid=new_last_uid,
                synced_at=now.isoformat(),
            )

            targets = self.settings.get_notification_chat_ids()
            if not notify_realtime or not targets:
                return stats

            spenders = self.settings.get_spenders()
            for tx in fresh_txs:
                card = await self.render_tx_card(tx)
                markup = tx_action_keyboard(
                    int(tx["id"]),
                    str(tx["tx_type"]),
                    spender=str(tx.get("spender") or "shared"),
                    spenders=spenders,
                )
                await self.send_to_targets(card, reply_markup=markup, tx_id=int(tx["id"]))
                await self.repo.mark_transaction_notified(int(tx["id"]), now.isoformat())

            if batch_txs:
                summary_msg = format_backfill_summary(
                    batch_txs,
                    failed_count=stats["failed"],
                )
                await self.send_to_targets(summary_msg)
                for tx in batch_txs:
                    await self.repo.mark_transaction_notified(int(tx["id"]), now.isoformat())

            for subj in fresh_failed_subjects[:3]:
                await self.send_to_targets(
                    "⚠️ <b>Không thể parse email mới:</b>\n"
                    f"{html.escape(subj)}\nXem chi tiết bằng /failed."
                )

        return stats


async def _poll_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime: BotRuntime = context.bot_data["runtime"]
    await runtime.run_sync(notify_realtime=True)


async def _daily_report_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime: BotRuntime = context.bot_data["runtime"]
    if not runtime.settings.get_notification_chat_ids():
        return
    today = datetime.now(runtime.tz).date()
    start_iso, end_iso = runtime.date_range_iso(today, today)
    summary = await runtime.repo.get_summary_in_range(start_iso, end_iso)
    if summary.tx_count == 0 and not runtime.settings.send_zero_spend_report:
        return
    report = await runtime.build_daily_report(today)
    await runtime.send_to_targets(report)


def register_jobs(application: Application, settings: Settings) -> None:
    """Register periodic IMAP fallback polling and daily summary report jobs."""
    job_queue = application.job_queue
    if job_queue is None:
        raise RuntimeError("JobQueue chưa sẵn sàng — kiểm tra python-telegram-bot[job-queue].")

    hour, minute = settings.parse_daily_report_time()
    tz = ZoneInfo(settings.timezone)

    job_queue.run_daily(
        _daily_report_job,
        time=dt_time(hour=hour, minute=minute, tzinfo=tz),
        name="daily_expense_report",
    )
    job_queue.run_repeating(
        _poll_job,
        interval=max(30, settings.imap_poll_fallback_seconds),
        first=10,
        name="imap_poll_fallback",
    )


def build_application(
    settings: Settings,
    db: Database,
    repo: ExpenseRepository | None,
    llm_client: LLMClient | None,
    *,
    start_idle_watcher: bool = True,
) -> tuple[Application, BotRuntime]:
    """Build and configure the Telegram Application and BotRuntime."""

    async def _post_init(app: Application) -> None:
        runtime: BotRuntime = app.bot_data["runtime"]
        await runtime.ensure_ready()
        if start_idle_watcher:
            loop = asyncio.get_running_loop()
            runtime.idle_watcher = ImapIdleWatcher(
                settings,
                loop=loop,
                on_new_mail=runtime.schedule_push_sync,
            )
            runtime.idle_watcher.start()

    async def _post_shutdown(app: Application) -> None:
        runtime: BotRuntime = app.bot_data["runtime"]
        if runtime.idle_watcher is not None:
            runtime.idle_watcher.stop()
        await runtime.db.close()

    builder = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .connect_timeout(settings.telegram_connect_timeout)
        .get_updates_connect_timeout(settings.telegram_connect_timeout)
        .read_timeout(30.0)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
    )
    if proxy_url := settings.telegram_proxy_url.strip():
        builder = builder.proxy(proxy_url).get_updates_proxy(proxy_url)
    if base_url := settings.normalized_telegram_base_url():
        builder = builder.base_url(base_url)
    application = builder.build()

    runtime = BotRuntime(settings, db, repo, llm_client, application)
    application.bot_data["runtime"] = runtime

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("today", cmd_today))
    application.add_handler(CommandHandler("cycle", cmd_cycle))
    application.add_handler(CommandHandler("cashback", cmd_cashback))
    application.add_handler(CommandHandler("month", cmd_month))
    application.add_handler(CommandHandler("tag", cmd_tag))
    application.add_handler(CommandHandler("add", cmd_add))
    application.add_handler(CommandHandler("budget", cmd_budget))
    application.add_handler(CommandHandler("setcycle", cmd_setcycle))
    application.add_handler(CommandHandler("sync", cmd_sync))
    application.add_handler(CommandHandler("failed", cmd_failed))
    application.add_handler(CommandHandler("export", cmd_export))
    application.add_handler(CommandHandler("status", cmd_status))
    application.add_handler(CommandHandler("cancel", cmd_cancel))
    application.add_handler(CallbackQueryHandler(handle_callback_query))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_reply))

    register_jobs(application, settings)
    return application, runtime


def create_llm_client(settings: Settings) -> LLMClient | None:
    """Create GeminiLLMClient when enabled and GEMINI_API_KEY is present."""
    if not settings.llm_enabled or not settings.gemini_api_key.strip():
        return None
    return GeminiLLMClient(api_key=settings.gemini_api_key.strip(), model=settings.gemini_model)


class ExpenseBotApp:
    """High-level lifecycle runner for the Telegram expense bot."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def run(self) -> None:
        """Build Application (opening SQLite inside PTB's loop) and start long polling."""
        self._settings.validate_for_bot()
        db = Database(self._settings.database_path)
        llm_client = create_llm_client(self._settings)
        application, _ = build_application(self._settings, db, None, llm_client)
        logger.info("Starting expense-bot with Telegram long polling...")
        application.run_polling(drop_pending_updates=False, bootstrap_retries=3)
