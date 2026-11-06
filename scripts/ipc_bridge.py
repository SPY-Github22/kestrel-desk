#!/usr/bin/env python3
"""Streaming IPC Bridge between Mini Alexa IPC socket and Quickshell QML Process."""

import json
import os
from pathlib import Path
import select
import socket
import sys
import time

UID = os.getuid()
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{UID}")
IPC_DIR = Path(RUNTIME_DIR) / "mini-alexa"
SOCK_PATH = IPC_DIR / "events.sock"
STATE_FILE = IPC_DIR / "state.json"

def main():
    # If state.json exists, immediately output current state before connecting
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    print(content, flush=True)
        except Exception:
            pass

    # Ensure stdin is unbuffered
    sock = None
    while True:
        try:
            if not sock:
                if SOCK_PATH.exists():
                    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    sock.connect(str(SOCK_PATH))
                else:
                    time.sleep(0.5)
                    continue

            # Poll for incoming socket events or stdin input from QML
            readable, _, _ = select.select([sock, sys.stdin], [], [], 0.5)
            for r in readable:
                if r is sock:
                    line = sock.recv(4096)
                    if not line:
                        # Server disconnected
                        sock.close()
                        sock = None
                        break
                    for msg in line.decode("utf-8").splitlines():
                        if msg.strip():
                            print(msg.strip(), flush=True)
                elif r is sys.stdin:
                    cmd_line = sys.stdin.readline()
                    if not cmd_line:
                        break
                    if sock:
                        sock.sendall(cmd_line.encode("utf-8"))
        except (ConnectionRefusedError, FileNotFoundError, OSError):
            if sock:
                try:
                    sock.close()
                except OSError:
                    pass
                sock = None
            time.sleep(1.0)
        except KeyboardInterrupt:
            break

if __name__ == "__main__":
    main()
