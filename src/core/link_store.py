"""Private desktop storage for paired identities, tasks, and operation receipts."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet

from src.core.link_protocol import LinkAction, MAX_TASK_AGE, canonical_json, decode_json, new_id, parse_actions


@dataclass(frozen=True)
class Peer:
    device_id: str
    name: str
    kind: str
    fingerprint: str
    certificate: str


def private_write(path: Path, content: bytes) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class LinkStore:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        key_path = directory / "queue.key"
        if not key_path.exists():
            private_write(key_path, Fernet.generate_key())
        self._cipher = Fernet(key_path.read_bytes())
        database = directory / "link.db"
        descriptor = os.open(database, os.O_CREAT | os.O_RDONLY, 0o600)
        os.close(descriptor)
        self._db = sqlite3.connect(database, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS peers (
                device_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
                fingerprint TEXT UNIQUE NOT NULL, certificate TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tasks (
                number INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT UNIQUE NOT NULL,
                target_device_id TEXT NOT NULL, trigger TEXT NOT NULL, deadline REAL NOT NULL,
                action BLOB NOT NULL, status TEXT NOT NULL, outcome BLOB
            );
            CREATE INDEX IF NOT EXISTS tasks_target ON tasks(target_device_id, status, number);
            CREATE TABLE IF NOT EXISTS applied_ops (
                sender_id TEXT NOT NULL, op_id TEXT NOT NULL, action_hash TEXT NOT NULL,
                response_json BLOB NOT NULL, expires_at REAL NOT NULL,
                PRIMARY KEY(sender_id, op_id)
            );
            CREATE TABLE IF NOT EXISTS audit (
                ts REAL NOT NULL, peer TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL
            );
        """)
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO settings VALUES ('device_id', ?)", (new_id(),))
        self.device_id = self._db.execute("SELECT value FROM settings WHERE name = 'device_id'").fetchone()[0]

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @property
    def paused(self) -> bool:
        with self._lock:
            row = self._db.execute("SELECT value FROM settings WHERE name = 'paused'").fetchone()
            return row is not None and row[0] == "1"

    def set_paused(self, paused: bool) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO settings VALUES ('paused', ?)", (str(int(paused)),))

    def peers(self) -> list[Peer]:
        with self._lock:
            return [Peer(**dict(row)) for row in self._db.execute("SELECT * FROM peers ORDER BY name")]

    def add_peer(self, peer: Peer) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO peers VALUES (?, ?, ?, ?, ?)",
                (peer.device_id, peer.name, peer.kind, peer.fingerprint, peer.certificate),
            )

    def remove_peer(self, device_id: str) -> bool:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE tasks SET status = 'cancelled' WHERE target_device_id = ? AND status IN ('queued', 'sending', 'awaiting_confirmation')",
                (device_id,),
            )
            cursor = self._db.execute("DELETE FROM peers WHERE device_id = ?", (device_id,))
            return cursor.rowcount == 1

    def rename_peer(self, device_id: str, name: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE peers SET name = ? WHERE device_id = ?", (name, device_id))

    def _encrypt(self, payload: dict) -> bytes:
        return self._cipher.encrypt(canonical_json(payload).encode())

    def _decrypt(self, data: bytes) -> dict:
        return decode_json(self._cipher.decrypt(data))

    def queue(
        self, peer_id: str, actions: tuple[LinkAction, ...], deadline: float,
        *, op_id: str | None = None, now: float | None = None,
    ) -> dict:
        now = time.time() if now is None else now
        if not now < deadline <= now + MAX_TASK_AGE:
            raise ValueError("Choose a future task deadline within seven days.")
        with self._lock, self._db:
            self._expire_tasks(now)
            count = self._db.execute(
                "SELECT count(*) FROM tasks WHERE status IN ('queued', 'sending', 'awaiting_confirmation')"
            ).fetchone()[0]
            if count >= 200:
                raise ValueError("The link task queue is full.")
            op_id = op_id or new_id()
            cursor = self._db.execute(
                "INSERT INTO tasks (op_id, target_device_id, trigger, deadline, action, status) VALUES (?, ?, ?, ?, ?, ?)",
                (op_id, peer_id, "online", deadline, self._encrypt({"actions": [action.to_dict() for action in actions]}), "queued"),
            )
            return {"number": cursor.lastrowid, "op_id": op_id, "deadline": deadline}

    def _expire_tasks(self, now: float) -> None:
        self._db.execute(
            "UPDATE tasks SET status = 'expired' WHERE deadline <= ? AND status IN ('queued', 'sending', 'awaiting_confirmation')",
            (now,),
        )

    def tasks(self, peer_id: str | None = None, *, now: float | None = None) -> list[dict]:
        with self._lock, self._db:
            self._expire_tasks(time.time() if now is None else now)
            rows = self._db.execute(
                "SELECT * FROM tasks WHERE (? IS NULL OR target_device_id = ?) ORDER BY number DESC LIMIT 200",
                (peer_id, peer_id),
            ).fetchall()
            return [dict(
                number=row["number"], op_id=row["op_id"], target_device_id=row["target_device_id"],
                trigger=row["trigger"], deadline=row["deadline"], status=row["status"],
                actions=[action["name"] for action in self._decrypt(row["action"])["actions"]],
                outcome=self._decrypt(row["outcome"]) if row["outcome"] else None,
            ) for row in rows]

    def pending(self, peer_id: str) -> list[tuple[str, float, tuple[LinkAction, ...]]]:
        with self._lock, self._db:
            self._expire_tasks(time.time())
            return [
                (row["op_id"], row["deadline"], parse_actions(self._decrypt(row["action"])["actions"]))
                for row in self._db.execute(
                    "SELECT op_id, deadline, action FROM tasks WHERE target_device_id = ? AND status IN ('queued', 'sending') ORDER BY number",
                    (peer_id,),
                )
            ]

    def approval_task(self, number: int) -> tuple[str, str, float, tuple[LinkAction, ...]] | None:
        with self._lock, self._db:
            self._expire_tasks(time.time())
            row = self._db.execute(
                "SELECT * FROM tasks WHERE number = ? AND status = 'awaiting_confirmation'", (number,),
            ).fetchone()
            if row is None:
                return None
            actions = parse_actions(self._decrypt(row["action"])["actions"])
            return row["op_id"], row["target_device_id"], row["deadline"], actions

    def mark_sent(self, op_id: str, *, approved: bool = False) -> bool:
        with self._lock, self._db:
            cursor = self._db.execute(
                """UPDATE tasks SET status = 'sending' WHERE op_id = ? AND deadline > ?
                AND (status IN ('queued', 'sending') OR (? AND status = 'awaiting_confirmation'))""",
                (op_id, time.time(), approved),
            )
            return cursor.rowcount == 1

    def finish_task(self, op_id: str, result: dict) -> bool:
        if "confirm_id" in result:
            status = "awaiting_confirmation"
            result = {"ok": False, "message": "Waiting for fresh approval."}
        else:
            status = "done" if result.get("ok") else "failed"
        with self._lock, self._db:
            cursor = self._db.execute(
                "UPDATE tasks SET status = ?, outcome = ? WHERE op_id = ? AND status = 'sending'",
                (status, self._encrypt(result), op_id),
            )
            return cursor.rowcount == 1

    def cancel_task(self, number: int) -> bool:
        with self._lock, self._db:
            cursor = self._db.execute(
                "UPDATE tasks SET status = 'cancelled' WHERE number = ? AND status IN ('queued', 'awaiting_confirmation')", (number,),
            )
            return cursor.rowcount == 1

    def receipt(self, peer_id: str, op_id: str, digest: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT action_hash, response_json FROM applied_ops WHERE sender_id = ? AND op_id = ?", (peer_id, op_id),
            ).fetchone()
            if row is None:
                return None
            if row["action_hash"] != digest:
                raise ValueError("This operation ID already belongs to a different action.")
            return self._decrypt(row["response_json"])

    def save_receipt(self, peer_id: str, op_id: str, digest: str, result: dict) -> None:
        now = time.time()
        with self._lock, self._db:
            self._db.execute("DELETE FROM applied_ops WHERE expires_at <= ?", (now,))
            self._db.execute("""
                INSERT INTO applied_ops VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(sender_id, op_id) DO UPDATE SET response_json=excluded.response_json
                WHERE action_hash=excluded.action_hash
            """, (peer_id, op_id, digest, self._encrypt(result), now + MAX_TASK_AGE + 3600))

    def audit(self, peer_id: str, action: str, outcome: str) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO audit VALUES (?, ?, ?, ?)", (time.time(), peer_id, action, outcome))

    def recent_audit(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._db.execute(
                "SELECT ts, peer, action, outcome FROM audit ORDER BY rowid DESC LIMIT ?", (limit,),
            )]
