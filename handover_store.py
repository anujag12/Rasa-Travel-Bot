"""Storage for human-handover requests, shared by the action server (writes) and the admin portal (reads).

Plain SQLite, no extra service. WAL mode lets the portal read while the action server writes.
The file holds REAL emails (the log masks them, but an advisor needs them to reply), so it is
git-ignored and listed in the README's "delete before submitting" note.
"""

import datetime
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

DB_PATH = Path(os.environ.get("HANDOVER_DB", Path(__file__).resolve().parent / "handovers.db"))

STATUSES = ("new", "in_progress", "resolved")

_COLUMNS = (
    "id, created_at, updated_at, session_id, origin, destination, extra_stops, "
    "travel_dates, budget, sustainability_level, transport_mode, user_email, "
    "last_user_message, transcript, status, notes, flags"
)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS handovers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            session_id TEXT,
            origin TEXT,
            destination TEXT,
            extra_stops TEXT,
            travel_dates TEXT,
            budget TEXT,
            sustainability_level TEXT,
            transport_mode TEXT,
            user_email TEXT,
            last_user_message TEXT,
            transcript TEXT,
            status TEXT NOT NULL DEFAULT 'new',
            notes TEXT NOT NULL DEFAULT '',
            flags TEXT
        )
        """
    )
    # Anonymous counters for the "Impact" tab. No session id, email or text: nothing here can be tied to a person.
    conn.execute("CREATE TABLE IF NOT EXISTS impact_counts (event TEXT PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0, kg REAL NOT NULL DEFAULT 0)")
    # Databases made before "flags" existed get the column added.
    if "flags" not in {row["name"] for row in conn.execute("PRAGMA table_info(handovers)")}:
        conn.execute("ALTER TABLE handovers ADD COLUMN flags TEXT")
    return conn


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    try:
        data["transcript"] = json.loads(data["transcript"] or "[]")
    except ValueError:
        data["transcript"] = []
    return data


def add_handover(record: Dict[str, Any]) -> int:
    """Inserts one handover request and returns its id."""
    now = _now()
    extra = record.get("extra_stops") or []
    if isinstance(extra, (list, tuple)):
        extra = ", ".join(str(s) for s in extra)
    flags = record.get("flags") or []
    if isinstance(flags, (list, tuple)):
        flags = ", ".join(str(f) for f in flags)
    conn = _connect()
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO handovers (created_at, updated_at, session_id, origin, destination,
                    extra_stops, travel_dates, budget, sustainability_level, transport_mode,
                    user_email, last_user_message, transcript, flags)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now, now,
                    record.get("session_id"),
                    record.get("origin"),
                    record.get("destination"),
                    extra or None,
                    record.get("travel_dates"),
                    None if record.get("budget") is None else str(record["budget"]),
                    record.get("sustainability_level"),
                    record.get("transport_mode"),
                    record.get("user_email"),
                    record.get("last_user_message"),
                    json.dumps(record.get("transcript") or []),
                    flags or None,
                ),
            )
        return cur.lastrowid
    finally:
        conn.close()


def list_handovers(status: Optional[str] = None, query: Optional[str] = None) -> List[Dict[str, Any]]:
    """Newest first. `query` matches email, destination, origin, notes or last message."""
    sql = f"SELECT {_COLUMNS} FROM handovers"
    clauses, params = [], []
    if status in STATUSES:
        clauses.append("status = ?")
        params.append(status)
    if query:
        like = f"%{query.lower()}%"
        clauses.append(
            "(lower(coalesce(user_email,'')) LIKE ? OR lower(coalesce(destination,'')) LIKE ? "
            "OR lower(coalesce(origin,'')) LIKE ? OR lower(coalesce(notes,'')) LIKE ? "
            "OR lower(coalesce(last_user_message,'')) LIKE ?)"
        )
        params.extend([like] * 5)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC"
    conn = _connect()
    try:
        return [_row_to_dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def get_handover(handover_id: int) -> Optional[Dict[str, Any]]:
    conn = _connect()
    try:
        row = conn.execute(f"SELECT {_COLUMNS} FROM handovers WHERE id = ?", (handover_id,)).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        conn.close()


def update_handover(handover_id: int, status: Optional[str] = None, notes: Optional[str] = None) -> bool:
    """Updates status and/or notes. Returns False if the id doesn't exist or status is invalid."""
    if status is not None and status not in STATUSES:
        return False
    sets, params = ["updated_at = ?"], [_now()]
    if status is not None:
        sets.append("status = ?")
        params.append(status)
    if notes is not None:
        sets.append("notes = ?")
        params.append(notes[:5000])
    params.append(handover_id)
    conn = _connect()
    try:
        with conn:
            cur = conn.execute(f"UPDATE handovers SET {', '.join(sets)} WHERE id = ?", params)
        return cur.rowcount > 0
    finally:
        conn.close()


