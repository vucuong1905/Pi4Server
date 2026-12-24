"""Read-only Gmail IMAP fetcher and IDLE push watcher."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from imapclient import IMAPClient

from expense_bot.config import Settings
from expense_bot.mail.cleaner import RawEmailMessage, parse_raw_eml

logger = logging.getLogger(__name__)


class ImapFetcher:
    """Fetches new emails read-only (never touches \\Seen flags)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def fetch_new_emails(
        self,
        sync_state: dict[str, Any] | None,
    ) -> tuple[list[RawEmailMessage], int, int, bool]:
        """Connect, fetch new messages from configured label, and return metadata.

        Returns (messages, uidvalidity, new_last_uid, is_backfill).
        """
        s = self._settings
        tz = ZoneInfo(s.timezone)
        prev_uidvalidity = int(sync_state["uidvalidity"]) if sync_state else 0
        prev_last_uid = int(sync_state["last_uid"]) if sync_state else 0

        with IMAPClient(s.imap_host, port=s.imap_port, ssl=True, timeout=30) as client:
            client.login(s.gmail_email, s.gmail_app_password)
            status = client.select_folder(s.imap_folder, readonly=True)
            uidvalidity = int(status.get(b"UIDVALIDITY", 0))
            uidnext = int(status.get(b"UIDNEXT", 1))

            if prev_uidvalidity == uidvalidity and prev_last_uid > 0:
                # Two separate search tokens; IMAP may still return max UID <= last_uid.
                raw_uids = client.search(["UID", f"{prev_last_uid + 1}:*"])
                uids = sorted(int(u) for u in raw_uids if int(u) > prev_last_uid)
                is_backfill = False
                new_last_uid = max([prev_last_uid, *uids])
            else:
                since_date = datetime.now(tz).date() - timedelta(days=s.imap_initial_lookback_days)
                raw_uids = client.search(["SINCE", since_date])
                uids = sorted(int(u) for u in raw_uids)
                is_backfill = True
                if uids:
                    new_last_uid = max(uids)
                else:
                    new_last_uid = max(0, uidnext - 1)

            if not uids:
                return [], uidvalidity, new_last_uid, is_backfill

            fetched = client.fetch(uids, ["BODY.PEEK[]"])
            messages: list[RawEmailMessage] = []
            for uid in uids:
                entry = fetched.get(uid)
                if not entry:
                    continue
                raw_bytes = entry.get(b"BODY[]") or entry.get(b"RFC822")
                if not raw_bytes:
                    continue
                messages.append(parse_raw_eml(raw_bytes, uid=uid, tz_name=s.timezone))

        return messages, uidvalidity, new_last_uid, is_backfill


class ImapIdleWatcher:
    """Background daemon thread listening for IMAP IDLE EXISTS notifications."""

    def __init__(
        self,
        settings: Settings,
        loop: asyncio.AbstractEventLoop,
        on_new_mail: Callable[[], None],
    ) -> None:
        self._settings = settings
        self._loop = loop
        self._on_new_mail = on_new_mail
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected: bool = False
        self.last_error: str | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="imap-idle-watcher", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self.connected = False

    def _notify(self) -> None:
        try:
            self._loop.call_soon_threadsafe(self._on_new_mail)
        except RuntimeError:
            # Event loop already closed during shutdown.
            pass

    def _run(self) -> None:
        s = self._settings
        backoff = 5
        while not self._stop_event.is_set():
            try:
                with IMAPClient(s.imap_host, port=s.imap_port, ssl=True, timeout=30) as client:
                    client.login(s.gmail_email, s.gmail_app_password)
                    client.select_folder(s.imap_folder, readonly=True)
                    self.connected = True
                    self.last_error = None
                    backoff = 5
                    logger.info("IMAP IDLE connected on folder '%s'", s.imap_folder)

                    while not self._stop_event.is_set():
                        client.idle()
                        idle_start = time.monotonic()
                        try:
                            while not self._stop_event.is_set():
                                responses = client.idle_check(timeout=10)
                                if any(
                                    len(resp) >= 2 and resp[1] in (b"EXISTS", b"RECENT")
                                    for resp in responses
                                ):
                                    logger.info("IMAP IDLE push received: new mail available")
                                    self._notify()
                                    break
                                if time.monotonic() - idle_start >= s.imap_idle_renew_seconds:
                                    break
                        finally:
                            try:
                                client.idle_done()
                            except Exception:
                                pass
                        if not self._stop_event.is_set():
                            client.noop()
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                logger.warning("IMAP IDLE disconnected (%s); reconnecting in %ss", exc, backoff)
                if self._stop_event.wait(timeout=backoff):
                    break
                backoff = min(backoff * 2, 120)
        self.connected = False
