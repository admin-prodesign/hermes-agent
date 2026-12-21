"""Derive the current Linux user's session D-Bus address for cookie decryption and scoped spawns."""
from __future__ import annotations

import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path


def _linux_uid() -> int | None:
    if sys.platform != "linux":
        return None
    getuid = getattr(os, "getuid", None)
    return getuid() if callable(getuid) else None


def _user_bus_socket_path() -> Path | None:
    uid = _linux_uid()
    if uid is None:
        return None
    return Path(f"/run/user/{uid}/bus")


def _user_bus_socket_ready(bus_path: Path | None = None) -> bool:
    uid = _linux_uid()
    if uid is None:
        return False
    path = bus_path if bus_path is not None else _user_bus_socket_path()
    if path is None:
        return False
    try:
        metadata = path.lstat()
    except OSError:
        return False
    return stat.S_ISSOCK(metadata.st_mode) and metadata.st_uid == uid


def current_user_dbus_session_bus_address() -> str | None:
    """``unix:path=/run/user/<uid>/bus`` when that socket exists and is owned by this process."""
    path = _user_bus_socket_path()
    if path is None or not _user_bus_socket_ready():
        return None
    return f"unix:path={path}"


def ensure_user_dbus_session_in_environ() -> None:
    """If the session bus address is unset, attach this user's ``/run/user/<uid>/bus`` socket."""
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return
    uid = _linux_uid()
    address = current_user_dbus_session_bus_address()
    if uid is None or address is None:
        return
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = address
    if not os.environ.get("XDG_RUNTIME_DIR"):
        os.environ["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"


def mcp_safe_dbus_session_bus_address() -> str | None:
    """Bus address safe to pass into MCP stdio children: only the canonical user socket path."""
    uid = _linux_uid()
    if uid is None:
        return None
    expected = f"unix:path=/run/user/{uid}/bus"
    current = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if current is not None and current != expected:
        return None
    if not _user_bus_socket_ready():
        return None
    return expected


def mcp_safe_dbus_session_env(existing_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return canonical D-Bus / XDG_RUNTIME_DIR entries safe for MCP stdio children."""
    uid = _linux_uid()
    dbus_address = mcp_safe_dbus_session_bus_address()
    if uid is None or dbus_address is None:
        return {}
    result = {"DBUS_SESSION_BUS_ADDRESS": dbus_address}
    if not (existing_env or {}).get("XDG_RUNTIME_DIR"):
        result["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"
    return result
