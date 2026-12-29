"""Per-employee, per-session artifact roots and scoped preview/download routes."""

from __future__ import annotations

import mimetypes
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, unquote

from gateway.platforms.api_server_portal_identity import (
    current_caller,
    deny_foreign_session,
    identity_required,
    session_visible_to_caller,
)

_PREVIEW_KIND = {
    ".md": "markdown", ".markdown": "markdown",
    ".html": "html", ".htm": "html",
    ".pdf": "pdf",
    ".csv": "table", ".tsv": "table",
    ".txt": "text", ".json": "text", ".yaml": "text", ".yml": "text", ".log": "text",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image", ".webp": "image",
    ".bmp": "image", ".svg": "image",
}
_MAX_LISTED_ARTIFACTS = 200
_MAX_ARTIFACT_BYTES = 32 * 1024 * 1024
_SAFE_MIME = {
    "markdown": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "pdf": "application/pdf",
    "table": "text/csv; charset=utf-8",
    "text": "text/plain; charset=utf-8",
    "binary": "application/octet-stream",
}


def _safe_segment(value: str) -> str:
    text = str(value or "").strip()
    if (not text or text in {".", ".."} or "/" in text or "\\" in text or ".." in text
            or any(ch.isspace() or ord(ch) < 32 for ch in text)):
        raise ValueError("unsafe path segment")
    return text


def _reject_symlink_root(path: Path) -> None:
    cursor = path
    for _ in range(4):
        if cursor.is_symlink():
            raise ValueError("artifact root is a symlink")
        if cursor.parent == cursor:
            break
        cursor = cursor.parent


def portal_artifacts_root() -> Path:
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home()) / "artifacts" / "portal-sessions"


def session_artifact_root(employee_id: str, session_id: str) -> Path:
    root = portal_artifacts_root() / _safe_segment(employee_id) / _safe_segment(session_id)
    _reject_symlink_root(root)
    if root.exists() and not root.resolve().is_relative_to(portal_artifacts_root().resolve()):
        raise ValueError("artifact root escaped profile artifacts directory")
    if not root.exists():
        parent = root.parent
        if parent.exists() and not parent.resolve().is_relative_to(portal_artifacts_root().resolve()):
            raise ValueError("artifact root escaped profile artifacts directory")
    return root


def ensure_session_artifact_root(employee_id: str, session_id: str) -> Path:
    root = session_artifact_root(employee_id, session_id)
    root.mkdir(parents=True, exist_ok=True)
    _reject_symlink_root(root)
    resolved = root.resolve()
    if not resolved.is_relative_to(portal_artifacts_root().resolve()):
        raise ValueError("artifact root escaped profile artifacts directory")
    return resolved


def artifact_root_for_session(adapter: Any, employee_id: str, session_id: str) -> Path:
    from gateway.platforms.api_server_portal_identity import artifact_session_id_for
    store = adapter._ensure_store()
    session = store.sessions.get(session_id) if store is not None else None
    row = None if session is None else {"model_config": dict(session.model_config or {})}
    artifact_id = artifact_session_id_for(row, session_id)
    return ensure_session_artifact_root(employee_id, artifact_id)


def artifact_turn_instruction(root: Path) -> str:
    return (
        "[PD One portal session artifacts]\n"
        "Create, read, list, and edit this session's files only with "
        "portal_artifact_write, portal_artifact_read, portal_artifact_list, and "
        "portal_artifact_edit. Those tools stay inside this session's artifact "
        f"directory: {root}\n"
        "Do not use terminal, file, or code tools, and do not write outside that directory."
    )


def preview_kind_for(path: Path) -> str:
    return _PREVIEW_KIND.get(path.suffix.lower(), "binary")


def mime_type_for(path: Path, kind: str) -> str:
    if kind == "table" and path.suffix.lower() == ".tsv":
        return "text/tab-separated-values; charset=utf-8"
    if kind == "image":
        guessed, _ = mimetypes.guess_type(path.name)
        return guessed if guessed and guessed.startswith("image/") else "application/octet-stream"
    return _SAFE_MIME.get(kind, "application/octet-stream")


def contained_file(root: Path, rel_path: str) -> Path:
    raw = unquote(str(rel_path or "")).replace("\\", "/")
    parts = Path(raw).parts
    if (not raw or raw.startswith("/") or raw.startswith("~")
            or any(part in {"", ".", ".."} or "/" in part or "\\" in part for part in parts)):
        raise ValueError("invalid artifact path")
    candidate = root.joinpath(*parts)
    root_resolved = root.resolve()
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError("artifact path escaped session root")
    if not resolved.is_file():
        raise FileNotFoundError(raw)
    return resolved


def describe_artifact(session_id: str, root: Path, path: Path) -> dict[str, Any]:
    rel = path.resolve().relative_to(root.resolve()).as_posix()
    kind = preview_kind_for(path)
    stat = path.stat()
    return {
        "rel_path": rel,
        "name": path.name,
        "mime_type": mime_type_for(path, kind),
        "size_bytes": int(stat.st_size),
        "preview_kind": kind,
        "download_url": f"/api/sessions/{quote(session_id, safe='')}/artifacts/{quote(rel, safe='/')}",
        "updated_at": datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat().replace("+00:00", "Z"),
    }


