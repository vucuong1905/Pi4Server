"""Database schema creation and default seed data."""

from __future__ import annotations

from datetime import UTC, datetime

import aiosqlite

from expense_bot.categories import DEFAULT_MERCHANT_RULES

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS raw_emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    imap_uid INTEGER,
    message_id TEXT NOT NULL UNIQUE,
    sender TEXT NOT NULL,
    subject TEXT NOT NULL,
    received_at TEXT NOT NULL,
    parse_tier TEXT NOT NULL DEFAULT 'none',
    parse_status TEXT NOT NULL,
    error_msg TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_id INTEGER REFERENCES raw_emails(id) ON DELETE SET NULL,
    tx_code TEXT,
    card_brand TEXT NOT NULL DEFAULT '',
    card_last4 TEXT NOT NULL DEFAULT '',
    tx_time TEXT NOT NULL,
    amount_vnd INTEGER NOT NULL,
    original_amount REAL,
    original_currency TEXT NOT NULL DEFAULT 'VND',
    available_limit_vnd INTEGER,
    tx_type TEXT NOT NULL,
    merchant_raw TEXT NOT NULL,
    merchant_clean TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'khac',
    note TEXT NOT NULL DEFAULT '',
    dedup_key TEXT NOT NULL UNIQUE,
    is_manual INTEGER NOT NULL DEFAULT 0,
    notified_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS category_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    merchant_pattern TEXT NOT NULL UNIQUE,
    merchant_alias TEXT NOT NULL,
    category TEXT NOT NULL,
    source TEXT NOT NULL,
    hit_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS credit_cards (
    card_last4 TEXT PRIMARY KEY,
    card_brand TEXT NOT NULL DEFAULT '',
    card_name TEXT NOT NULL DEFAULT '',
    statement_day INTEGER NOT NULL DEFAULT 20,
    monthly_budget_vnd INTEGER NOT NULL DEFAULT 15000000,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_state (
    folder TEXT PRIMARY KEY,
    uidvalidity INTEGER NOT NULL DEFAULT 0,
    last_uid INTEGER NOT NULL DEFAULT 0,
    last_sync_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_transactions_tx_time ON transactions(tx_time);
CREATE INDEX IF NOT EXISTS idx_transactions_tx_type ON transactions(tx_type);
CREATE INDEX IF NOT EXISTS idx_transactions_card_last4 ON transactions(card_last4);
CREATE INDEX IF NOT EXISTS idx_raw_emails_parse_status ON raw_emails(parse_status);
"""


async def init_db(conn: aiosqlite.Connection) -> None:
    """Create tables, indexes, and seed default merchant classification rules."""
    await conn.executescript(SCHEMA_SQL)
    now_iso = datetime.now(UTC).isoformat()
    await conn.executemany(
        """
        INSERT INTO category_rules
            (merchant_pattern, merchant_alias, category, source, hit_count, updated_at)
        VALUES (?, ?, ?, 'default', 0, ?)
        ON CONFLICT(merchant_pattern) DO UPDATE SET
            merchant_alias = excluded.merchant_alias,
            category = excluded.category,
            updated_at = excluded.updated_at
        WHERE category_rules.source = 'default'
        """,
        [(pattern.upper(), alias, category, now_iso) for pattern, alias, category in DEFAULT_MERCHANT_RULES],
    )
    await conn.commit()
