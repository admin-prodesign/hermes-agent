"""File confinement for a non-admin parity portal turn.

Reads and writes stay in the session artifact root and the session scratch
directory. Shared roots are read-only. Symlinks are resolved before the check.
Admins are not confined here; portal session isolation still hides another
employee's artifact tree.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from agent.skill_utils import get_all_skills_dirs
from gateway.portal_dm_parity import local_path_mcp_tool, sender_is_admin, shared_read_roots
from gateway.portal_turn_scope import current_portal_turn_scope

_PATH_KEYS = frozenset({
    "path", "file_path", "filepath", "filename", "target", "destination",
    "src", "dst", "source", "output", "output_path", "image_path", "image_url",
    "file", "input", "input_path", "output_file", "workbook", "docx", "pptx",
    "xlsx", "step", "source_path", "local_path",
})
_WRITE_TOOLS = frozenset({
    "write_file", "patch", "skill_manage",
})
_FILE_TOOLS = frozenset({
    "read_file", "write_file", "patch", "search_files", "vision_analyze",
    "video_analyze", "image_generate", "text_to_speech",
})


def confine_tool_call(tool_name: str, args: Any) -> Optional[str]:
    """Return a refusal when a non-admin parity call leaves the allowed roots."""
    scope = current_portal_turn_scope()
    if scope is None or not scope.parity:
        return None
    if sender_is_admin(scope.mattermost_user_id):
        return _admin_isolation_refusal(tool_name, args, scope)
    name = str(tool_name or "").strip()
    payload = args if isinstance(args, dict) else {}
    if name in {"browser_exec", "browser_cdp"} or name.startswith("browser_"):
        blocked = _browser_refusal(payload)
        if blocked:
            return blocked
    paths = _paths_in(payload)
    bare = name.split(".")[-1].split("__")[-1]
    if name.startswith("mcp__") or bare.startswith("pd_one_"):
        if local_path_mcp_tool(bare) and not paths:
            return "path is not available on this portal turn"
    if name.startswith("mcp__") and not paths:
        return None
    if name not in _FILE_TOOLS and not name.startswith("mcp__") and not paths:
        return None
    write = name in _WRITE_TOOLS
    for raw in paths:
        refusal = path_refusal(raw, write=write, scope=scope)
        if refusal:
            return refusal
    return None


def path_refusal(raw: str, *, write: bool, scope: Any) -> Optional[str]:
    """Refusal for one path, or ``None`` when the resolved path is allowed."""
    text = str(raw or "").strip()
    if not text or text.startswith(("http://", "https://", "data:")):
        if text.lower().startswith("file://"):
            text = text[7:]
        else:
            return None
    if text.lower().startswith("file://"):
        text = text[7:]
    try:
        resolved = Path(text).expanduser().resolve()
    except (OSError, RuntimeError):
        return "path is not available on this portal turn"
    if _sensitive(resolved) or _finance(resolved):
        return "path is not available on this portal turn"
    roots = _allowed_roots(scope, write=write)
    if any(_inside(resolved, root) for root in roots):
        if write and _inside_shared(resolved, scope):
            return "shared roots are read-only on this portal turn"
        return None
    if not write and _skill_read(resolved):
        return None
    return "path is not available on this portal turn"


def media_path_allowed(path: str) -> bool:
    """True when a ``MEDIA:`` path may be delivered on this turn."""
    scope = current_portal_turn_scope()
    if scope is None or not scope.parity:
        return True
    return path_refusal(path, write=False, scope=scope) is None


def _admin_isolation_refusal(tool_name: str, args: Any, scope: Any) -> Optional[str]:
    """Admins still cannot open another session, secrets, state, or host config."""
    del tool_name
    payload = args if isinstance(args, dict) else {}
    artifact_parent = Path(scope.artifact_root).resolve().parent.parent
    scratch_parent = Path(scope.scratch_root).resolve().parent.parent
    own = {Path(scope.artifact_root).resolve(), Path(scope.scratch_root).resolve()}
    for raw in _paths_in(payload):
        try:
            resolved = Path(str(raw)).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if _sensitive(resolved) or _finance(resolved):
            return "path is not available on this portal turn"
        for parent in (artifact_parent, scratch_parent):
            if _inside(resolved, parent) and not any(_inside(resolved, root) for root in own):
                return "path is not available on this portal turn"
    return None


def _allowed_roots(scope: Any, *, write: bool) -> list[Path]:
    roots = [Path(scope.artifact_root).resolve(), Path(scope.scratch_root).resolve()]
    if not write:
        for root in shared_read_roots():
            try:
                roots.append(root.resolve())
            except OSError:
                continue
    return roots


def _inside_shared(path: Path, scope: Any) -> bool:
    if _inside(path, Path(scope.artifact_root).resolve()) or _inside(path, Path(scope.scratch_root).resolve()):
        return False
    for root in shared_read_roots():
        try:
            if _inside(path, root.resolve()):
                return True
        except OSError:
            continue
    return False


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _sensitive(path: Path) -> bool:
    name = path.name.lower()
    if name in {".env", "config.yaml", "state.db", "auth.json"}:
        return True
    parts = {part.lower() for part in path.parts}
    return bool(parts & {".env", "secrets", "credentials"})


def _finance(path: Path) -> bool:
    return "workspace-finance" in {part.lower() for part in path.parts}


def _skill_read(path: Path) -> bool:
    try:
        roots = get_all_skills_dirs()
    except (OSError, RuntimeError, TypeError, ValueError):
        return False
    for root in roots:
        try:
            if _inside(path, Path(root).resolve()):
                return True
        except OSError:
            continue
    return False


def _paths_in(payload: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key, value in payload.items():
        if key in _PATH_KEYS and isinstance(value, str) and value.strip():
            found.append(value.strip())
        elif isinstance(value, dict):
            found.extend(_paths_in(value))
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    found.extend(_paths_in(item))
                elif isinstance(item, str) and _looks_like_path(item):
                    found.append(item)
    return found


def _looks_like_path(value: str) -> bool:
    text = value.strip()
    return text.startswith(("/", "~", "file://")) or (os.sep in text and " " not in text)


def _browser_refusal(payload: dict[str, Any]) -> Optional[str]:
    blob = " ".join(str(value) for value in payload.values() if isinstance(value, str))
    for token in blob.replace("'", " ").replace('"', " ").split():
        lowered = token.lower()
        if lowered.startswith("file:"):
            return "file URLs are not available on this portal turn"
        if lowered.startswith(("http://", "https://")):
            host = (urlparse(token).hostname or "").lower()
            if _private_host(host):
                return "private URLs are not available on this portal turn"
    return None


def _private_host(host: str) -> bool:
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(address.is_private or address.is_loopback or address.is_link_local)