def delete_handover(handover_id: int) -> bool:
    """Permanently erases one request (the GDPR 'erase' path)."""
    conn = _connect()
    try:
        with conn:
            cur = conn.execute("DELETE FROM handovers WHERE id = ?", (handover_id,))
        return cur.rowcount > 0
    finally:
        conn.close()


def delete_by_session(session_id: str) -> int:
    """Erase every request made from one chat session (the user's own erase request)."""
    conn = _connect()
    try:
        with conn:
            return conn.execute("DELETE FROM handovers WHERE session_id = ?", (session_id,)).rowcount
    finally:
        conn.close()


def purge_older_than(days: int) -> int:
    """Erase requests older than `days` (the retention limit)."""
    cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).isoformat(timespec="seconds")
    conn = _connect()
    try:
        with conn:
            return conn.execute("DELETE FROM handovers WHERE created_at < ?", (cutoff,)).rowcount
    finally:
        conn.close()


def status_counts() -> Dict[str, int]:
    conn = _connect()
    try:
        counts = {s: 0 for s in STATUSES}
        for row in conn.execute("SELECT status, COUNT(*) AS n FROM handovers GROUP BY status"):
            counts[row["status"]] = row["n"]
        counts["all"] = sum(counts.values())
        return counts
    finally:
        conn.close()


IMPACT_EVENTS = (
    "chose_greener", "nudge_shown", "nudge_accepted", "nudge_declined",
    "feedback_yes", "feedback_somewhat", "feedback_no",
)


def bump_impact(event: str, kg: float = 0.0) -> None:
    """Add one to an anonymous counter (and any kg CO2e saved). Unknown events are ignored."""
    if event not in IMPACT_EVENTS:
        return
    conn = _connect()
    try:
        with conn:
            conn.execute("INSERT OR IGNORE INTO impact_counts (event) VALUES (?)", (event,))
            conn.execute("UPDATE impact_counts SET n = n + 1, kg = kg + ? WHERE event = ?", (max(kg, 0.0), event))
    finally:
        conn.close()


def impact_summary() -> Dict[str, Any]:
    """Counters plus the two headline numbers: greener-choice rate and kg saved by accepted nudges."""
    conn = _connect()
    try:
        rows = {r["event"]: (r["n"], r["kg"]) for r in conn.execute("SELECT event, n, kg FROM impact_counts")}
    finally:
        conn.close()
    n = {e: rows.get(e, (0, 0.0))[0] for e in IMPACT_EVENTS}
    picks = n["chose_greener"] + n["nudge_accepted"] + n["nudge_declined"]
    answers = n["feedback_yes"] + n["feedback_somewhat"] + n["feedback_no"]
    return {
        "counts": n,
        "choices": picks,
        "greener_choices": n["chose_greener"] + n["nudge_accepted"],
        "greener_rate": round(100 * (n["chose_greener"] + n["nudge_accepted"]) / picks) if picks else None,
        "kg_saved": round(rows.get("nudge_accepted", (0, 0.0))[1], 1),
        "feedback_total": answers,
        "changed_plan_rate": round(100 * (n["feedback_yes"] + n["feedback_somewhat"]) / answers) if answers else None,
    }
