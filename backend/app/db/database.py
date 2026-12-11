"""aiosqlite connection/pool helpers for the two SQLite databases (plan §4, R6).

Two DBs, one policy (REVIEW R6 — thin-RAM mitigation):

* ``data/campaigns.db`` — live campaign state (``schema.sql``).
* ``data/content.db``   — reusable reference data (``content_schema.sql``).

Every connection gets: ``journal_mode=WAL``, ``busy_timeout`` (wait rather than
fail under contention), ``foreign_keys=ON`` (plan §4), ``synchronous=NORMAL``
(the WAL-safe durability trade), and a **small page cache** (1 MiB per
connection, ``PRAGMA cache_size=-1024``) so two DBs × several connections stay
cheap on a RAM-constrained box. Nothing here touches strata model/memory caps.

Transactions are managed EXPLICITLY by callers (``isolation_level=None`` →
sqlite3 autocommit mode): the time machine (``repositories.restore_turn_snapshot``)
wraps multi-table restores in one ``BEGIN IMMEDIATE`` … ``COMMIT`` so a failure
mid-restore rolls the whole receipt back atomically (R5). Implicit sqlite3
transaction control would make that interleaving fragile.

No heavy pooling: v1 is single-process; the WS hub (V5) holds one connection
per campaign room. ``DatabasePool`` below is a bounded idle-connection helper
for the rare case of concurrent short-lived readers/writers on one path.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

from app.config import REPO_ROOT

SCHEMA_FILE = Path(__file__).resolve().with_name("schema.sql")
CONTENT_SCHEMA_FILE = Path(__file__).resolve().with_name("content_schema.sql")

#: Wait this long (ms) on a locked DB before raising ``sqlite3.OperationalError``.
DEFAULT_BUSY_TIMEOUT_MS = 5000
#: Per-connection page cache in KiB — deliberately small (R6, thin RAM).
DEFAULT_CACHE_KIB = 1024
#: Max idle connections kept per ``DatabasePool``.
DEFAULT_MAX_CONNECTIONS = 2


def resolve_db_path(configured: str | Path) -> Path:
    """Resolve a configured DB path: absolute → as-is; relative → repo-root relative."""
    p = Path(configured)
    return p if p.is_absolute() else (REPO_ROOT / p).resolve()


async def configure_connection(
    conn: aiosqlite.Connection,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    cache_kib: int = DEFAULT_CACHE_KIB,
) -> None:
    """Apply the per-connection PRAGMA policy (WAL, FK, busy_timeout, small cache)."""
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    await conn.execute("PRAGMA foreign_keys=ON")
    await conn.execute("PRAGMA synchronous=NORMAL")
    await conn.execute(f"PRAGMA cache_size=-{int(cache_kib)}")


async def connect(
    path: str | Path,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    cache_kib: int = DEFAULT_CACHE_KIB,
) -> aiosqlite.Connection:
    """Open a configured connection (autocommit mode; caller manages transactions)."""
    conn = await aiosqlite.connect(str(path), isolation_level=None)
    conn.row_factory = aiosqlite.Row
    await configure_connection(conn, busy_timeout_ms=busy_timeout_ms, cache_kib=cache_kib)
    return conn


async def apply_schema(conn: aiosqlite.Connection, schema_path: Path) -> None:
    """Execute a ``.sql`` schema file (idempotent: ``CREATE ... IF NOT EXISTS``)."""
    await conn.executescript(schema_path.read_text(encoding="utf-8"))


async def init_campaigns_db(path: str | Path | None = None) -> aiosqlite.Connection:
    """Open (creating parents as needed) and schema-initialize ``campaigns.db``."""
    db_path = resolve_db_path(path) if path is not None else resolve_db_path("./data/campaigns.db")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = await connect(db_path)
    await apply_schema(conn, SCHEMA_FILE)
    return conn


async def init_content_db(path: str | Path | None = None) -> aiosqlite.Connection:
    """Open (creating parents as needed) and schema-initialize ``content.db``."""
    db_path = resolve_db_path(path) if path is not None else resolve_db_path("./data/content.db")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = await connect(db_path)
    await apply_schema(conn, CONTENT_SCHEMA_FILE)
    return conn


@asynccontextmanager
async def open_campaigns_db(path: str | Path | None = None) -> AsyncIterator[aiosqlite.Connection]:
    """``async with open_campaigns_db() as conn: ...`` (schema-initialized)."""
    conn = await init_campaigns_db(path)
    try:
        yield conn
    finally:
        await conn.close()


@asynccontextmanager
async def open_content_db(path: str | Path | None = None) -> AsyncIterator[aiosqlite.Connection]:
    """``async with open_content_db() as conn: ...`` (schema-initialized)."""
    conn = await init_content_db(path)
    try:
        yield conn
    finally:
        await conn.close()


class DatabasePool:
    """Minimal bounded idle-connection pool over one SQLite file.

    Acquire/release via ``async with pool.connection()``. Connections are
    schema-initialized on creation and reused FIFO; ``max_connections`` bounds
    simultaneously *open* connections (extra acquires wait on a semaphore, R6).
    Not for cross-process use — SQLite file locking (WAL + busy_timeout) covers
    that; this only bounds in-process handles.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
        cache_kib: int = DEFAULT_CACHE_KIB,
        schema_path: Path | None = None,
    ) -> None:
        self._path = resolve_db_path(path)
        self._schema_path = schema_path
        self._max = max(1, max_connections)
        self._busy_timeout_ms = busy_timeout_ms
        self._cache_kib = cache_kib
        self._idle: list[aiosqlite.Connection] = []
        self._live = 0
        self._sem = asyncio.Semaphore(self._max)
        self._closed = False

    async def _create(self) -> aiosqlite.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = await connect(self._path, busy_timeout_ms=self._busy_timeout_ms, cache_kib=self._cache_kib)
        if self._schema_path is not None:
            await apply_schema(conn, self._schema_path)
        self._live += 1
        return conn

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[aiosqlite.Connection]:
        if self._closed:
            raise RuntimeError("DatabasePool is closed")
        await self._sem.acquire()
        conn: aiosqlite.Connection | None = None
        try:
            if self._idle:
                conn = self._idle.pop()
            else:
                conn = await self._create()
            yield conn
        finally:
            if conn is not None and not self._closed:
                self._idle.append(conn)
            self._sem.release()

    async def close(self) -> None:
        """Close every connection (idle now; in-use ones on their release)."""
        self._closed = True
        idle, self._idle = self._idle, []
        for conn in idle:
            await conn.close()