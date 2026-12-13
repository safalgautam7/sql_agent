"""Private, persistent session index with per-chat cross-process serialization."""

import asyncio
import fcntl
import hashlib
import json
import os
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

DEFAULT_STATE = Path(__file__).resolve().parent.parent / ".home" / "agent-state"


class NotOwner(Exception):
    pass


class Busy(Exception):
    pass


def state_dir():
    path = Path(os.environ.get("AGENT_STATE_DIR", DEFAULT_STATE))
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


@contextmanager
def store():
    conn = sqlite3.connect(state_dir() / "sessions.sqlite3", timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS sessions (
                chat_id TEXT PRIMARY KEY, owner TEXT NOT NULL,
                revision TEXT NOT NULL, sdk_id TEXT,
                cost_usd REAL NOT NULL DEFAULT 0
            )""")
            yield conn
    finally:
        conn.close()


@asynccontextmanager
async def chat_lock(chat_id, timeout=30):
    """Nonblocking OS lock: no unbounded in-memory lock registry or blocked event loop."""
    key = hashlib.sha256(chat_id.encode()).hexdigest()
    fd = os.open(state_dir() / f"chat-{key}.lock", os.O_CREAT | os.O_RDWR, 0o600)
    start = time.monotonic()
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() - start >= timeout:
                    raise Busy("This chat is already answering another question.")
                await asyncio.sleep(0.05)
        yield
    finally:
        os.close(fd)  # releases flock even on error/cancellation


def load(chat_id, owner):
    with store() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE chat_id = ?", (chat_id,)).fetchone()
    if row and row["owner"] != owner:
        raise NotOwner()
    return dict(row) if row else None


def save(chat_id, owner, revision, sdk_id, cost_usd):
    with store() as conn:
        conn.execute("INSERT OR IGNORE INTO sessions (chat_id,owner,revision,sdk_id) VALUES (?,?,?,?)",
                     (chat_id, owner, revision, sdk_id))
        if conn.execute("SELECT owner FROM sessions WHERE chat_id=?", (chat_id,)).fetchone()[0] != owner:
            raise NotOwner()
        conn.execute("UPDATE sessions SET revision=?, sdk_id=?, cost_usd=cost_usd+? WHERE chat_id=?",
                     (revision, sdk_id, max(0, cost_usd), chat_id))


def invalidate(chat_id, owner):
    with store() as conn:
        conn.execute("UPDATE sessions SET sdk_id=NULL WHERE chat_id=? AND owner=?", (chat_id, owner))


def revision(data_version, prompt):
    configuration = {key: os.environ.get(key, "") for key in (
        "WAREHOUSE_BACKEND", "SNOWFLAKE_ACCOUNT", "SNOWFLAKE_DATABASE", "SNOWFLAKE_SCHEMA",
        "SNOWFLAKE_ROLE", "CLAUDE_MODEL", "WAREHOUSE_DATA_VERSION",
    )}
    configuration.update(data=data_version, prompt=prompt)
    return hashlib.sha256(json.dumps(configuration, sort_keys=True).encode()).hexdigest()
