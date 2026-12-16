"""Idle ``busy`` answer for deploy tests.

A gateway that does not answer is busy, so a cutover that must pass the gate
needs one of these on each profile home. When ``busy_flag`` exists, the answer
flips to busy. A fake systemctl creates that file to simulate a turn that
starts between restart stages.
"""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
from pathlib import Path

_IDLE_COUNTS = {"agents": 0, "cron": 0, "api": 0, "deferred": 0, "delegations": 0}


def serve_gateway(home: Path, busy_flag: Path | None = None) -> None:
    home.mkdir(parents=True, exist_ok=True)
    direct = home / "gateway.sock"
    if direct.exists():
        direct.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(direct))
    except OSError:
        server.close()
        short = Path(tempfile.mkdtemp(prefix="hermes-gw-")) / "s"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(short))
        os.chmod(short, 0o600)
        (home / "gateway.sock.path").write_text(str(short), encoding="utf-8")
    else:
        os.chmod(direct, 0o600)
    server.listen(16)
    server.settimeout(0.5)

    def _loop() -> None:
        while True:
            try:
                conn, _addr = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                try:
                    conn.recv(65536)
                except OSError:
                    continue
                busy = busy_flag is not None and busy_flag.is_file()
                body = {
                    "ok": True,
                    "protocol": 1,
                    "result": {
                        "busy": busy,
                        "counts": dict(_IDLE_COUNTS),
                        "desktop_tui": 1 if busy else 0,
                        "desktop_tui_uncovered": 1 if busy else 0,
                    },
                }
                try:
                    conn.sendall((json.dumps(body) + "\n").encode())
                except OSError:
                    continue

    threading.Thread(target=_loop, name="idle-gateway", daemon=True).start()
