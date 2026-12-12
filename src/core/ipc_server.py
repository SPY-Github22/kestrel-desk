"""Real-time IPC Server for Mini Alexa Lockscreen Widget.

Provides a non-blocking UNIX domain socket server and atomic state JSON manager
to stream live states (IDLE, LISTENING, PROCESSING, RESPONDING) to Quickshell
and receive interactive triggers (e.g., click-to-wake).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import select
import socket
import tempfile
import threading
import time
from typing import Callable, List, Optional

logger = logging.getLogger("mini_alexa.ipc")


class AlexaIPCServer:
    """Manages UNIX domain socket broadcasting and atomic state JSON for Quickshell."""

    def __init__(
        self,
        base_dir: Optional[str] = None,
        on_wake_requested: Optional[Callable[[], None]] = None,
        on_command_requested: Optional[Callable[[str], Optional[dict]]] = None,
        on_toggle_enabled: Optional[Callable[[bool], None]] = None,
        initial_enabled: bool = True,
    ) -> None:
        uid = os.getuid()
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        if not os.path.exists(runtime_dir):
            runtime_dir = str(Path.home() / ".local" / "state")

        self.ipc_dir = Path(base_dir) if base_dir else Path(runtime_dir) / "mini-alexa"
        self.ipc_dir.mkdir(parents=True, exist_ok=True)

        self.socket_path = self.ipc_dir / "events.sock"
        self.state_file = self.ipc_dir / "state.json"

        self.on_wake_requested = on_wake_requested
        self.on_command_requested = on_command_requested
        self.on_toggle_enabled = on_toggle_enabled

        self.current_state: str = "IDLE"
        self.current_text: str = ""
        self.enabled: bool = initial_enabled
        self.last_update_time: float = time.time()

        self._clients: List[socket.socket] = []
        self._clients_lock = threading.Lock()

        self._server_sock: Optional[socket.socket] = None
        self._running = False
        self._thread: Optional[threading.Thread] = None

        # Write initial state
        self._write_state_file()

    def start(self) -> None:
        """Start listening on the UNIX domain socket."""
        if self._running:
            return

        # Clean up stale socket file if it exists
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError as exc:
                logger.warning("Could not unlink stale socket %s: %s", self.socket_path, exc)

        self._server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server_sock.bind(str(self.socket_path))
        self._server_sock.listen(8)
        self._server_sock.setblocking(False)

        # Ensure permissions allow current user processes
        try:
            os.chmod(str(self.socket_path), 0o700)
        except OSError:
            pass

        self._running = True
        self._thread = threading.Thread(target=self._run_server, name="AlexaIPCServer", daemon=True)
        self._thread.start()
        logger.info("Alexa IPC Server listening on %s", self.socket_path)

    def stop(self) -> None:
        """Stop server and disconnect clients cleanly."""
        self._running = False

        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None

        with self._clients_lock:
            for client in self._clients:
                try:
                    client.close()
                except OSError:
                    pass
            self._clients.clear()

        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        logger.info("Alexa IPC Server stopped.")

    def broadcast(self, state: str, text: str = "", enabled: Optional[bool] = None) -> None:
        """Update state and broadcast JSON payload to all connected clients."""
        self.current_state = state
        self.current_text = text
        if enabled is not None:
            self.enabled = enabled
        self.last_update_time = time.time()

        payload = {
            "state": self.current_state,
            "text": self.current_text,
            "enabled": self.enabled,
            "timestamp": self.last_update_time,
        }
        raw_data = (json.dumps(payload) + "\n").encode("utf-8")

        # 1. Update persistent atomic state file
        self._write_state_file()

        # 2. Push to all active socket clients
        with self._clients_lock:
            dead_clients = []
            for client in self._clients:
                try:
                    client.sendall(raw_data)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    dead_clients.append(client)

            for client in dead_clients:
                try:
                    client.close()
                except OSError:
                    pass
                if client in self._clients:
                    self._clients.remove(client)

    def _write_state_file(self) -> None:
        """Write state to JSON atomically using a temp file."""
        payload = {
            "state": self.current_state,
            "text": self.current_text,
            "enabled": self.enabled,
            "timestamp": self.last_update_time,
        }
        try:
            # Write to temp file in same directory to ensure atomic os.replace across filesystems
            with tempfile.NamedTemporaryFile("w", dir=str(self.ipc_dir), delete=False) as tf:
                json.dump(payload, tf)
                tf.flush()
                os.fsync(tf.fileno())
                temp_name = tf.name
            os.replace(temp_name, str(self.state_file))
        except Exception as exc:
            logger.debug("Failed to write state file %s: %s", self.state_file, exc)

    def _run_server(self) -> None:
        """Main loop accepting connections and handling client messages."""
        while self._running:
            if not self._server_sock:
                break

            with self._clients_lock:
                readable_sockets = [self._server_sock] + list(self._clients)

            try:
                readable, _, _ = select.select(readable_sockets, [], [], 0.5)
            except (ValueError, OSError):
                # Sockets closed during shutdown
                continue

            for sock in readable:
                if sock is self._server_sock:
                    # New client connection
                    try:
                        client_sock, _ = self._server_sock.accept()
                        client_sock.setblocking(False)
                        with self._clients_lock:
                            self._clients.append(client_sock)

                        # Immediately stream current state as first payload
                        initial_payload = (
                            json.dumps(
                                {
                                    "state": self.current_state,
                                    "text": self.current_text,
                                    "enabled": self.enabled,
                                    "timestamp": self.last_update_time,
                                }
                            )
                            + "\n"
                        ).encode("utf-8")
                        client_sock.sendall(initial_payload)
                    except OSError:
                        pass
                else:
                    # Message from existing client (e.g. click-to-wake)
                    try:
                        data = sock.recv(1024)
                        if not data:
                            # Client closed connection
                            self._remove_client(sock)
                        else:
                            self._handle_client_message(data, sock)
                    except (ConnectionResetError, OSError):
                        self._remove_client(sock)

    def _remove_client(self, client_sock: socket.socket) -> None:
        """Safely close and remove a disconnected client socket."""
        with self._clients_lock:
            if client_sock in self._clients:
                self._clients.remove(client_sock)
        try:
            client_sock.close()
        except OSError:
            pass

    def _handle_client_message(self, raw_bytes: bytes, client_sock: Optional[socket.socket] = None) -> None:
        """Handle incoming command payload from client."""
        try:
            for line in raw_bytes.decode("utf-8").strip().splitlines():
                if not line.strip():
                    continue
                cmd = json.loads(line)
                action = cmd.get("command")
                if action == "wake":
                    logger.info("Wake trigger received from client.")
                    if self.on_wake_requested:
                        self.on_wake_requested()
                    if client_sock:
                        try:
                            client_sock.sendall((json.dumps({"status": "ok", "message": "Wake triggered"}) + "\n").encode("utf-8"))
                        except OSError:
                            pass
                elif action in ("toggle", "toggle_enabled"):
                    new_state = not self.enabled
                    if "value" in cmd and isinstance(cmd["value"], bool):
                        new_state = cmd["value"]
                    logger.info("Toggle enabled received from client: new_state=%s", new_state)
                    self.enabled = new_state
                    if self.on_toggle_enabled:
                        self.on_toggle_enabled(new_state)
                    self.broadcast(self.current_state, self.current_text, enabled=new_state)
                    if client_sock:
                        try:
                            client_sock.sendall((json.dumps({"status": "ok", "enabled": new_state}) + "\n").encode("utf-8"))
                        except OSError:
                            pass
                elif action in ("execute", "command"):
                    text = cmd.get("text", "").strip()
                    logger.info("Command execution received from client: '%s'", text)
                    result = None
                    if self.on_command_requested:
                        result = self.on_command_requested(text)
                    if client_sock:
                        res_payload = result if isinstance(result, dict) else {
                            "status": "ok" if result is not False else "error",
                            "message": str(result or "Command executed"),
                        }
                        try:
                            client_sock.sendall((json.dumps(res_payload) + "\n").encode("utf-8"))
                        except OSError:
                            pass
                elif action == "status":
                    if client_sock:
                        status_payload = {
                            "status": "ok",
                            "state": self.current_state,
                            "text": self.current_text,
                            "enabled": self.enabled,
                            "timestamp": self.last_update_time,
                        }
                        try:
                            client_sock.sendall((json.dumps(status_payload) + "\n").encode("utf-8"))
                        except OSError:
                            pass
        except Exception as exc:
            logger.debug("Failed parsing client IPC message: %s", exc)
