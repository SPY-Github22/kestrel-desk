"""Desktop voice and CLI integration for the typed Kestrel Link receiver."""

from __future__ import annotations

import re
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from PyQt6.QtCore import QObject, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QApplication, QInputDialog, QMessageBox

from src.core.intent_parser import IntentType, extract_device_target, parse_confirmation_reply
from src.core.link_protocol import LinkAction, classify_remote_risk, clipboard_action, compile_link_routine, compile_remote_actions, extract_online_task, new_id
from src.core.link_receiver import result
from src.core.link_service import KestrelLinkService
from src.core.link_store import Peer, private_write
from src.desktop.reminder_manager import local_timezone
from src.ui.circle_widget import CircleState

if TYPE_CHECKING:
    from src.daemon import MiniAlexaDaemon

_MEDIA = {
    "PLAY": "play", "PAUSE": "pause", "PLAY_PAUSE": "play_pause", "NEXT": "next_track", "PREVIOUS": "previous_track",
}
_STATUS = frozenset({"BATTERY_STATUS", "SYSTEM_TIME", "RING_DEVICE", "LOCK_SCREEN", "WHAT_IS_PLAYING"})
_ACTIONS = frozenset(_MEDIA) | _STATUS | frozenset({
    "OPEN_APP", "REMINDER_SET", "TIMER_SET", "CLIPBOARD_PUSH", "LINK_PUSH", "NOTE_PUSH",
    "SET_VOLUME", "SYSTEM_VOLUME", "VOLUME_UP", "VOLUME_DOWN", "MUTE", "UNMUTE",
})
_TASKS = re.compile(r"^(?:what(?:'s| is) queued|(?:show|list)(?: my)? queued tasks)(?: for (?:my )?(.+?))?\??$", re.I)
_CANCEL = re.compile(r"^cancel queued task ([0-9]{1,10})[.?!]?$", re.I)
_APPROVE = re.compile(r"^approve queued task ([0-9]{1,10})[.?!]?$", re.I)


class _DesktopCall(QObject):
    requested = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.requested.connect(self._run)

    @pyqtSlot(object)
    def _run(self, call: Callable[[], None]) -> None:
        call()

    def run(self, call: Callable[[], bool]) -> bool:
        if self.thread() == QThread.currentThread():
            return call()
        done = threading.Event()
        guard = threading.Lock()
        outcome = False
        active = True

        def perform() -> None:
            nonlocal outcome
            with guard:
                if active:
                    try:
                        outcome = call()
                    finally:
                        done.set()

        self.requested.emit(perform)
        done.wait(2)
        with guard:
            active = False
            return outcome


@dataclass(frozen=True)
class _Pending:
    peer: Peer | None
    actions: tuple[LinkAction, ...]
    op_id: str
    token: str
    expires_at: float
    deadline: float | None = None
    remaining: tuple[tuple[Peer | None, tuple[LinkAction, ...]], ...] = ()
    outcomes: tuple[str, ...] = ()


