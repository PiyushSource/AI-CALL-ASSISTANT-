"""SQLite storage layer for call logs, transcripts, and assistant settings."""

from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
from typing import Any, Iterator

from app.config import get_settings


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Lightweight thread-safe SQLite repository using WAL mode."""

    def __init__(self, db_path: str | None = None) -> None:
        settings = get_settings()
        self.db_path = str(db_path or settings.resolved_db_path)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        settings = get_settings()
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS profile_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    owner_name TEXT NOT NULL,
                    assistant_name TEXT NOT NULL,
                    availability_mode TEXT NOT NULL DEFAULT 'unavailable',
                    away_reason TEXT NOT NULL,
                    return_time TEXT NOT NULL DEFAULT 'later today',
                    voice_name TEXT NOT NULL DEFAULT 'Aoede',
                    greeting_hint TEXT NOT NULL DEFAULT '',
                    max_call_seconds INTEGER NOT NULL DEFAULT 180,
                    forward_when_available INTEGER NOT NULL DEFAULT 0,
                    owner_phone_number TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider TEXT NOT NULL DEFAULT 'twilio',
                    external_call_sid TEXT DEFAULT '',
                    caller_number TEXT NOT NULL DEFAULT 'Unknown',
                    called_number TEXT DEFAULT '',
                    caller_name TEXT DEFAULT '',
                    detected_language TEXT DEFAULT 'Auto-detect',
                    reason TEXT DEFAULT '',
                    message_summary TEXT DEFAULT '',
                    urgency TEXT NOT NULL DEFAULT 'normal',
                    callback_time TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'in_progress',
                    duration_seconds INTEGER DEFAULT 0,
                    is_read INTEGER NOT NULL DEFAULT 0,
                    notes TEXT DEFAULT '',
                    started_at TEXT NOT NULL,
                    ended_at TEXT DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_calls_started_at ON calls(started_at DESC);
                CREATE INDEX IF NOT EXISTS idx_calls_sid ON calls(external_call_sid);
                CREATE INDEX IF NOT EXISTS idx_calls_urgency ON calls(urgency);

                CREATE TABLE IF NOT EXISTS transcript_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (call_id) REFERENCES calls(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_turns_call_id ON transcript_turns(call_id, id);
                """
            )

            existing = conn.execute(
                "SELECT id FROM profile_settings WHERE id = 1"
            ).fetchone()
            if not existing:
                conn.execute(
                    """
                    INSERT INTO profile_settings (
                        id, owner_name, assistant_name, availability_mode,
                        away_reason, return_time, voice_name, greeting_hint,
                        max_call_seconds, forward_when_available, owner_phone_number,
                        updated_at
                    ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        settings.owner_name,
                        settings.assistant_name,
                        settings.default_availability_mode,
                        settings.default_away_reason,
                        settings.default_return_time,
                        settings.gemini_voice_name,
                        "Warm, concise, polite, and natural on the phone.",
                        180,
                        0,
                        settings.owner_phone_number,
                        utc_now_iso(),
                    ),
                )

    # --- Settings ---

    def get_settings(self) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM profile_settings WHERE id = 1"
            ).fetchone()
            if not row:
                raise RuntimeError("Profile settings row missing.")
            data = dict(row)
            data["forward_when_available"] = bool(data["forward_when_available"])
            return data

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "owner_name",
            "assistant_name",
            "availability_mode",
            "away_reason",
            "return_time",
            "voice_name",
            "greeting_hint",
            "max_call_seconds",
            "forward_when_available",
            "owner_phone_number",
        }
        filtered: dict[str, Any] = {}
        for k, v in updates.items():
            if k in allowed and v is not None:
                if k == "forward_when_available":
                    filtered[k] = 1 if v else 0
                elif k == "max_call_seconds":
                    filtered[k] = max(30, min(600, int(v)))
                else:
                    filtered[k] = str(v).strip() if isinstance(v, str) else v

        if not filtered:
            return self.get_settings()

        filtered["updated_at"] = utc_now_iso()
        set_clause = ", ".join(f"{col} = ?" for col in filtered.keys())
        values = list(filtered.values())

        with self.connect() as conn:
            conn.execute(
                f"UPDATE profile_settings SET {set_clause} WHERE id = 1",
                values,
            )
        return self.get_settings()

    # --- Calls ---

    def create_call(
        self,
        *,
        provider: str,
        caller_number: str = "Unknown",
        called_number: str = "",
        external_call_sid: str = "",
        status: str = "in_progress",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO calls (
                    provider, external_call_sid, caller_number, called_number,
                    status, started_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (provider, external_call_sid, caller_number or "Unknown", called_number, status, now),
            )
            call_id = cursor.lastrowid
            row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
            return self._row_to_call(row)

    def get_call(self, call_id: int, include_transcript: bool = True) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
            if not row:
                return None
            call = self._row_to_call(row)
            if include_transcript:
                turns = conn.execute(
                    "SELECT id, role, text, created_at FROM transcript_turns WHERE call_id = ? ORDER BY id ASC",
                    (call_id,),
                ).fetchall()
                call["transcript"] = [dict(t) for t in turns]
            return call

    def find_call_by_sid(self, external_call_sid: str) -> dict[str, Any] | None:
        if not external_call_sid:
            return None
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM calls WHERE external_call_sid = ? ORDER BY id DESC LIMIT 1",
                (external_call_sid,),
            ).fetchone()
            return self._row_to_call(row) if row else None

    def list_calls(
        self,
        *,
        search: str = "",
        urgency: str = "",
        unread_only: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if unread_only:
            clauses.append("is_read = 0")
        if urgency.strip():
            vals = [v.strip().lower() for v in urgency.split(",") if v.strip().lower() in {"low", "normal", "high", "urgent"}]
            if vals:
                placeholders = ", ".join("?" for _ in vals)
                clauses.append(f"urgency IN ({placeholders})")
                params.extend(vals)
        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(caller_name LIKE ? OR caller_number LIKE ? OR reason LIKE ? OR message_summary LIKE ? OR detected_language LIKE ?)"
            )
            params.extend([like, like, like, like, like])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, limit)))

        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT c.*,
                    (SELECT COUNT(*) FROM transcript_turns t WHERE t.call_id = c.id) AS turn_count
                FROM calls c
                {where}
                ORDER BY c.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [self._row_to_call(r) for r in rows]

    def update_call(self, call_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "external_call_sid",
            "caller_number",
            "called_number",
            "caller_name",
            "detected_language",
            "reason",
            "message_summary",
            "urgency",
            "callback_time",
            "status",
            "duration_seconds",
            "is_read",
            "notes",
            "ended_at",
        }
        filtered: dict[str, Any] = {}
        for k, v in updates.items():
            if k in allowed and v is not None:
                if k == "is_read":
                    filtered[k] = 1 if v else 0
                elif k == "urgency":
                    val = str(v).lower().strip()
                    filtered[k] = val if val in {"low", "normal", "high", "urgent"} else "normal"
                elif k == "duration_seconds":
                    filtered[k] = max(0, int(v))
                else:
                    filtered[k] = str(v).strip() if isinstance(v, str) else v

        if not filtered:
            return self.get_call(call_id)

        set_clause = ", ".join(f"{col} = ?" for col in filtered.keys())
        values = list(filtered.values()) + [call_id]

        with self.connect() as conn:
            cur = conn.execute(f"UPDATE calls SET {set_clause} WHERE id = ?", values)
            if cur.rowcount == 0:
                return None
        return self.get_call(call_id)

    def delete_call(self, call_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM calls WHERE id = ?", (call_id,))
            return cur.rowcount > 0

    def add_transcript_turn(self, call_id: int, role: str, text: str) -> dict[str, Any] | None:
        clean = (text or "").strip()
        if not clean:
            return None
        role_norm = "caller" if role == "caller" else "assistant"
        now = utc_now_iso()
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO transcript_turns (call_id, role, text, created_at) VALUES (?, ?, ?, ?)",
                (call_id, role_norm, clean, now),
            )
            return {
                "id": cursor.lastrowid,
                "call_id": call_id,
                "role": role_norm,
                "text": clean,
                "created_at": now,
            }

    def finalize_call(self, call_id: int, status: str = "completed") -> dict[str, Any] | None:
        existing = self.get_call(call_id, include_transcript=False)
        if not existing:
            return None
        now = utc_now_iso()
        duration = existing.get("duration_seconds") or 0
        if not duration and existing.get("started_at"):
            try:
                started = datetime.fromisoformat(existing["started_at"])
                ended = datetime.fromisoformat(now)
                duration = max(0, int((ended - started).total_seconds()))
            except ValueError:
                duration = 0
        return self.update_call(
            call_id,
            {
                "status": status,
                "ended_at": now,
                "duration_seconds": duration,
            },
        )

    def get_stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
            unread = conn.execute("SELECT COUNT(*) FROM calls WHERE is_read = 0").fetchone()[0]
            urgent = conn.execute(
                "SELECT COUNT(*) FROM calls WHERE urgency IN ('urgent', 'high')"
            ).fetchone()[0]
            today_prefix = utc_now_iso()[:10]
            today = conn.execute(
                "SELECT COUNT(*) FROM calls WHERE started_at LIKE ?", (f"{today_prefix}%",)
            ).fetchone()[0]
            lang_rows = conn.execute(
                """
                SELECT detected_language, COUNT(*) AS cnt
                FROM calls
                WHERE detected_language IS NOT NULL
                  AND detected_language != ''
                  AND detected_language != 'Auto-detect'
                GROUP BY detected_language
                ORDER BY cnt DESC
                LIMIT 6
                """
            ).fetchall()
            return {
                "total_calls": total,
                "unread_calls": unread,
                "urgent_calls": urgent,
                "today_calls": today,
                "languages": [
                    {"name": r["detected_language"], "count": r["cnt"]} for r in lang_rows
                ],
            }

    @staticmethod
    def _row_to_call(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["is_read"] = bool(data.get("is_read", 0))
        return data


_db_instance: Database | None = None


def get_db() -> Database:
    global _db_instance
    if _db_instance is None:
        _db_instance = Database()
    return _db_instance
