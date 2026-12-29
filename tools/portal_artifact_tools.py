"""Create, read, list, and edit files only inside the current portal session artifact root."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from gateway.platforms.api_server_artifacts import ensure_session_artifact_root
from gateway.platforms.api_server_portal_identity import artifact_session_id_for, current_caller
from gateway.portal_turn_scope import (
    PortalScopeMissing, active_portal_scope, current_portal_turn_scope)
from gateway.session_context import get_session_env
from persistence_assembly import open_persistence, profile_scope
from tools.registry import registry

__all__ = [
    "current_portal_turn_scope",
    "portal_artifact_edit",
    "portal_artifact_list",
    "portal_artifact_read",
    "portal_artifact_tools_available",
    "portal_artifact_write",
]

_ALLOWED_SUFFIXES = frozenset({".md", ".html", ".csv", ".json", ".txt"})
_MAX_FILE_BYTES = 256 * 1024
_MAX_FILES = 32
_MAX_EDIT_CHARS = 64 * 1024


def _error(message: str) -> str:
    return json.dumps({"success": False, "error": message}, ensure_ascii=False)


def _ok(payload: dict[str, Any]) -> str:
    payload = {"success": True, **payload}
    return json.dumps(payload, ensure_ascii=False)


def portal_artifact_tools_available() -> bool:
    """Toolset selection, not this check, keeps these tools off Mattermost turns."""
    return True


def _session_root() -> Path:
    try:
        scope = active_portal_scope()
    except PortalScopeMissing as exc:
        raise ValueError("portal artifact root is unavailable") from exc
    if scope is not None:
        return scope.artifact_root
    caller = current_caller()
    session_id = str(get_session_env("HERMES_SESSION_ID", "") or "").strip()
    if caller is None or not session_id:
        raise ValueError("portal artifact root is unavailable")
    return ensure_session_artifact_root(caller.employee_id, _artifact_session_id(session_id))


def _artifact_session_id(session_id: str) -> str:
    store = open_persistence(profile_scope())
    try:
        row = store.sessions.get(session_id)
    finally:
        store.close()
    if row is None:
        return session_id
    return artifact_session_id_for({"model_config": dict(row.model_config or {})}, session_id)


def _contained(root: Path, rel_path: str) -> Path:
    raw = str(rel_path or "").replace("\\", "/")
    parts = Path(raw).parts
    if (not raw or raw.startswith("/") or raw.startswith("~")
            or any(part in {"", ".", ".."} or "/" in part or "\\" in part for part in parts)):
        raise ValueError("invalid artifact path")
    path = root.joinpath(*parts)
    if path.suffix.lower() not in _ALLOWED_SUFFIXES:
        raise ValueError("artifact extension is not allowed")
    cursor = path
    resolved_root = root.resolve()
    for _ in range(8):
        if cursor.exists() and cursor.is_symlink():
            raise ValueError("artifact path is a symlink")
        if cursor == root or cursor.parent == cursor:
            break
        cursor = cursor.parent
    if path.exists():
        if not path.resolve().is_relative_to(resolved_root):
            raise ValueError("artifact path escaped the session root")
    elif path.parent.exists() and not path.parent.resolve().is_relative_to(resolved_root):
        raise ValueError("artifact path escaped the session root")
    return path


def _file_count(root: Path) -> int:
    count = 0
    for path in root.rglob("*"):
        if path.is_symlink():
            continue
        if path.is_file():
            count += 1
    return count


def portal_artifact_list() -> str:
    try:
        root = _session_root()
    except ValueError as exc:
        return _error(str(exc))
    files = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() not in _ALLOWED_SUFFIXES:
            continue
        files.append({
            "path": str(path.relative_to(root)),
            "size_bytes": path.stat().st_size,
        })
    return _ok({"files": files})


def portal_artifact_read(path: str) -> str:
    try:
        root = _session_root()
        target = _contained(root, path)
        if not target.is_file() or target.is_symlink():
            return _error("artifact not found")
        data = target.read_bytes()
    except (OSError, ValueError) as exc:
        return _error(str(exc))
    if len(data) > _MAX_FILE_BYTES:
        return _error("artifact is larger than the portal read limit")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return _error("artifact is not utf-8 text")
    return _ok({"path": path, "content": text})


def portal_artifact_write(path: str, content: str) -> str:
    if not isinstance(content, str):
        return _error("content must be text")
    encoded = content.encode("utf-8")
    if len(encoded) > _MAX_FILE_BYTES:
        return _error("artifact is larger than the portal write limit")
    try:
        root = _session_root()
        target = _contained(root, path)
        if not target.exists() and _file_count(root) >= _MAX_FILES:
            return _error("portal artifact count limit reached")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.parent.is_symlink() or not target.parent.resolve().is_relative_to(root.resolve()):
            return _error("artifact path escaped the session root")
        target.write_bytes(encoded)
    except (OSError, ValueError) as exc:
        return _error(str(exc))
    return _ok({"path": path, "size_bytes": len(encoded)})


def portal_artifact_edit(path: str, old: str, new: str) -> str:
    if not isinstance(old, str) or not isinstance(new, str) or not old:
        return _error("old and new must be text, and old must be nonempty")
    if len(new) > _MAX_EDIT_CHARS:
        return _error("replacement is larger than the portal edit limit")
    current = portal_artifact_read(path)
    payload = json.loads(current)
    if not payload.get("success"):
        return current
    text = str(payload.get("content") or "")
    if text.count(old) != 1:
        return _error("old text must match exactly once")
    return portal_artifact_write(path, text.replace(old, new, 1))


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required},
    }


registry.register(
    name="portal_artifact_list", toolset="portal_artifacts",
    schema=_schema("portal_artifact_list", "List files in this portal session's artifact directory.", {}, []),
    handler=lambda args, **kw: portal_artifact_list(),
    check_fn=portal_artifact_tools_available,
)
registry.register(
    name="portal_artifact_read", toolset="portal_artifacts",
    schema=_schema(
        "portal_artifact_read",
        "Read one text artifact from this portal session's artifact directory.",
        {"path": {"type": "string", "description": "Relative path inside the session artifact directory."}},
        ["path"],
    ),
    handler=lambda args, **kw: portal_artifact_read(str(args.get("path") or "")),
    check_fn=portal_artifact_tools_available,
)
registry.register(
    name="portal_artifact_write", toolset="portal_artifacts",
    schema=_schema(
        "portal_artifact_write",
        "Create or replace one text artifact in this portal session's artifact directory.",
        {
            "path": {"type": "string", "description": "Relative path inside the session artifact directory."},
            "content": {"type": "string", "description": "Full file contents."},
        },
        ["path", "content"],
    ),
    handler=lambda args, **kw: portal_artifact_write(str(args.get("path") or ""), args.get("content", "")),
    check_fn=portal_artifact_tools_available,
)
registry.register(
    name="portal_artifact_edit", toolset="portal_artifacts",
    schema=_schema(
        "portal_artifact_edit",
        "Replace one exact text span in a portal session artifact.",
        {
            "path": {"type": "string"},
            "old": {"type": "string"},
            "new": {"type": "string"},
        },
        ["path", "old", "new"],
    ),
    handler=lambda args, **kw: portal_artifact_edit(
        str(args.get("path") or ""), args.get("old", ""), args.get("new", "")),
    check_fn=portal_artifact_tools_available,
)