def list_session_artifacts(employee_id: str, session_id: str) -> list[dict[str, Any]]:
    root = session_artifact_root(employee_id, session_id)
    if root.is_symlink() or root.parent.is_symlink() or not root.is_dir():
        return []
    descriptors: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() and not path.is_symlink():
            continue
        try:
            contained = contained_file(root, path.relative_to(root).as_posix())
        except (ValueError, FileNotFoundError, OSError):
            continue
        descriptors.append(describe_artifact(session_id, root, contained))
        if len(descriptors) >= _MAX_LISTED_ARTIFACTS:
            break
    return descriptors


def snapshot_artifacts(employee_id: str, session_id: str) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    root = session_artifact_root(employee_id, session_id)
    if root.is_symlink() or root.parent.is_symlink() or not root.is_dir():
        return snap
    for path in root.rglob("*"):
        try:
            contained = contained_file(root, path.relative_to(root).as_posix())
            stat = contained.stat()
        except (ValueError, FileNotFoundError, OSError):
            continue
        snap[contained.relative_to(root.resolve()).as_posix()] = (int(stat.st_size), int(stat.st_mtime_ns))
    return snap


def changed_artifacts(
    employee_id: str, session_id: str, before: dict[str, tuple[int, int]],
) -> list[dict[str, Any]]:
    after = snapshot_artifacts(employee_id, session_id)
    listed = {item["rel_path"]: item for item in list_session_artifacts(employee_id, session_id)}
    return [listed[rel] for rel, stamp in after.items() if before.get(rel) != stamp and rel in listed]


def stream_artifact_snapshot(adapter: Any, session_id: str) -> Optional[dict[str, tuple[int, int]]]:
    caller = current_caller()
    if not identity_required(adapter) or caller is None:
        return None
    root = artifact_root_for_session(adapter, caller.employee_id, session_id)
    return snapshot_artifacts(caller.employee_id, root.name)


def stream_artifact_changes(
    adapter: Any, session_id: str, before: Optional[dict[str, tuple[int, int]]],
) -> list[dict[str, Any]]:
    caller = current_caller()
    if before is None or caller is None:
        return []
    root = artifact_root_for_session(adapter, caller.employee_id, session_id)
    return changed_artifacts(caller.employee_id, root.name, before)


def http_routes(adapter: Any) -> list[tuple]:
    return [
        ("GET", "/api/sessions/{session_id}/artifacts", adapter._handle_list_session_artifacts),
        ("GET", "/api/sessions/{session_id}/artifacts/{artifact_path:.*}", adapter._handle_get_session_artifact),
    ]


async def _owned_session_or_error(adapter: Any, session_id: str):
    session, err = await adapter._get_existing_session_or_404(session_id)
    if err is not None:
        return None, err
    if not session_visible_to_caller(adapter, session):
        return None, deny_foreign_session(adapter, session_id)
    return session, None


async def handle_list_session_artifacts(adapter: Any, request: Any):
    from aiohttp import web
    from gateway.platforms.api_server import _error_response
    if not identity_required(adapter):
        return _error_response("Not found", 404, code="not_found")
    session_id = request.match_info["session_id"]
    session, err = await _owned_session_or_error(adapter, session_id)
    if err is not None:
        return err
    caller = current_caller()
    if caller is None or session is None:
        return deny_foreign_session(adapter, session_id)
    from gateway.platforms.api_server_portal_identity import artifact_session_id_for
    artifact_id = artifact_session_id_for(session, session_id)
    try:
        data = list_session_artifacts(caller.employee_id, artifact_id)
    except (ValueError, OSError):
        return _error_response("Artifact not found", 404, code="artifact_not_found")
    return web.json_response({"object": "list", "session_id": session_id, "data": data})


async def handle_get_session_artifact(adapter: Any, request: Any):
    from aiohttp import web
    from gateway.platforms.api_server import _error_response
    if not identity_required(adapter):
        return _error_response("Not found", 404, code="not_found")
    session_id = request.match_info["session_id"]
    session, err = await _owned_session_or_error(adapter, session_id)
    if err is not None:
        return err
    caller = current_caller()
    if caller is None or session is None:
        return deny_foreign_session(adapter, session_id)
    from gateway.platforms.api_server_portal_identity import artifact_session_id_for
    artifact_id = artifact_session_id_for(session, session_id)
    try:
        root = session_artifact_root(caller.employee_id, artifact_id)
        path = contained_file(root, request.match_info.get("artifact_path", ""))
        if path.stat().st_size > _MAX_ARTIFACT_BYTES:
            return _error_response("Artifact not found", 404, code="artifact_not_found")
    except (FileNotFoundError, ValueError, OSError):
        return _error_response("Artifact not found", 404, code="artifact_not_found")
    kind = preview_kind_for(path)
    headers = {
        "Content-Type": mime_type_for(path, kind),
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": _content_disposition(path.name),
        "Cache-Control": "private, no-store",
    }
    if kind == "html" or path.suffix.lower() == ".svg":
        headers["Content-Security-Policy"] = "sandbox"
    return web.FileResponse(path, headers=headers)


def _content_disposition(filename: str) -> str:
    fallback = "".join(ch if 32 <= ord(ch) < 127 and ch not in {'"', "\\"} else "_" for ch in filename) or "download"
    return f"inline; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"
