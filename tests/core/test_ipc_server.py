"""Unit tests for AlexaIPCServer."""

import json
from pathlib import Path
import socket
import tempfile
import time

from src.core.ipc_server import AlexaIPCServer


def test_ipc_server_lifecycle_and_broadcast():
    with tempfile.TemporaryDirectory() as tmpdir:
        wake_called = []
        server = AlexaIPCServer(
            base_dir=tmpdir,
            on_wake_requested=lambda: wake_called.append(True),
        )
        server.start()

        try:
            assert server.socket_path.exists()
            assert server.state_file.exists()

            # Verify initial state file
            with open(server.state_file, "r") as f:
                state_data = json.load(f)
                assert state_data["state"] == "IDLE"

            # Connect a test client
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            client.connect(str(server.socket_path))
            client_file = client.makefile("r", encoding="utf-8")

            # First message should be current state
            initial_line = client_file.readline().strip()
            initial_msg = json.loads(initial_line)
            assert initial_msg["state"] == "IDLE"

            # Test broadcasting new state
            server.broadcast("LISTENING", "Listening...")
            time.sleep(0.1)

            # Check state file updated
            with open(server.state_file, "r") as f:
                listening_data = json.load(f)
                assert listening_data["state"] == "LISTENING"
                assert listening_data["text"] == "Listening..."

            # Read broadcasted line from socket
            broadcast_line = client_file.readline().strip()
            broadcast_msg = json.loads(broadcast_line)
            assert broadcast_msg["state"] == "LISTENING"
            assert broadcast_msg["text"] == "Listening..."

            # Test client sending wake command
            client.sendall((json.dumps({"command": "wake"}) + "\n").encode("utf-8"))
            time.sleep(0.2)
            assert len(wake_called) == 1

            client.close()
        finally:
            server.stop()


def test_ipc_tcp_transport_and_token_auth():
    from src.core.ipc_server import connect_ipc_client

    with tempfile.TemporaryDirectory() as tmpdir:
        commands = []
        server = AlexaIPCServer(
            base_dir=tmpdir,
            transport="tcp",
            on_command_requested=lambda text: commands.append(text) or {"status": "ok", "message": f"ran {text}", "intent": "TEST"},
        )
        server.start()
        try:
            assert server.endpoint_file.exists()
            conn = connect_ipc_client(Path(tmpdir), timeout=5.0)
            assert conn is not None
            sock, token = conn
            assert token is not None
            with sock:
                sock_file = sock.makefile("r", encoding="utf-8")
                _ = sock_file.readline()  # initial state
                sock.sendall((json.dumps({"command": "execute", "text": "bad", "token": "wrong"}) + "\n").encode("utf-8"))
                err = json.loads(sock_file.readline())
                assert err["status"] == "error"
                assert commands == []
                sock.sendall((json.dumps({"command": "execute", "text": "what time is it", "token": token}) + "\n").encode("utf-8"))
                ok = json.loads(sock_file.readline())
                assert ok["status"] == "ok"
                assert commands == ["what time is it"]
        finally:
            server.stop()
            assert not server.endpoint_file.exists()
            assert not server.socket_path.exists()


def test_ipc_server_command_execution():
    with tempfile.TemporaryDirectory() as tmpdir:
        executed_cmds = []

        def handle_cmd(text: str):
            executed_cmds.append(text)
            return {"status": "ok", "message": f"Executed: {text}"}

        server = AlexaIPCServer(
            base_dir=tmpdir,
            on_command_requested=handle_cmd,
        )
        server.start()

        try:
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            client.connect(str(server.socket_path))
            client_file = client.makefile("r", encoding="utf-8")

            # Consume initial state message
            initial_line = client_file.readline().strip()
            assert "IDLE" in initial_line

            # Send execute command
            payload = {"command": "execute", "text": "play bohemian rhapsody"}
            client.sendall((json.dumps(payload) + "\n").encode("utf-8"))

            response_line = client_file.readline().strip()
            resp = json.loads(response_line)
            assert resp["status"] == "ok"
            assert resp["message"] == "Executed: play bohemian rhapsody"
            assert executed_cmds == ["play bohemian rhapsody"]

            client.close()
        finally:
            server.stop()


def test_ipc_tcp_transport_and_token_auth():
    from src.core.ipc_server import connect_ipc_client

    with tempfile.TemporaryDirectory() as tmpdir:
        commands = []
        server = AlexaIPCServer(
            base_dir=tmpdir,
            transport="tcp",
            on_command_requested=lambda text: commands.append(text) or {"status": "ok", "message": f"ran {text}", "intent": "TEST"},
        )
        server.start()
        try:
            assert server.endpoint_file.exists()
            conn = connect_ipc_client(Path(tmpdir), timeout=5.0)
            assert conn is not None
            sock, token = conn
            assert token is not None
            with sock:
                sock_file = sock.makefile("r", encoding="utf-8")
                _ = sock_file.readline()  # initial state
                sock.sendall((json.dumps({"command": "execute", "text": "bad", "token": "wrong"}) + "\n").encode("utf-8"))
                err = json.loads(sock_file.readline())
                assert err["status"] == "error"
                assert commands == []
                sock.sendall((json.dumps({"command": "execute", "text": "what time is it", "token": token}) + "\n").encode("utf-8"))
                ok = json.loads(sock_file.readline())
                assert ok["status"] == "ok"
                assert commands == ["what time is it"]
        finally:
            server.stop()
            assert not server.endpoint_file.exists()
