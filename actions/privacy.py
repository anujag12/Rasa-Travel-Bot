"""Deleting chat data: on request (one conversation) and automatically (retention limit).

The conversations live in Rasa's SQLite tracker store (conversation.db, see endpoints.yml). This
works on that file directly, so it does not apply if you switch to another tracker store.
"""

import os
import sqlite3
import threading
import time
from pathlib import Path

import handover_store

ROOT = Path(__file__).resolve().parent.parent
TRACKER_DB = Path(os.environ.get("TRACKER_DB", ROOT / "conversation.db"))
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "30"))
PURGE_EVERY_HOURS = 6


def _run(sql: str, params=()) -> int:
    """Run one DELETE on the tracker store; 0 if the file or table does not exist yet."""
    try:
        conn = sqlite3.connect(TRACKER_DB, timeout=10)
        try:
            with conn:
                return conn.execute(sql, params).rowcount
        finally:
            conn.close()
    except sqlite3.OperationalError:
        return 0


def erase_conversation(sender_id: str) -> int:
    """Delete one conversation and any advisor request from that session. Returns rows removed."""
    return _run("DELETE FROM events WHERE sender_id = ?", (sender_id,)) + handover_store.delete_by_session(sender_id)


def erase_conversation_later(sender_id: str, delays=(3, 10, 30)) -> None:
    """Erase after the current turn. Rasa saves the tracker again when the turn ends, which would
    bring the events back, so delete a few times in the following seconds."""

    def work():
        for delay in delays:
            time.sleep(delay)
            erase_conversation(sender_id)

    threading.Thread(target=work, daemon=True).start()


def purge_old(days: int = RETENTION_DAYS) -> int:
    """Delete conversations with no activity for `days` days, and advisor requests older than that."""
    cutoff = time.time() - days * 86400
    old_chats = _run(
        "DELETE FROM events WHERE sender_id IN "
        "(SELECT sender_id FROM events GROUP BY sender_id HAVING MAX(timestamp) < ?)",
        (cutoff,),
    )
    return old_chats + handover_store.purge_older_than(days)


_retention_started = False


def start_retention_thread() -> None:
    """Purge old data now and every few hours. Turned off with RETENTION_DAYS=0."""
    global _retention_started
    if _retention_started or RETENTION_DAYS <= 0:
        return
    _retention_started = True

    def loop():
        while True:
            try:
                removed = purge_old()
                if removed:
                    print(f"[PRIVACY] Retention purge removed {removed} rows older than {RETENTION_DAYS} days")
            except Exception as exc:
                print(f"[PRIVACY] WARNING: retention purge failed: {exc}")
            time.sleep(PURGE_EVERY_HOURS * 3600)

    threading.Thread(target=loop, daemon=True).start()


start_retention_thread()
