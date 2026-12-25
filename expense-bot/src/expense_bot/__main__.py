"""CLI entrypoint for expense-bot: run, parse-eml, and sync-once."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from expense_bot.bot.app import ExpenseBotApp, create_llm_client
from expense_bot.cashback import estimate_tx_cashback
from expense_bot.config import Settings
from expense_bot.db.database import Database
from expense_bot.db.repo import ExpenseRepository
from expense_bot.mail.cleaner import parse_raw_eml
from expense_bot.mail.imap_watcher import ImapFetcher
from expense_bot.parser.pipeline import ExpensePipeline, preview_email
from expense_bot.reports.formatter import format_instant_alert


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    # Prevent httpx INFO logs from printing full Telegram URLs containing the bot token.
    for logger_name in ("httpx", "httpx2", "httpcore", "httpcore2", "google_genai.models"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)


async def _cmd_parse_eml(path: Path, use_llm: bool, settings: Settings) -> int:
    if not path.is_file():
        print(f"Không tìm thấy file: {path}", file=sys.stderr)
        return 1
    raw_bytes = path.read_bytes()
    email_msg = parse_raw_eml(raw_bytes, tz_name=settings.timezone)
    llm_client = create_llm_client(settings) if use_llm else None
    outcome = await preview_email(
        email_msg,
        llm_client=llm_client,
        tz_name=settings.timezone,
    )
    print(json.dumps(outcome.model_dump(mode="json"), ensure_ascii=False, indent=2))
    if outcome.transaction is not None:
        tx_dict = outcome.transaction.model_dump()
        tx_dict["tx_time"] = outcome.transaction.tx_time.isoformat()
        print("\n--- Telegram Alert Preview ---")
        print(
            format_instant_alert(
                tx_dict,
                today_net=tx_dict["amount_vnd"] if tx_dict["tx_type"] == "purchase" else 0,
                cycle_net=tx_dict["amount_vnd"] if tx_dict["tx_type"] == "purchase" else 0,
                budget_vnd=settings.default_monthly_budget_vnd,
                tx_cashback=estimate_tx_cashback(tx_dict),
            )
        )
    return 0 if outcome.status in ("parsed", "ignored") else 2


async def _cmd_sync_once(settings: Settings) -> int:
    settings.validate_for_imap()
    db = Database(settings.database_path)
    await db.connect()
    try:
        repo = ExpenseRepository(db.conn)
        llm_client = create_llm_client(settings)
        pipeline = ExpensePipeline(
            repo,
            llm_client,
            tz_name=settings.timezone,
            default_statement_day=settings.default_statement_day,
            default_monthly_budget_vnd=settings.default_monthly_budget_vnd,
        )
        fetcher = ImapFetcher(settings)
        sync_state = await repo.get_sync_state(settings.imap_folder)
        messages, uidvalidity, new_last_uid, is_backfill = await asyncio.to_thread(
            fetcher.fetch_new_emails,
            sync_state,
        )
        counts = {"fetched": len(messages), "inserted": 0, "duplicate": 0, "ignored": 0, "failed": 0}
        for msg in messages:
            res = await pipeline.process_email(msg)
            counts[res.status] += 1
        await repo.update_sync_state(
            folder=settings.imap_folder,
            uidvalidity=uidvalidity,
            last_uid=new_last_uid,
        )
        print(
            json.dumps(
                {**counts, "is_backfill": is_backfill, "last_uid": new_last_uid},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    finally:
        await db.close()


async def _cmd_list_folders(settings: Settings) -> int:
    settings.validate_for_imap()
    fetcher = ImapFetcher(settings)
    folders = await asyncio.to_thread(fetcher.list_folders)
    for name in folders:
        print(name)
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="expense-bot",
        description="VPBank credit card expense Telegram bot (Gmail IMAP + Hybrid Regex/Gemini).",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("run", help="Chạy Telegram bot + IMAP IDLE watcher (mặc định)")

    parse_cmd = sub.add_parser("parse-eml", help="Parse thử 1 file .eml cục bộ (không ghi DB)")
    parse_cmd.add_argument("path", type=Path, help="Đường dẫn tới file .eml")
    parse_cmd.add_argument(
        "--use-llm",
        action="store_true",
        help="Bật gọi Gemini API khi merchant mới hoặc regex không khớp",
    )

    sub.add_parser("sync-once", help="Quét Gmail IMAP 1 lần và lưu vào SQLite")
    sub.add_parser("list-folders", help="Liệt kê toàn bộ nhãn/thư mục Gmail IMAP hiện có")

    args = parser.parse_args(argv)
    settings = Settings()
    _configure_logging(settings.log_level)

    cmd = args.command or "run"
    if cmd == "run":
        ExpenseBotApp(settings).run()
    elif cmd == "parse-eml":
        raise SystemExit(asyncio.run(_cmd_parse_eml(args.path, args.use_llm, settings)))
    elif cmd == "sync-once":
        raise SystemExit(asyncio.run(_cmd_sync_once(settings)))
    elif cmd == "list-folders":
        raise SystemExit(asyncio.run(_cmd_list_folders(settings)))


if __name__ == "__main__":
    main()
