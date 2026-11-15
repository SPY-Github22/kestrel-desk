#!/usr/bin/env python3
"""Send an enable/disable toggle trigger to the running Mini Alexa IPC socket."""

import json
import os
from pathlib import Path
import socket
import sys

def main():
    uid = os.getuid()
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    sock_path = Path(runtime_dir) / "mini-alexa" / "events.sock"

    if not sock_path.exists():
        sys.exit(1)

    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(1.0)
        s.connect(str(sock_path))
        s.sendall((json.dumps({"command": "toggle_enabled"}) + "\n").encode("utf-8"))
        res = s.recv(1024)
        s.close()
        if res:
            print(res.decode("utf-8").strip())
    except Exception as exc:
        sys.exit(1)

if __name__ == "__main__":
    main()
