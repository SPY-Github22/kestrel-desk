"""Thread-Safe Persistent SQLite Memory & User Routines for Mini Alexa.

Stores user-taught voice macros/routines (e.g. "work mode" -> "open kitty and
snap firefox right") and persistent key-value notes/aliases across restarts
using stdlib `sqlite3` with zero LLM or GPU footprint.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_RESERVED_TRIGGERS = frozenset({
    "yes",
    "yeah",
    "no",
    "nope",
    "cancel",
    "confirm",
    "stop",
    "pause",
    "play",
    "resume",
    "next",
    "previous",
    "mute",
    "unmute",
    "help",
    "alexa",
})


@dataclass
class RoutineEntry:
    """Persisted user-defined trigger -> command chain mapping."""

    trigger: str
    command_chain: str
    updated_at: float


def normalize_trigger(text: str) -> str:
    """Normalize routine trigger or fact key cleanly."""
    cleaned = re.sub(r"[?!.,'\"]+", " ", (text or "").strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


class MemoryStore:
    """Persistent SQLite storage for custom user routines and key-value facts."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        if db_path is None:
            data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
            base_dir = Path(data_home) / "mini-alexa"
            base_dir.mkdir(parents=True, exist_ok=True)
            self.db_path = str(base_dir / "memory.db")
        else:
            self.db_path = db_path
            if db_path != ":memory:":
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS routines (
                    trigger TEXT PRIMARY KEY,
                    command_chain TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS facts (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.commit()

    def save_routine(self, trigger: str, command_chain: str) -> Tuple[bool, str]:
        """Store or update a named routine trigger -> command chain."""
        norm_trig = normalize_trigger(trigger)
        clean_chain = " ".join((command_chain or "").split()).strip()

        if len(norm_trig) < 3:
            return False, "Routine name must be at least 3 characters."
        if norm_trig in _RESERVED_TRIGGERS:
            return False, f"Cannot overwrite reserved command '{norm_trig}'."
        if not clean_chain:
            return False, "Please specify what commands this routine should run."
        if normalize_trigger(clean_chain) == norm_trig:
            return False, "A routine cannot call itself."

        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO routines (trigger, command_chain, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(trigger) DO UPDATE SET
                    command_chain = excluded.command_chain,
                    updated_at = excluded.updated_at
                """,
                (norm_trig, clean_chain, now),
            )
            self._conn.commit()
        return True, f"Saved routine '{norm_trig}'."

    def get_routine(self, trigger: str) -> Optional[RoutineEntry]:
        """Look up a routine by trigger phrase (also strips optional 'run '/'start ' prefix)."""
        norm_trig = normalize_trigger(trigger)
        if not norm_trig:
            return None

        candidates = [norm_trig]
        stripped = re.sub(r"^(?:run|start|activate|trigger)\s+(?:my\s+|the\s+)?", "", norm_trig).strip()
        if stripped and stripped != norm_trig:
            candidates.append(stripped)

        with self._lock:
            for cand in candidates:
                row = self._conn.execute(
                    "SELECT trigger, command_chain, updated_at FROM routines WHERE trigger = ?",
                    (cand,),
                ).fetchone()
                if row is not None:
                    return RoutineEntry(
                        trigger=row["trigger"],
                        command_chain=row["command_chain"],
                        updated_at=float(row["updated_at"]),
                    )
        return None

    def delete_routine(self, trigger: str) -> Tuple[bool, str]:
        """Delete a stored routine by trigger name."""
        norm_trig = normalize_trigger(trigger)
        if not norm_trig:
            return False, "Please specify which routine to forget."
        with self._lock:
            cur = self._conn.execute("DELETE FROM routines WHERE trigger = ?", (norm_trig,))
            self._conn.commit()
            if cur.rowcount > 0:
                return True, f"Forgot routine '{norm_trig}'."
        return False, f"I don't have a saved routine called '{norm_trig}'."

    def list_routines(self) -> List[RoutineEntry]:
        """Return all saved routines sorted alphabetically."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT trigger, command_chain, updated_at FROM routines ORDER BY trigger ASC"
            ).fetchall()
        return [
            RoutineEntry(
                trigger=row["trigger"],
                command_chain=row["command_chain"],
                updated_at=float(row["updated_at"]),
            )
            for row in rows
        ]

    def set_fact(self, key: str, value: str) -> Tuple[bool, str]:
        """Persist a short user preference or fact."""
        norm_key = normalize_trigger(key)
        clean_val = " ".join((value or "").split()).strip()
        if not norm_key or not clean_val:
            return False, "Please provide both a key and value to remember."
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO facts (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (norm_key, clean_val, now),
            )
            self._conn.commit()
        return True, f"Remembered {norm_key}."

    def get_fact(self, key: str) -> Optional[str]:
        """Fetch a persisted user fact by normalized key."""
        norm_key = normalize_trigger(key)
        if not norm_key:
            return None
        with self._lock:
            row = self._conn.execute("SELECT value FROM facts WHERE key = ?", (norm_key,)).fetchone()
        return str(row["value"]) if row is not None else None

    def close(self) -> None:
        """Close the SQLite connection cleanly."""
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass
