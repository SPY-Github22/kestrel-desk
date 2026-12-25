"""Receiver-side authorization and durable operation receipts."""

from __future__ import annotations

import math
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Callable

from src.core.link_protocol import LinkAction, MAX_TASK_AGE, action_signature, check_id, classify_remote_risk, parse_actions
from src.core.link_store import LinkStore

CONFIRM_SECONDS = 15


@dataclass(frozen=True)
class Confirmation:
    peer: str
    op_id: str
    digest: str
    expires_at: float


def result(ok: bool, message: str, **fields: object) -> dict:
    return {"ok": ok, "message": message, **fields}


def _describe(action: LinkAction) -> str:
    target = action.query or ""
    match action.name:
        case "LOCK_SCREEN":
            return "lock the screen"
        case "WINDOW_ACTION":
            verb, _, app = target.partition(":")
            return f"{verb} the {app} window"
        case "CLICK_ON_SCREEN":
            return f"click {target}"
        case "RADIO_CONTROL":
            return f"change radio settings ({target})"
        case "DIAL":
            return f"dial {target}"
        case _:
            return action.name.replace("_", " ").lower()


class LinkReceiver:
    def __init__(
        self, store: LinkStore, execute: Callable[[LinkAction, str, str], dict],
        *, allowed: Callable[[LinkAction], bool], clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self._execute = execute
        self._allowed = allowed
        self._clock = clock
        self._lock = threading.RLock()
        self._confirmations: dict[str, Confirmation] = {}

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self.store.set_paused(paused)
            self._confirmations.clear()
            self.store.audit(self.store.device_id, "LINK", "paused" if paused else "resumed")

    def revoke(self, peer: str) -> bool:
        with self._lock:
            self._confirmations.clear()
            removed = self.store.remove_peer(peer)
            if removed:
                self.store.audit(peer, "LINK", "unpaired")
            return removed

    def allowed(self, peer: str) -> bool:
        return not self.store.paused and any(device.device_id == peer for device in self.store.peers())

    def receive(self, peer: str, op_id: str, request: dict) -> dict:
        with self._lock:
            if not self.allowed(peer):
                return result(False, "Kestrel Link is paused or this device is no longer paired.")
            try:
                return self._receive(peer, check_id(op_id), request)
            except ValueError as exc:
                self.store.audit(peer, "REQUEST", "rejected")
                return result(False, str(exc))

    def _receive(self, peer: str, op_id: str, request: dict) -> dict:
        if request.keys() - {"actions", "confirm_id", "deadline"}:
            raise ValueError("Invalid link operation fields.")
        actions = parse_actions(request.get("actions"))
        names = ",".join(action.name for action in actions)
        if not all(self._allowed(action) for action in actions):
            self.store.audit(peer, names, "blocked")
            return result(False, "A step is unavailable on this device.")
        signature = action_signature(actions)
        if (receipt := self.store.receipt(peer, op_id, signature)) is not None:
            return receipt

        now = self._clock()
        deadline = request.get("deadline")
        if deadline is not None:
            if type(deadline) not in (float, int) or not math.isfinite(deadline) or not now < deadline <= now + MAX_TASK_AGE:
                return result(False, "The linked task has expired or has an invalid deadline.")
        consequential = [action for action in actions if classify_remote_risk(action.name) == "confirm"]
        if consequential:
            token = request.get("confirm_id")
            self._confirmations = {key: value for key, value in self._confirmations.items() if value.expires_at > now}
            if token is None:
                if len(self._confirmations) >= 64:
                    return result(False, "Too many pending linked confirmations. Try again shortly.")
                token = secrets.token_urlsafe(24)
                self._confirmations[token] = Confirmation(peer, op_id, signature, now + CONFIRM_SECONDS)
                self.store.audit(peer, names, "confirmation_required")
                description = ", then ".join(_describe(action) for action in actions)
                return result(False, f"So you want me to {description}?", confirm_id=token)
            pending = self._confirmations.get(token) if isinstance(token, str) else None
            if pending is None or (pending.peer, pending.op_id, pending.digest) != (peer, op_id, signature):
                return result(False, "That confirmation expired or belongs to a different action.")
            del self._confirmations[token]
        elif request.get("confirm_id") is not None:
            raise ValueError("There is no confirmation pending for this action.")

        reminder_only = len(actions) == 1 and actions[0].name == "REMINDER_SET"
        if not reminder_only:
            self.store.save_receipt(peer, op_id, signature, result(False, "The prior operation's outcome is unknown."))
        outcomes: list[dict] = []
        for index, action in enumerate(actions):
            try:
                step_id = op_id if len(actions) == 1 else f"{op_id}:{index}"
                outcome = self._execute(action, peer, step_id)
            except Exception:
                outcome = result(False, "Could not complete the linked action.")
            outcomes.append({"action": action.name, **outcome})
            self.store.audit(peer, action.name, "success" if outcome.get("ok") else "failure")
            if not outcome.get("ok"):
                break
        response = result(
            all(outcome.get("ok") for outcome in outcomes),
            " ".join(outcome.get("message", "") for outcome in outcomes),
            steps=outcomes,
        )
        self.store.save_receipt(peer, op_id, signature, response)
        return response
