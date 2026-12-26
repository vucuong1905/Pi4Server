"""Repository layer for transactions, emails, rules, cards, and sync state."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import aiosqlite

_SOURCE_PRIORITY = {"user": 0, "llm": 1, "default": 2}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def compute_billing_cycle(ref_date: date, statement_day: int) -> tuple[date, date]:
    """Compute inclusive (start_date, end_date) for a credit card billing cycle."""
    day = max(1, min(28, statement_day))
    if ref_date.day > day:
        start = date(ref_date.year, ref_date.month, day) + timedelta(days=1)
        next_y, next_m = _shift_month(ref_date.year, ref_date.month, 1)
        end = date(next_y, next_m, day)
    else:
        prev_y, prev_m = _shift_month(ref_date.year, ref_date.month, -1)
        start = date(prev_y, prev_m, day) + timedelta(days=1)
        end = date(ref_date.year, ref_date.month, day)
    return start, end


@dataclass
class CategoryTotals:
    """Spend breakdown for a single category."""

    net_vnd: int = 0
    count: int = 0


@dataclass
class SpenderTotals:
    """Spend breakdown for a single spender (oc, ech, shared)."""

    net_vnd: int = 0
    count: int = 0


@dataclass
class PeriodSummary:
    """Aggregated metrics for a time window."""

    total_purchase: int = 0
    total_fee: int = 0
    total_refund: int = 0
    net_spend: int = 0
    tx_count: int = 0
    by_category: dict[str, CategoryTotals] = field(default_factory=dict)
    by_spender: dict[str, SpenderTotals] = field(default_factory=dict)


class ExpenseRepository:
    """Async data-access helper wrapping an open aiosqlite connection."""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn

    async def email_exists(self, message_id: str) -> bool:
        async with self._conn.execute(
            "SELECT 1 FROM raw_emails WHERE message_id = ? LIMIT 1",
            (message_id,),
        ) as cursor:
            return (await cursor.fetchone()) is not None

    async def save_raw_email(
        self,
        *,
        imap_uid: int | None,
        message_id: str,
        sender: str,
        subject: str,
        received_at: str,
        parse_tier: str,
        parse_status: str,
        error_msg: str | None = None,
    ) -> int:
        async with self._conn.execute(
            """
            INSERT INTO raw_emails
                (imap_uid, message_id, sender, subject, received_at, parse_tier, parse_status, error_msg, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                imap_uid,
                message_id,
                sender,
                subject,
                received_at,
                parse_tier,
                parse_status,
                error_msg,
                _now_iso(),
            ),
        ) as cursor:
            row_id = int(cursor.lastrowid)
        await self._conn.commit()
        return row_id

    async def insert_transaction(
        self,
        *,
        email_id: int | None,
        tx_code: str | None,
        card_brand: str,
        card_last4: str,
        tx_time: str,
        amount_vnd: int,
        original_amount: float | None,
        original_currency: str,
        available_limit_vnd: int | None,
        tx_type: str,
        merchant_raw: str,
        merchant_clean: str,
        category: str,
        note: str,
        dedup_key: str,
        spender: str = "shared",
        is_manual: bool = False,
        notified_at: str | None = None,
    ) -> tuple[int | None, bool]:
        """Insert a transaction. Returns (tx_id, True) or (None, False) if duplicate."""
        try:
            async with self._conn.execute(
                """
                INSERT INTO transactions (
                    email_id, tx_code, card_brand, card_last4, tx_time,
                    amount_vnd, original_amount, original_currency, available_limit_vnd,
                    tx_type, merchant_raw, merchant_clean, category, spender, note,
                    dedup_key, is_manual, notified_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    email_id,
                    tx_code,
                    card_brand,
                    card_last4,
                    tx_time,
                    int(amount_vnd),
                    original_amount,
                    original_currency or "VND",
                    available_limit_vnd,
                    tx_type,
                    merchant_raw,
                    merchant_clean,
                    category,
                    spender or "shared",
                    note,
                    dedup_key,
                    1 if is_manual else 0,
                    notified_at,
                    _now_iso(),
                ),
            ) as cursor:
                tx_id = int(cursor.lastrowid)
            await self._conn.commit()
            return tx_id, True
        except sqlite3.IntegrityError:
            return None, False

    async def mark_transaction_notified(self, tx_id: int, ts_iso: str | None = None) -> None:
        await self._conn.execute(
            "UPDATE transactions SET notified_at = ? WHERE id = ?",
            (ts_iso or _now_iso(), tx_id),
        )
        await self._conn.commit()

    async def get_transaction(self, tx_id: int) -> dict[str, Any] | None:
        async with self._conn.execute(
            "SELECT * FROM transactions WHERE id = ?",
            (tx_id,),
        ) as cursor:
            row = await cursor.fetchone()
        return dict(row) if row else None

    async def update_transaction_category(self, tx_id: int, category: str) -> None:
        await self._conn.execute(
            "UPDATE transactions SET category = ? WHERE id = ?",
            (category, tx_id),
        )
        await self._conn.commit()

    async def update_transaction_spender(self, tx_id: int, spender: str) -> None:
        await self._conn.execute(
            "UPDATE transactions SET spender = ? WHERE id = ?",
            (spender or "shared", tx_id),
        )
        await self._conn.commit()

    async def update_transaction_type(self, tx_id: int, tx_type: str) -> None:
        await self._conn.execute(
            "UPDATE transactions SET tx_type = ? WHERE id = ?",
            (tx_type, tx_id),
        )
        await self._conn.commit()

    async def update_transaction_note(self, tx_id: int, note: str) -> None:
        await self._conn.execute(
            "UPDATE transactions SET note = ? WHERE id = ?",
            (note.strip(), tx_id),
        )
        await self._conn.commit()

    async def save_tx_message(self, tx_id: int, chat_id: int, message_id: int) -> None:
        await self._conn.execute(
            """
            INSERT OR REPLACE INTO tx_messages (tx_id, chat_id, message_id)
            VALUES (?, ?, ?)
            """,
            (tx_id, int(chat_id), int(message_id)),
        )
        await self._conn.commit()

    async def get_tx_messages(self, tx_id: int) -> list[tuple[int, int]]:
        async with self._conn.execute(
            "SELECT chat_id, message_id FROM tx_messages WHERE tx_id = ?",
            (tx_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [(int(row["chat_id"]), int(row["message_id"])) for row in rows]

    async def find_matching_rule(self, merchant_raw: str) -> dict[str, Any] | None:
        """Find highest-priority matching merchant rule (user > llm > default, longest pattern)."""
        needle = merchant_raw.upper().strip()
        if not needle:
            return None
        async with self._conn.execute("SELECT * FROM category_rules") as cursor:
            rows = await cursor.fetchall()
        matches: list[aiosqlite.Row] = []
        for row in rows:
            pattern = str(row["merchant_pattern"]).upper()
            if pattern and pattern in needle:
                matches.append(row)
        if not matches:
            return None
        matches.sort(
            key=lambda r: (
                _SOURCE_PRIORITY.get(str(r["source"]), 99),
                -len(str(r["merchant_pattern"])),
            )
        )
        best = dict(matches[0])
        await self._conn.execute(
            "UPDATE category_rules SET hit_count = hit_count + 1 WHERE id = ?",
            (best["id"],),
        )
        await self._conn.commit()
        return best

    async def upsert_category_rule(
        self,
        *,
        pattern: str,
        alias: str,
        category: str,
        source: str,
    ) -> bool:
        """Insert or update a category rule. Never lets non-user sources overwrite user rules."""
        norm_pattern = " ".join(pattern.upper().split())
        if not norm_pattern:
            return False
        async with self._conn.execute(
            "SELECT source FROM category_rules WHERE merchant_pattern = ?",
            (norm_pattern,),
        ) as cursor:
            existing = await cursor.fetchone()
        if existing is not None:
            existing_source = str(existing["source"])
            if existing_source == "user" and source != "user":
                return False
            await self._conn.execute(
                """
                UPDATE category_rules
                SET merchant_alias = ?, category = ?, source = ?, updated_at = ?
                WHERE merchant_pattern = ?
                """,
                (alias.strip(), category, source, _now_iso(), norm_pattern),
            )
        else:
            await self._conn.execute(
                """
                INSERT INTO category_rules
                    (merchant_pattern, merchant_alias, category, source, hit_count, updated_at)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (norm_pattern, alias.strip(), category, source, _now_iso()),
            )
        await self._conn.commit()
        return True

    async def upsert_credit_card(
        self,
        *,
        card_last4: str,
        card_brand: str,
        default_statement_day: int,
        default_budget_vnd: int,
    ) -> None:
        if not card_last4:
            return
        await self._conn.execute(
            """
            INSERT INTO credit_cards
                (card_last4, card_brand, card_name, statement_day, monthly_budget_vnd, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(card_last4) DO UPDATE SET
                card_brand = CASE WHEN excluded.card_brand != '' THEN excluded.card_brand ELSE credit_cards.card_brand END,
                updated_at = excluded.updated_at
            """,
            (
                card_last4,
                card_brand,
                f"VPBank {card_brand} *{card_last4}".strip(),
                max(1, min(28, default_statement_day)),
                max(0, default_budget_vnd),
                _now_iso(),
            ),
        )
        await self._conn.commit()

    async def get_transactions_in_range(
        self,
        start_iso: str,
        end_iso: str,
        *,
        spender: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch transactions with tx_time in [start_iso, end_iso] ordered chronologically."""
        if spender is not None:
            sql = """
                SELECT * FROM transactions
                WHERE tx_time >= ? AND tx_time <= ? AND spender = ?
                ORDER BY tx_time ASC, id ASC
            """
            params: tuple[Any, ...] = (start_iso, end_iso, spender)
        else:
            sql = """
                SELECT * FROM transactions
                WHERE tx_time >= ? AND tx_time <= ?
                ORDER BY tx_time ASC, id ASC
            """
            params = (start_iso, end_iso)
        async with self._conn.execute(sql, params) as cursor:
            rows = await cursor.fetchall()
        return [dict(r) for r in rows]

    async def get_summary_in_range(
        self,
        start_iso: str,
        end_iso: str,
        *,
        spender: str | None = None,
    ) -> PeriodSummary:
        """Compute spend summary excluding card_payment and ignored transactions."""
        rows = await self.get_transactions_in_range(start_iso, end_iso, spender=spender)
        summary = PeriodSummary(
            by_spender={"oc": SpenderTotals(), "ech": SpenderTotals(), "shared": SpenderTotals()}
        )
        for tx in rows:
            tx_type = tx["tx_type"]
            amount = int(tx["amount_vnd"])
            category = str(tx["category"] or "khac")
            tx_spender = str(tx.get("spender") or "shared")
            if tx_spender not in summary.by_spender:
                tx_spender = "shared"
            sp_totals = summary.by_spender[tx_spender]
            if tx_type == "purchase":
                summary.total_purchase += amount
                summary.tx_count += 1
                cat = summary.by_category.setdefault(category, CategoryTotals())
                cat.net_vnd += amount
                cat.count += 1
                sp_totals.net_vnd += amount
                sp_totals.count += 1
            elif tx_type == "fee_interest":
                summary.total_fee += amount
                summary.tx_count += 1
                cat = summary.by_category.setdefault(category, CategoryTotals())
                cat.net_vnd += amount
                cat.count += 1
                sp_totals.net_vnd += amount
                sp_totals.count += 1
            elif tx_type == "refund":
                summary.total_refund += amount
                summary.tx_count += 1
                cat = summary.by_category.setdefault(category, CategoryTotals())
                cat.net_vnd -= amount
                cat.count += 1
                sp_totals.net_vnd -= amount
                sp_totals.count += 1
            # card_payment and ignored are intentionally excluded from spend metrics.
        summary.net_spend = summary.total_purchase + summary.total_fee - summary.total_refund
        return summary

    async def get_failed_emails(self, limit: int = 10) -> list[dict[str, Any]]:
        async with self._conn.execute(
            """
            SELECT * FROM raw_emails
            WHERE parse_status = 'failed'
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [dict(r) for r in rows]

    async def get_sync_state(self, folder: str) -> dict[str, Any] | None:
        async with self._conn.execute(
            "SELECT * FROM sync_state WHERE folder = ?",
            (folder,),
        ) as cursor:
            row = await cursor.fetchone()
        return dict(row) if row else None

    async def update_sync_state(
        self,
        *,
        folder: str,
        uidvalidity: int,
        last_uid: int,
        synced_at: str | None = None,
    ) -> None:
        await self._conn.execute(
            """
            INSERT INTO sync_state (folder, uidvalidity, last_uid, last_sync_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(folder) DO UPDATE SET
                uidvalidity = excluded.uidvalidity,
                last_uid = excluded.last_uid,
                last_sync_at = excluded.last_sync_at
            """,
            (folder, uidvalidity, last_uid, synced_at or _now_iso()),
        )
        await self._conn.commit()

    async def get_setting(self, key: str, default: str | None = None) -> str | None:
        async with self._conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (key,),
        ) as cursor:
            row = await cursor.fetchone()
        return str(row["value"]) if row else default

    async def set_setting(self, key: str, value: str) -> None:
        await self._conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, _now_iso()),
        )
        await self._conn.commit()

    async def delete_setting(self, key: str) -> None:
        await self._conn.execute(
            "DELETE FROM app_settings WHERE key = ?",
            (key,),
        )
        await self._conn.commit()

    async def get_stats(self) -> dict[str, int]:
        stats: dict[str, int] = {}
        queries = {
            "transactions": "SELECT COUNT(*) AS c FROM transactions",
            "learned_rules": "SELECT COUNT(*) AS c FROM category_rules WHERE source IN ('user', 'llm')",
            "user_rules": "SELECT COUNT(*) AS c FROM category_rules WHERE source = 'user'",
            "failed_emails": "SELECT COUNT(*) AS c FROM raw_emails WHERE parse_status = 'failed'",
        }
        for name, sql in queries.items():
            async with self._conn.execute(sql) as cursor:
                row = await cursor.fetchone()
                stats[name] = int(row["c"]) if row else 0
        return stats