class DesktopLinkController:
    def __init__(self, daemon: MiniAlexaDaemon, directory: Path, config: dict):
        self.daemon = daemon
        self._gui = _DesktopCall()
        self._pending: _Pending | None = None
        self._pending_lock = threading.Lock()
        self._app_names = {name.casefold(): name for name in daemon.system.list_known_app_names()}
        self._app_names.setdefault("vs code", self._app_names.get("visual studio code", "vs code"))
        self._app_names.setdefault("vscode", self._app_names["vs code"])
        self._last_activity = time.monotonic()
        enabled = config.get("link_actions")
        self._actions = _ACTIONS & set(enabled) if isinstance(enabled, list) and all(isinstance(item, str) for item in enabled) else _ACTIONS
        self.service = KestrelLinkService(
            directory, self._execute, allowed=self._allowed,
            host=str(config.get("link_bind", "0.0.0.0")), port=int(config.get("link_port", 8765)),
            advertised_host=config.get("link_advertised_host"),
            name=config.get("link_name"), presence=self._presence,
            completed=lambda message: daemon._notify(message, CircleState.RESPONDING, local_only=True),
        )

    def _presence(self) -> dict:
        locked = self.daemon._is_screen_locked()
        idle = int(time.monotonic() - self._last_activity)
        try:
            import psutil

            battery = psutil.sensors_battery()
        except (ImportError, OSError, AttributeError):
            battery = None
        return {
            "locked": locked, "screen_on": not locked, "idle_sec": idle,
            "battery": round(battery.percent) if battery else None,
            "charging": battery.power_plugged if battery else None,
            "capabilities": sorted(self._actions),
        }

    def _allowed(self, action: LinkAction) -> bool:
        if action.name not in self._actions:
            return False
        if action.name == "OPEN_APP":
            return (action.query or "").casefold() in self._app_names
        if action.name == "SYSTEM_VOLUME":
            return action.query in (None, "status")
        return True

    def _execute(self, action: LinkAction, peer: str, op_id: str) -> dict:
        daemon = self.daemon
        name, query, value = action.name, action.query or "", action.value
        if method := _MEDIA.get(name):
            operation = getattr(daemon.spotify, method, None)
            if operation is None:
                operation = getattr(daemon.spotify, method.replace("_track", ""))
            ok = operation()
            return result(bool(ok), "Playback updated." if ok else "Could not update playback.")
        match name:
            case "OPEN_APP":
                ok, message = daemon.system.open_app(self._app_names[query.casefold()])
            case "BATTERY_STATUS":
                ok, message = daemon.system.get_battery_status()
            case "SYSTEM_TIME":
                ok, message = True, daemon.system.get_time_summary()
            case "LOCK_SCREEN":
                ok, message = daemon.system.lock_screen()
            case "REMINDER_SET":
                ok, message = daemon.reminders.schedule(query, remote_operation=(peer, op_id))
                if ok:
                    message = "Reminder set."
            case "TIMER_SET":
                ok, message, _ = daemon.timers.set_timer(value or 0, label=query)
            case "NOTE_PUSH":
                directory = Path.home() / "Documents" / "AlexaNotes"
                directory.mkdir(parents=True, exist_ok=True)
                filename = f"Kestrel-{peer}-{op_id.replace(':', '-')}.md"
                private_write(directory / filename, query.encode())
                ok, message = True, "Note saved in AlexaNotes."
            case "RING_DEVICE":
                daemon.voice_engine.play_chime()
                daemon._update_interaction(CircleState.RESPONDING, "A paired device is looking for this computer.")
                ok, message = True, "Rang your computer."
            case "CLIPBOARD_PUSH" | "LINK_PUSH":
                def copy() -> bool:
                    app = QApplication.instance()
                    if app is None:
                        return False
                    app.clipboard().setText(query)
                    return True

                ok = self._gui.run(copy)
                message = ("Link copied." if name == "LINK_PUSH" else "Clipboard received.") if ok else "Clipboard is unavailable."
            case "SET_VOLUME" | "VOLUME_UP" | "VOLUME_DOWN" | "MUTE" | "UNMUTE" | "SYSTEM_VOLUME":
                return self._volume(action)
            case "WHAT_IS_PLAYING":
                track = daemon.spotify.get_current_track()
                ok, message = True, f"Now playing {track.title}." if track and track.title else "Nothing is currently playing."
            case _:
                return result(False, "That action is unavailable on this computer.")
        return result(ok, message)

    def _volume(self, action: LinkAction) -> dict:
        media = self.daemon.spotify
        if os.name == "nt" and action.name != "SYSTEM_VOLUME":
            operation = {
                "SET_VOLUME": "set", "VOLUME_UP": "up", "VOLUME_DOWN": "down",
                "MUTE": "mute", "UNMUTE": "unmute",
            }[action.name]
            return result(*self.daemon.system.adjust_volume(operation, action.value if action.value is not None else 10))
        match action.name:
            case "SET_VOLUME":
                media.set_volume(action.value)
            case "VOLUME_UP":
                media.volume_up(action.value or 10)
            case "VOLUME_DOWN":
                media.volume_down(action.value or 10)
            case "MUTE" | "UNMUTE":
                media.set_mute(action.name == "MUTE")
        volume, muted = media.get_volume()
        return result(True, "Muted." if muted else f"Volume {round(volume * 100)} percent.")

    def _compile(self, text: str) -> tuple[LinkAction, ...]:
        return compile_remote_actions(text, self.daemon.parser, self._lookup)

    def _lookup(self, command: str) -> str | None:
        routine = self.daemon.memory.get_routine(command)
        return routine.command_chain if routine else None

    def handle(self, raw_command: str, *, local_cli: bool = False) -> dict | None:
        # Keep pending link approvals separate from the application's local confirmation state.
        command = raw_command.strip()
        self._last_activity = time.monotonic()
        text = command.casefold().rstrip(".?!")
        try:
            if text in {"lock down link", "kestrel, lock down link", "kestrel lock down link"}:
                self.set_paused(True)
                return result(True, "Kestrel Link is paused.")
            if local_cli and (text == "pair" or text.startswith("pair ") or text == "link" or text.startswith("link ")):
                return self._cli(command)
            with self._pending_lock:
                pending, self._pending = self._pending, None
            if pending and (answer := parse_confirmation_reply(command)) is not None:
                if not answer:
                    return result(True, "Cancelled.")
                if pending.expires_at <= time.monotonic():
                    return result(False, "That linked confirmation expired.")
                if pending.deadline is not None and not self.service.store.mark_sent(pending.op_id, approved=True):
                    return result(False, "That linked task was cancelled or expired.")
                if pending.peer is None:
                    reply = self._run_local_steps(pending.actions, pending.op_id)
                    device_name = self.service.name
                else:
                    device_name = pending.peer.name
                    reply = self.service.send(
                        pending.peer, pending.actions, op_id=pending.op_id, confirm_id=pending.token, deadline=pending.deadline,
                    )
                if reply is None:
                    return result(False, f"{device_name} is offline, or the result could not be confirmed.")
                if pending.deadline is not None:
                    self.service.store.finish_task(pending.op_id, reply)
                if pending.remaining or pending.outcomes:
                    summary = (*pending.outcomes, f"{device_name}: {reply['message']}")
                    if reply.get("ok"):
                        return self._run_plan(pending.remaining, summary)
                    return result(False, " ".join(summary))
                return reply
            if queued := extract_online_task(command, datetime.now(local_timezone())):
                target, action, deadline = queued
                peer = self.service.resolve(target)
                return self._queue(peer, self._compile(action), deadline=deadline)
            if listing := _TASKS.fullmatch(command):
                peer_id = self.service.resolve(listing[1]).device_id if listing[1] else None
                return self._list_tasks(peer_id)
            if cancel := _CANCEL.fullmatch(command):
                ok = self.service.store.cancel_task(int(cancel[1]))
                return result(ok, "Queued task cancelled." if ok else "That task is already sending, finished, or missing.")
            if approve := _APPROVE.fullmatch(command):
                return self._approve_task(int(approve[1]))

            aliases = [self.service.name, *[peer.name for peer in self.service.store.peers()]]
            if plan := compile_link_routine(command, self.daemon.parser, self._lookup, aliases):
                local = {"laptop", self.service.name.casefold()}
                return self._run_plan(tuple((None if alias in local else self.service.resolve(alias), actions) for alias, actions in plan))
            target, routed = extract_device_target(command, aliases)
            if target is None:
                return None
            peer = self.service.resolve(target)
            parsed = self.daemon.parser.parse(routed, allow_song_fallback=False)
            if parsed.intent is IntentType.LINK_STATUS or re.match(r"^is\b", routed, re.I) and routed == command:
                state = next(item for item in self.service.status() if item["device_id"] == peer.device_id)
                path = state["path"]
                return result(True, f"{peer.name} is connected over {path}." if path else f"{peer.name} is offline.")
            if routed.casefold().rstrip(".?!") == "continue this" or text.startswith("send this tab to "):
                link = self.daemon.context.recent_screen_link()
                if not link:
                    return result(False, "Ask Kestrel to read the current link, then try the handoff again.")
                actions = (clipboard_action(link, use_link=True),)
            elif text.startswith(("send my live notes to ", "send these live notes to ")):
                notes = self.daemon._notes_session
                if notes is None:
                    return result(False, "There is no active live notes session to share.")
                action = LinkAction("NOTE_PUSH", notes.path.read_text(encoding="utf-8"))
                action.validate()
                actions = (action,)
            elif parsed.intent is IntentType.SEND_CLIPBOARD or re.match(r"^send\b", routed, re.I) and routed == command:
                ok, copied = self.daemon.desktop.read_clipboard_text()
                if not ok:
                    return result(False, "No clipboard text is available.")
                actions = (clipboard_action(copied, use_link="this link" in text),)
            elif re.match(r"^(?:ring|find)\b", routed, re.I) and routed == command:
                actions = (LinkAction("RING_DEVICE"),)
            else:
                actions = self._compile(routed)
            op_id = new_id()
            reply = self.service.send(peer, actions, op_id=op_id)
            if reply is None:
                if all(action.name in {"REMINDER_SET", "LINK_PUSH", "NOTE_PUSH"} for action in actions):
                    return self._queue(peer, actions, op_id=op_id)
                return result(False, f"{peer.name} is offline, or the result could not be confirmed.")
            token = reply.get("confirm_id")
            if isinstance(token, str):
                with self._pending_lock:
                    self._pending = _Pending(peer, actions, op_id, token, time.monotonic() + 15)
                return result(True, reply.get("message", "Confirm the linked action?"), confirmation_required=True)
            return reply
        except ValueError as exc:
            return result(False, str(exc))

    def _run_plan(
        self, plan: tuple[tuple[Peer | None, tuple[LinkAction, ...]], ...], outcomes: tuple[str, ...] = (),
    ) -> dict:
        if self.service.paused and any(peer is not None for peer, _ in plan):
            return result(False, "Kestrel Link is paused.")
        for index, (peer, actions) in enumerate(plan):
            op_id = new_id()
            if peer is None:
                device_name = self.service.name
                if any(classify_remote_risk(action.name) == "confirm" for action in actions):
                    with self._pending_lock:
                        self._pending = _Pending(None, actions, op_id, "", time.monotonic() + 15,
                                                 remaining=plan[index + 1:], outcomes=outcomes)
                    names = ", then ".join(action.name.replace("_", " ").lower() for action in actions)
                    return result(True, " ".join((*outcomes, f"So you want me to {names} on {device_name}?")),
                                  confirmation_required=True)
                reply = self._run_local_steps(actions, op_id)
            else:
                device_name = peer.name
                reply = self.service.send(peer, actions, op_id=op_id)
            if reply is None:
                return result(False, " ".join((*outcomes, f"{device_name} is offline. The routine stopped there.")))
            if isinstance(token := reply.get("confirm_id"), str):
                with self._pending_lock:
                    self._pending = _Pending(peer, actions, op_id, token, time.monotonic() + 15,
                                             remaining=plan[index + 1:], outcomes=outcomes)
                return result(True, " ".join((*outcomes, reply["message"])), confirmation_required=True)
            outcomes = (*outcomes, f"{device_name}: {reply['message']}")
            if not reply.get("ok"):
                return result(False, " ".join(outcomes))
        return result(True, " ".join(outcomes))

    def _run_local_steps(self, actions: tuple[LinkAction, ...], op_id: str) -> dict:
        if not all(self._allowed(action) for action in actions):
            return result(False, "A routine step is unavailable on this computer.")
        messages = []
        for index, action in enumerate(actions):
            outcome = self._execute(action, self.service.store.device_id, f"{op_id}:{index}")
            messages.append(outcome["message"])
            if not outcome.get("ok"):
                return result(False, " ".join(messages))
        return result(True, " ".join(messages))

    def _queue(
        self, peer: Peer, actions: tuple[LinkAction, ...],
        *, deadline: float | None = None, op_id: str | None = None,
    ) -> dict:
        task = self.service.queue(peer, actions, deadline if deadline is not None else time.time() + 86_400, op_id=op_id)
        return result(True, f"Queued link task {task['number']} for {peer.name}.")

    def _approve_task(self, number: int) -> dict:
        task = self.service.store.approval_task(number)
        if task is None:
            return result(False, "That queued task is not waiting for approval.")
        op_id, target, deadline, actions = task
        peer = self.service.resolve(target)
        reply = self.service.send(peer, actions, op_id=op_id, deadline=deadline)
        if reply is None:
            return result(False, f"{peer.name} is offline.")
        if isinstance(token := reply.get("confirm_id"), str):
            with self._pending_lock:
                self._pending = _Pending(peer, actions, op_id, token, time.monotonic() + 15, deadline)
            return result(True, reply["message"], confirmation_required=True)
        if self.service.store.mark_sent(op_id, approved=True):
            self.service.store.finish_task(op_id, reply)
        return reply

    def _list_tasks(self, peer_id: str | None = None) -> dict:
        tasks = self.service.store.tasks(peer_id)
        return result(True, "\n".join(
            f"Task {item['number']}: {', '.join(name.replace('_', ' ').lower() for name in item['actions'])} ({item['status']})."
            for item in tasks[:20]
        ) or "There are no link tasks.")

    def set_paused(self, paused: bool) -> None:
        with self._pending_lock:
            self._pending = None
        self.service.set_paused(paused)

    def confirmation(self) -> _Pending | None:
        with self._pending_lock:
            pending = self._pending
            return pending if pending is not None and pending.expires_at > time.monotonic() else None

    def show_pairing(self) -> None:
        try:
            invitation = self.service.create_pairing_session()
        except ValueError as exc:
            QMessageBox.information(None, "Kestrel Link", str(exc))
            return
        QInputDialog.getText(None, "Link Phone", "Paste this invitation into Kestrel Desk Setup. It expires in two minutes.",
                             text=invitation.uri())
        pending = self.service.pending_pairing()
        if pending is None:
            return
        approval = QMessageBox.question(
            None, "Approve linked phone",
            f"Pair {pending.name}? Compare the fingerprint with the phone before approving.\n\n{pending.fingerprint}",
        )
        if approval == QMessageBox.StandardButton.Yes:
            try:
                self.service.approve_pair(pending.fingerprint)
            except ValueError as exc:
                QMessageBox.information(None, "Kestrel Link", str(exc))

    def _cli(self, command: str) -> dict:
        group, _, rest = command.partition(" ")
        verb, _, arguments = rest.partition(" ")
        verb = verb.casefold()
        if group.casefold() == "pair":
            if verb == "approve":
                peer = self.service.approve_pair(arguments.strip())
                return result(True, f"Paired {peer.name}.")
            if verb == "pending":
                peer = self.service.pending_pairing()
                if peer is None:
                    return result(False, "No device is waiting for pairing approval.")
                return result(True, f"{peer.name} is waiting. Compare this fingerprint with the phone, then run:\nkestrel pair approve {peer.fingerprint}")
            if verb in {"", "host"}:
                invitation = self.service.create_pairing_session(host=arguments.strip() or None)
                return result(True, "Scan this invitation with Kestrel Desk. It expires in two minutes.", pairing_uri=invitation.uri())
            return result(False, "Use kestrel pair, kestrel pair pending, or kestrel pair approve <fingerprint>.")
        match verb:
            case "pause" | "resume":
                self.set_paused(verb == "pause")
                return result(True, "Kestrel Link paused." if verb == "pause" else "Kestrel Link resumed.")
            case "unpair":
                peer = self.service.resolve(arguments)
                self.service.unpair(peer.device_id)
                return result(True, f"Unpaired {peer.name}.")
            case "rename":
                device, separator, alias = arguments.partition(" as ")
                if not separator or not 1 <= len(alias.strip()) <= 64 or not alias.isprintable():
                    return result(False, "Use kestrel link rename <device> as <name>.")
                peer = self.service.resolve(device)
                self.service.store.rename_peer(peer.device_id, alias.strip())
                return result(True, f"Device renamed to {alias.strip()}.")
            case "tasks":
                if arguments.casefold().startswith("on "):
                    return self._remote_tasks(self.service.resolve(arguments[3:]))
                return self._list_tasks(self.service.resolve(arguments).device_id if arguments else None)
            case "cancel":
                number, separator, target = arguments.partition(" on ")
                if separator and re.fullmatch(r"[0-9]{1,10}", number):
                    peer = self.service.resolve(target)
                    return self.service.remote_tasks(peer, int(number)) or result(False, f"{peer.name} is offline.")
                return result(False, "Use kestrel link cancel <number> on <device>.")
            case "audit":
                names = {peer.device_id: peer.name for peer in self.service.store.peers()}
                return result(True, "\n".join(
                    f"{datetime.fromtimestamp(row['ts']).isoformat(timespec='seconds')} "
                    f"{names.get(row['peer'], row['peer'])} {row['action']} {row['outcome']}"
                    for row in self.service.store.recent_audit()
                ) or "There are no link audit entries.")
            case "status" | "":
                if self.service.paused:
                    return result(True, "Kestrel Link is paused.")
                devices = self.service.status()
                return result(True, "\n".join(f"{item['name']}: {item['path'] or 'Offline'}" for item in devices) or "No devices paired.")
        return result(False, "Use kestrel link status, pause, resume, unpair, rename, tasks, cancel, or audit.")

    def _remote_tasks(self, peer: Peer) -> dict:
        reply = self.service.remote_tasks(peer)
        if reply is None:
            return result(False, f"{peer.name} is offline.")
        if not reply.get("ok"):
            return reply
        entries = reply.get("tasks")
        if not isinstance(entries, list):
            return result(False, "This device sent an invalid task list.")
        summaries = [
            f"Task {entry['number']}: {', '.join(name.replace('_', ' ').lower() for name in entry['actions'])} ({entry['status']})."
            for entry in entries[:30]
            if isinstance(entry, dict) and type(entry.get("number")) is int
            and entry.get("status") in {"queued", "sending", "done", "failed", "expired", "cancelled", "awaiting_confirmation"}
            and isinstance(entry.get("actions"), list)
            and all(isinstance(action, str) and action.isupper() and len(action) <= 30 for action in entry["actions"])
        ]
        return result(True, "\n".join(summaries) or f"{peer.name} has no link tasks.")
