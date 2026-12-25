"""Desktop Kestrel Link service with separate enrollment and command listeners."""

from __future__ import annotations

import asyncio
import logging
import math
import re
import secrets
import socket
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from src.core.link_protocol import (
    FRAME_LIMIT, LinkAction, PairingInvitation, canonical_json, check_id, decode_json, encode_frame, new_id, validate_envelope,
)
from src.core.link_receiver import LinkReceiver, result
from src.core.link_store import LinkStore, Peer
from src.core.link_tls import LinkIdentity, authenticated_fingerprint, parse_peer_certificate
from src.core.web_search import sanitize_untrusted_text

logger = logging.getLogger("mini_alexa.link")
_wire_logs = logging.getLogger("mini_alexa.link.transport")
_wire_logs.setLevel(logging.CRITICAL + 1)


def _lan_address() -> str:
    try:
        # UDP connect selects a local interface without sending a datagram.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
    except OSError:
        return socket.gethostname() + ".local"


@dataclass(frozen=True)
class Enrollment:
    peer: Peer
    check_token: str
    expires_at: float


@dataclass(eq=False)
class Channel:
    socket: ServerConnection
    pending: dict[str, asyncio.Future]
    listening_path: str


class KestrelLinkService:
    def __init__(
        self, directory: Path, execute: Callable[[LinkAction, str, str], dict],
        *, allowed: Callable[[LinkAction], bool], host: str = "::", port: int = 8765,
        advertised_host: str | None = None, name: str | None = None,
        presence: Callable[[], dict] | None = None, completed: Callable[[str], None] | None = None,
    ) -> None:
        if not 1 <= port <= 65534:
            raise ValueError("Kestrel Link needs two consecutive ports starting between 1 and 65534.")
        self.store = LinkStore(directory)
        self.identity = LinkIdentity(directory, self.store.device_id)
        self.receiver = LinkReceiver(self.store, execute, allowed=allowed)
        self.host, self.port = host, port
        self.name = name or socket.gethostname()
        self.advertised_host = advertised_host or _lan_address()
        self._presence = presence
        self._completed = completed
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._ready = threading.Event()
        self._tls = None
        self._channels: dict[str, Channel] = {}
        self._status_lock = threading.RLock()
        self._peer_presence: dict[str, dict] = {}
        self._wake_claims: dict[str, tuple[float, float]] = {}
        self._enrollment_lock = threading.Lock()
        self._invitation: tuple[str, float] | None = None
        self._enrollment: Enrollment | None = None
        self._last_approval: Enrollment | None = None

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return self._loop is not None
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_thread, name="KestrelLink", daemon=True)
        self._thread.start()
        return self._ready.wait(6) and self._loop is not None

    def _run_thread(self) -> None:
        try:
            asyncio.run(self._run())
        except (OSError, ValueError):
            logger.exception("Could not start Kestrel Link listeners.")
        finally:
            self._loop = None
            self._ready.set()

    async def _run(self) -> None:
        self._tls = self.identity.server([peer.certificate for peer in self.store.peers()])
        settings = dict(max_size=FRAME_LIMIT, max_queue=8, open_timeout=5, close_timeout=1, compression=None, logger=_wire_logs)
        async with (
            serve(self._session, self.host, self.port, ssl=self._tls, ping_interval=15, ping_timeout=15, **settings),
            serve(self._pairing_socket, self.host, self.port + 1, ssl=self.identity.server(None), **settings),
        ):
            self._loop = asyncio.get_running_loop()
            self._stop_event = asyncio.Event()
            self._ready.set()
            advertiser = await asyncio.to_thread(self._advertise)
            try:
                await self._stop_event.wait()
            finally:
                if advertiser is not None:
                    await asyncio.to_thread(advertiser.close)

    def _advertise(self):
        try:
            from zeroconf import ServiceInfo, Zeroconf

            service_type = "_kestrel._tcp.local."
            hostname = re.sub(r"[^a-zA-Z0-9-]", "-", socket.gethostname()).strip("-")[:50] or "kestrel"
            address = self.host if self.host not in {"0.0.0.0", "::"} else _lan_address()
            info = ServiceInfo(
                service_type, f"Kestrel-{self.store.device_id}.{service_type}",
                parsed_addresses=[address], port=self.port,
                properties={"id": self.store.device_id}, server=f"{hostname}.local.",
            )
            advertiser = Zeroconf()
            try:
                advertiser.register_service(info)
            except Exception:
                advertiser.close()
                raise
            return advertiser
        except Exception:
            logger.info("Kestrel Link mDNS is unavailable. Direct addresses can still be used.")
            return None

    def stop(self) -> None:
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        if self._thread:
            self._thread.join()
            self._thread = None
        self.store.close()

    @property
    def paused(self) -> bool:
        return self.store.paused

    def set_paused(self, paused: bool) -> None:
        self.receiver.set_paused(paused)
        if paused:
            with self._enrollment_lock:
                self._invitation = self._enrollment = self._last_approval = None
            self._schedule(self._disconnect_all)
        else:
            self._schedule(self._drain_all)

    def unpair(self, peer_id: str) -> bool:
        removed = self.receiver.revoke(peer_id)
        if removed:
            self._schedule(self._disconnect_peer, peer_id)
        return removed

    def create_pairing_session(self, ttl_sec: int = 120, *, host: str | None = None) -> PairingInvitation:
        with self._enrollment_lock:
            if self.paused or self._loop is None:
                raise ValueError("Resume or enable Kestrel Link before pairing.")
            token = secrets.token_urlsafe(16)
            self._invitation = token, time.monotonic() + min(ttl_sec, 120)
            self._enrollment = self._last_approval = None
            return PairingInvitation(host or self.advertised_host, self.port, self.identity.fingerprint, token)

    def pending_pairing(self) -> Peer | None:
        with self._enrollment_lock:
            enrollment = self._enrollment
            return enrollment.peer if enrollment and enrollment.expires_at > time.monotonic() else None

    def approve_pair(self, fingerprint: str) -> Peer:
        with self._enrollment_lock:
            enrollment = self._enrollment
            if self.paused or enrollment is None or enrollment.expires_at <= time.monotonic():
                raise ValueError("No device is waiting for pairing approval.")
            if fingerprint.casefold() != enrollment.peer.fingerprint:
                raise ValueError("The fingerprint does not match the device waiting to pair.")
            try:
                self.store.add_peer(enrollment.peer)
            except sqlite3.IntegrityError as exc:
                raise ValueError("That device is already paired.") from exc
            if self._tls:
                self._tls.load_verify_locations(cadata=enrollment.peer.certificate)
            self._enrollment = None
            self._last_approval = enrollment
            self.store.audit(enrollment.peer.device_id, "LINK", "paired")
            return enrollment.peer

    async def _pairing_socket(self, connection: ServerConnection) -> None:
        if connection.request.path != "/pair":
            await connection.close(1008)
            return
        try:
            request = decode_json(await asyncio.wait_for(connection.recv(), 5))
            reply = self._pair_request(request)
            await connection.send(canonical_json(reply))
        except (ConnectionClosed, TimeoutError, ValueError):
            await connection.close(1008)

    def _pair_request(self, request: dict) -> dict:
        with self._enrollment_lock:
            if self.paused:
                return result(False, "Kestrel Link is paused.")
            now = time.monotonic()
            check = request.get("check_token")
            if request.keys() == {"check_token"}:
                if not isinstance(check, str) or not check.isascii():
                    raise ValueError("Invalid pairing check.")
                for enrollment in (self._last_approval, self._enrollment):
                    if enrollment and enrollment.expires_at > now and secrets.compare_digest(check, enrollment.check_token):
                        if enrollment is self._last_approval:
                            return result(True, "Paired.", device_id=self.store.device_id, name=self.name, server_pem=self.identity.pem)
                        return result(True, "Waiting for laptop approval.", pending=True)
                return result(False, "Pairing approval expired.")
            if request.keys() != {"token", "name", "kind", "device_id", "certificate"}:
                raise ValueError("Invalid pairing request.")
            token = request["token"]
            invitation = self._invitation
            if not isinstance(token, str) or not token.isascii() or invitation is None or invitation[1] <= now:
                return result(False, "Pairing invitation expired.")
            if not secrets.compare_digest(token, invitation[0]):
                return result(False, "Pairing invitation is invalid.")
            name = request["name"]
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64 or not name.isprintable():
                raise ValueError("Invalid device name.")
            if request["kind"] not in ("phone", "laptop"):
                raise ValueError("Invalid device type.")
            device_id = check_id(request["device_id"])
            if device_id == self.store.device_id or any(peer.device_id == device_id for peer in self.store.peers()):
                return result(False, "That device is already paired.")
            certificate, fingerprint = parse_peer_certificate(request["certificate"])
            if fingerprint == self.identity.fingerprint or any(peer.fingerprint == fingerprint for peer in self.store.peers()):
                return result(False, "That device certificate is already in use.")
            peer = Peer(device_id, name.strip(), request["kind"], fingerprint, certificate)
            self._invitation = None
            self._enrollment = Enrollment(peer, secrets.token_urlsafe(24), invitation[1])
            return result(True, "Approve pairing on the laptop.", check_token=self._enrollment.check_token, fingerprint=fingerprint)

    async def _session(self, connection: ServerConnection) -> None:
        fp = authenticated_fingerprint(connection.transport.get_extra_info("ssl_object"))
        peer = next((device for device in self.store.peers() if device.fingerprint == fp), None)
        if peer is None or self.paused or connection.request.path not in ("/link", "/link/mesh"):
            await connection.close(1008)
            return
        peer_id = peer.device_id
        channel = Channel(connection, {}, "Mesh" if connection.request.path.endswith("/mesh") else "LAN")
        seen: set[str] = set()
        recent: deque[str] = deque()
        with self._status_lock:
            previous = self._channels.get(peer_id)
            self._channels[peer_id] = channel
        if previous:
            await previous.socket.close(1000)
        heartbeat = asyncio.create_task(self._publish_presence(channel))
        drain = asyncio.create_task(self._drain(peer_id, channel))
        try:
            async for raw in connection:
                frame = validate_envelope(raw)
                frame_id = frame["id"]
                if frame_id in seen:
                    continue
                if len(recent) == 1024:
                    seen.remove(recent.popleft())
                seen.add(frame_id)
                recent.append(frame_id)
                if not self.receiver.allowed(peer_id):
                    await connection.close(1008)
                    break
                await self._on_frame(channel, peer_id, frame)
        except (ConnectionClosed, ValueError):
            await connection.close(1008)
        finally:
            heartbeat.cancel()
            drain.cancel()
            for waiting in channel.pending.values():
                if not waiting.done():
                    waiting.set_result(None)
            with self._status_lock:
                if self._channels.get(peer_id) is channel:
                    self._channels.pop(peer_id, None)
                    self._peer_presence.pop(peer_id, None)
            await asyncio.gather(heartbeat, drain, return_exceptions=True)

    async def _on_frame(self, channel: Channel, peer_id: str, frame: dict) -> None:
        op_id = frame["op_id"]
        payload: dict = frame["payload"]
        match frame["type"]:
            case "reply":
                waiting = channel.pending.get(op_id)
                if waiting and not waiting.done():
                    waiting.set_result(payload)
            case "exec":
                response = await asyncio.to_thread(self.receiver.receive, peer_id, op_id, payload)
                await channel.socket.send(encode_frame("reply", op_id, response))
            case "presence":
                clean = {key: value for key, value in payload.items() if key in (
                    "screen_on", "locked", "idle_sec", "battery", "charging", "capabilities",
                )}
                with self._status_lock:
                    self._peer_presence[peer_id] = clean
            case "tasks":
                response = self._task_query(peer_id, payload)
                await channel.socket.send(encode_frame("reply", op_id, response))
            case "task_reply":
                await self._task_notice(peer_id, op_id, payload)
            case "wake_claim":
                score = payload.get("rms")
                if channel.listening_path == "LAN" and type(score) in (float, int) and math.isfinite(score) and 0 <= score <= 32768:
                    with self._status_lock:
                        now = time.monotonic()
                        previous = self._wake_claims.get(peer_id)
                        if previous is None or now - previous[1] > 0.35:
                            self._wake_claims[peer_id] = float(score), now

    def should_answer_wake(self, score: float) -> bool:
        if self.paused:
            return True
        with self._status_lock:
            peers = [peer for peer, channel in self._channels.items() if channel.listening_path == "LAN"]
        if not peers:
            return True
        now = time.monotonic()
        self._schedule(self._send_wake_claim, score)
        threading.Event().wait(0.035)
        with self._status_lock:
            own = score, self.store.device_id
            return all(
                (claimed, peer) <= own or stamp < now - 0.35
                for peer in peers if peer in self._wake_claims
                for claimed, stamp in [self._wake_claims[peer]]
            )

    async def _send_wake_claim(self, score: float) -> None:
        notice = encode_frame("wake_claim", new_id(), {"rms": score})
        await asyncio.gather(*(
            channel.socket.send(notice) for channel in self._channels.values() if channel.listening_path == "LAN"
        ), return_exceptions=True)

    async def _task_notice(self, peer_id: str, op_id: str, payload: dict) -> None:
        number = payload.get("number")
        if not self._completed or type(number) is not int or not 0 < number <= 10**10 or type(payload.get("ok")) is not bool:
            return
        if self.store.receipt(peer_id, op_id, "task-notice") is not None:
            return
        self.store.save_receipt(peer_id, op_id, "task-notice", result(True, "Notification recorded."))
        suffix = "completed" if payload["ok"] else "needs attention"
        await asyncio.to_thread(self._completed, f"Linked task {number} {suffix}.")

    def _task_query(self, peer_id: str, payload: dict) -> dict:
        if not self.receiver.allowed(peer_id):
            return result(False, "Kestrel Link is paused.")
        if payload.keys() == {"cancel"} and type(payload["cancel"]) is int:
            ok = self.store.cancel_task(payload["cancel"])
            self.store.audit(peer_id, "TASK_CANCEL", "success" if ok else "rejected")
            return result(ok, "Queued task cancelled." if ok else "That task is already sending, finished, or missing.")
        if payload:
            return result(False, "Task inspection expects an empty request.")
        summaries = [{
            key: task[key] for key in ("number", "target_device_id", "status", "actions")
        } for task in self.store.tasks()[:30]]
        return result(True, "Here are this device's link tasks.", tasks=summaries)

    async def _publish_presence(self, channel: Channel) -> None:
        while self._presence is not None:
            try:
                payload = await asyncio.to_thread(self._presence)
                await channel.socket.send(encode_frame("presence", new_id(), payload))
            except (ConnectionClosed, ValueError):
                return
            await asyncio.sleep(15)

    async def _disconnect_peer(self, peer_id: str) -> None:
        if channel := self._channels.get(peer_id):
            await channel.socket.close(1008)

    async def _disconnect_all(self) -> None:
        await asyncio.gather(*(self._disconnect_peer(peer_id) for peer_id in tuple(self._channels)))

    def _schedule(self, method: Callable, *args: object) -> None:
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(lambda: loop.create_task(method(*args)))

    def _submit(self, method: Callable, *args: object, timeout: float) -> dict | None:
        loop = self._loop
        if loop is None:
            return None
        future = asyncio.run_coroutine_threadsafe(method(*args), loop)
        try:
            return future.result(timeout + 2)
        except TimeoutError:
            future.cancel()
            return None

    def resolve(self, alias: str) -> Peer:
        key = alias.casefold()
        peers = self.store.peers()
        matches = [peer for peer in peers if key in {peer.device_id, peer.name.casefold()}]
        if not matches:
            matches = [peer for peer in peers if key == peer.kind]
        if len(matches) > 1:
            raise ValueError(f"Which device: {', '.join(peer.name for peer in matches)}?")
        if not matches:
            raise ValueError(f"No device named {alias} is paired.")
        return matches[0]

    def status(self) -> list[dict]:
        with self._status_lock:
            return [{
                "device_id": peer.device_id, "name": peer.name, "kind": peer.kind,
                "path": self._channels[peer.device_id].listening_path if peer.device_id in self._channels else None,
                "presence": self._peer_presence.get(peer.device_id, {}).copy(),
            } for peer in self.store.peers()]

    def send(
        self, peer: Peer, actions: tuple[LinkAction, ...], *, op_id: str | None = None,
        confirm_id: str | None = None, deadline: float | None = None, timeout: float = 12,
    ) -> dict | None:
        payload = {"actions": [action.to_dict() for action in actions]}
        if confirm_id is not None:
            payload["confirm_id"] = confirm_id
        if deadline is not None:
            payload["deadline"] = deadline
        return self._submit(self._send, peer.device_id, "exec", op_id or new_id(), payload, timeout, timeout=timeout)

    def remote_tasks(self, peer: Peer, task_number: int | None = None) -> dict | None:
        payload = {} if task_number is None else {"cancel": task_number}
        return self._submit(self._send, peer.device_id, "tasks", new_id(), payload, 8, timeout=8)

    async def _send(self, peer_id: str, kind: str, op_id: str, payload: dict, timeout: float) -> dict | None:
        channel = self._channels.get(peer_id)
        if not channel or not self.receiver.allowed(peer_id) or op_id in channel.pending:
            return None
        pending = asyncio.get_running_loop().create_future()
        channel.pending[op_id] = pending
        try:
            await channel.socket.send(encode_frame(kind, op_id, payload))
            reply = await asyncio.wait_for(pending, timeout)
            if reply is None:
                return None
            message = reply.get("message")
            if type(reply.get("ok")) is not bool or not isinstance(message, str):
                return result(False, "The linked device returned an invalid response.")
            clean = result(reply["ok"], sanitize_untrusted_text(message, max_chars=900))
            if kind == "exec" and isinstance(token := reply.get("confirm_id"), str) and re.fullmatch(r"[A-Za-z0-9_-]{22,64}", token):
                clean["confirm_id"] = token
            if kind == "tasks" and isinstance(tasks := reply.get("tasks"), list):
                clean["tasks"] = tasks
            return clean
        except (ConnectionClosed, TimeoutError):
            return None
        finally:
            channel.pending.pop(op_id, None)

    def queue(self, peer: Peer, actions: tuple[LinkAction, ...], deadline: float, *, op_id: str | None = None) -> dict:
        if not self.receiver.allowed(peer.device_id):
            raise ValueError("Resume Kestrel Link before adding tasks.")
        op_id = op_id or new_id()
        encode_frame("exec", op_id, {"actions": [action.to_dict() for action in actions], "deadline": deadline})
        task = self.store.queue(peer.device_id, actions, deadline, op_id=op_id)
        self._schedule(self._drain_if_connected, peer.device_id)
        return task

    async def _drain_all(self) -> None:
        await asyncio.gather(*(self._drain_if_connected(peer) for peer in tuple(self._channels)))

    async def _drain_if_connected(self, peer_id: str) -> None:
        if channel := self._channels.get(peer_id):
            await self._drain(peer_id, channel)

    async def _drain(self, peer_id: str, channel: Channel) -> None:
        for op_id, deadline, actions in self.store.pending(peer_id):
            if self._channels.get(peer_id) is not channel or self.paused:
                return
            if op_id in channel.pending or not self.store.mark_sent(op_id):
                continue
            response = await self._send(peer_id, "exec", op_id, {
                "actions": [action.to_dict() for action in actions], "deadline": deadline,
            }, 12)
            if response is None:
                return
            if self.store.finish_task(op_id, response) and self._completed:
                await asyncio.to_thread(
                    self._completed, "Linked task completed." if response.get("ok") else "Linked task needs attention.",
                )
