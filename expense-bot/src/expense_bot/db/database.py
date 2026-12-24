"""SQLite async connection wrapper configured with WAL mode."""

from __future__ import annotations

from pathlib import Path

import aiosqlite

from expense_bot.db.migrations import init_db


class Database:
    """Manages an async SQLite connection lifecycle."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._conn: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database chưa được khởi tạo. Gọi await db.connect() trước.")
        return self._conn

    async def connect(self) -> None:
        """Open SQLite connection, apply pragmas, and run schema migrations."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA synchronous=NORMAL;")
        await conn.execute("PRAGMA foreign_keys=ON;")
        await conn.execute("PRAGMA busy_timeout=5000;")
        await init_db(conn)
        self._conn = conn

    async def close(self) -> None:
        """Close the underlying SQLite connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
