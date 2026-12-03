"""
tursodb.py - tiny drop-in for the slice of `aiosqlite` that brawl.py uses.

  * If TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are set, queries go to Turso over its
    HTTP API (POST /v2/pipeline). Nothing is stored on Render's disk.
  * If they are NOT set, it falls back to a normal local SQLite file (DB_PATH), so the
    bot still runs on your computer without any setup.

Usage in brawl.py - change ONE line:

    import aiosqlite            ->     import tursodb as aiosqlite

Everything else (aiosqlite.connect(DB_PATH), db.execute(...), cur.fetchone(), db.commit(),
except aiosqlite.IntegrityError) keeps working unchanged.

Notes
  * Each statement is its own request and auto-commits (commit() does nothing remotely).
  * Only ONE SQL statement per execute() call, same as how brawl.py already uses it.
"""
import asyncio
import base64
import logging
import os
from typing import Any, Optional

import aiohttp
import aiosqlite as _local

log = logging.getLogger("tursodb")

TURSO_URL = os.getenv("TURSO_DATABASE_URL", "").strip()
TURSO_TOKEN = os.getenv("TURSO_AUTH_TOKEN", "").strip()
USE_TURSO = bool(TURSO_URL and TURSO_TOKEN)


class TursoError(Exception):
    pass


class TursoIntegrityError(TursoError):
    pass


# `except aiosqlite.IntegrityError` works for both backends (a tuple is a valid except target)
IntegrityError = (_local.IntegrityError, TursoIntegrityError)


# ---------------------------------------------------------------------
# value encoding (Turso/Hrana typed values)
# ---------------------------------------------------------------------
def _enc(x: Any) -> dict:
    if x is None:
        return {"type": "null"}
    if isinstance(x, bool):
        return {"type": "integer", "value": str(int(x))}
    if isinstance(x, int):
        return {"type": "integer", "value": str(x)}
    if isinstance(x, float):
        return {"type": "float", "value": x}
    if isinstance(x, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(x)).decode("ascii")}
    return {"type": "text", "value": str(x)}


def _dec(v: dict) -> Any:
    t = v.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(v["value"])
    if t == "float":
        return float(v["value"])
    if t == "blob":
        b = v.get("base64", "")
        return base64.b64decode(b + "=" * (-len(b) % 4))
    return v.get("value")          # text


# ---------------------------------------------------------------------
# HTTP plumbing
# ---------------------------------------------------------------------
_session: Optional[aiohttp.ClientSession] = None


def _get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {TURSO_TOKEN}", "Content-Type": "application/json"},
            timeout=aiohttp.ClientTimeout(total=20),
        )
    return _session


async def close():
    """Optional: call on shutdown to close the HTTP session cleanly."""
    if _session and not _session.closed:
        await _session.close()


def _endpoint() -> str:
    base = TURSO_URL
    if base.startswith("libsql://"):
        base = "https://" + base[len("libsql://"):]
    elif "://" not in base:
        base = "https://" + base
    return base.rstrip("/") + "/v2/pipeline"


async def _run(sql: str, params=()) -> list:
    """Execute one statement on Turso; returns the rows as a list of tuples."""
    body = {"requests": [
        {"type": "execute", "stmt": {"sql": sql, "args": [_enc(p) for p in (params or ())]}},
        {"type": "close"},
    ]}
    last_exc: Optional[Exception] = None
    for attempt in range(3):
        try:
            async with _get_session().post(_endpoint(), json=body) as r:
                text = await r.text()
                if r.status != 200:
                    if "constraint failed" in text.lower():
                        raise TursoIntegrityError(text[:300])
                    raise TursoError(f"Turso HTTP {r.status}: {text[:300]}")
                data = await r.json(content_type=None)
            break
        except (aiohttp.ClientConnectionError, asyncio.TimeoutError) as e:
            last_exc = e
            log.warning("Turso connection problem (attempt %d/3): %s", attempt + 1, e)
            await asyncio.sleep(0.5 * (attempt + 1))
    else:
        raise TursoError(f"Couldn't reach Turso: {last_exc}")

    results = data.get("results") or []
    if not results:
        raise TursoError("Turso returned no results")
    first = results[0]
    if first.get("type") == "error":
        err = first.get("error") or {}
        msg = str(err.get("message", "unknown error"))
        code = str(err.get("code", ""))
        if "CONSTRAINT" in code.upper() or "constraint failed" in msg.lower():
            raise TursoIntegrityError(msg)
        raise TursoError(f"{code}: {msg}" if code else msg)
    result = ((first.get("response") or {}).get("result")) or {}
    return [tuple(_dec(v) for v in row) for row in result.get("rows", [])]


# ---------------------------------------------------------------------
# aiosqlite-like objects
# ---------------------------------------------------------------------
class _Cursor:
    def __init__(self, rows: list):
        self._rows = rows
        self._i = 0

    async def fetchone(self):
        if self._i < len(self._rows):
            row = self._rows[self._i]
            self._i += 1
            return row
        return None

    async def fetchall(self):
        rows = self._rows[self._i:]
        self._i = len(self._rows)
        return rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Execute:
    """Both `await db.execute(...)` and `async with db.execute(...) as cur:` work."""

    def __init__(self, sql: str, params):
        self._sql = sql
        self._params = params

    async def _go(self) -> _Cursor:
        return _Cursor(await _run(self._sql, self._params))

    def __await__(self):
        return self._go().__await__()

    async def __aenter__(self):
        return await self._go()

    async def __aexit__(self, *exc):
        return False


class _RemoteConnection:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def execute(self, sql: str, params=()):
        return _Execute(sql, params)

    async def commit(self):
        pass        # every statement already auto-commits on Turso


def connect(path: str):
    """Drop-in for aiosqlite.connect(path)."""
    if USE_TURSO:
        return _RemoteConnection()
    return _local.connect(path)