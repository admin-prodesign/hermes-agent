"""File and URL confinement for a non-admin parity portal turn.

Path parameters come from the tool classification, then from the schema.
An omitted path is left alone unless the tool's own default searches or writes
outside the session roots. Relative paths resolve in the artifact root. Every
list element is checked. A supplied path must also sit under a root that tool
accepts. URLs must be http or https to a public address after resolution.
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.error
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from agent.skill_utils import get_all_skills_dirs
from hermes_constants import get_hermes_home
from gateway.portal_dm_parity import sender_is_admin, shared_read_roots
from gateway.portal_turn_scope import PortalScopeMissing, active_portal_scope
from tools.pd_one_safe_ops_class import (
    BUILTIN_NON_PATHS, BUILTIN_PATHS, CONFINED_PATHS, OMITTED_PATH_DEFAULTS,
    bare_tool_name, mcp_server_name, safe_ops_class, tool_path_roots)
from tools.portal_mcp_identity import schema_properties

_WRITE_TOOLS = frozenset({"write_file", "patch", "skill_manage"})
_LIST_PATH_KEYS = frozenset({"input_paths", "paths", "inputs", "channel_ids"})
_PATH_NAME_HINTS = ("path", "file", "dir", "root", "spec", "fixture", "receipt")
_URL_KEYS = frozenset({"url", "urls", "image_url", "video_url", "href"})


def confine_tool_call(tool_name: str, args: Any, schema: Any = None, agent: Any = None) -> Optional[str]:
    """Rewrite confined paths in *args* and return a refusal, or ``None``."""
    try:
        scope = active_portal_scope(agent)
    except PortalScopeMissing:
        return "portal turn scope is not available"
    if scope is None or not scope.parity:
        return None
    payload = args if isinstance(args, dict) else {}
    name = str(tool_name or "").strip()
    if sender_is_admin(scope.mattermost_user_id):
        return _admin_isolation_refusal(payload, scope, name, schema)
    url_refusal = _urls_refusal(name, payload)
    if url_refusal:
        return url_refusal
    pattern_refusal = _shared_pattern_refusal(name, payload)
    if pattern_refusal:
        return pattern_refusal
    keys = _path_keys(name, schema, payload)
    if not keys:
        return None
    write = name in _WRITE_TOOLS or bare_tool_name(name) in _WRITE_TOOLS
    bare = bare_tool_name(name)
    for key in keys:
        if key not in payload or payload.get(key) in (None, "", []):
            supplied = _omitted_default(name, bare, key, scope)
            if supplied is None:
                continue
            payload[key] = supplied
        refusal = _rewrite_value(
            payload, key, write=write or _write_key(key), scope=scope, tool=bare)
        if refusal:
            return refusal
    return None


def _omitted_default(name: str, bare: str, key: str, scope: Any) -> Any:
    kind = OMITTED_PATH_DEFAULTS.get((name, key)) or OMITTED_PATH_DEFAULTS.get((bare, key))
    if kind is None:
        return None
    root = str(Path(scope.artifact_root).resolve())
    if kind == "artifact_dir_list":
        return [root]
    return root


def path_refusal(raw: str, *, write: bool, scope: Any) -> Optional[str]:
    """Refusal for one path, or ``None`` when the resolved path is allowed."""
    resolved, refusal = _resolve_allowed(raw, write=write, scope=scope)
    del resolved
    return refusal


def media_path_allowed(path: str) -> bool:
    """True when a ``MEDIA:`` path may be delivered on this turn."""
    try:
        scope = active_portal_scope()
    except PortalScopeMissing:
        return False
    if scope is None or not scope.parity:
        return True
    return path_refusal(path, write=False, scope=scope) is None


def public_url_refusal(url: str) -> Optional[str]:
    """Refuse a URL that is not http(s) to a public address, including redirects."""
    current = str(url or "").strip()
    seen: set[str] = set()
    for _ in range(5):
        if not current or current in seen:
            return "URL is not available on this portal turn"
        seen.add(current)
        parsed = urlparse(current)
        scheme = (parsed.scheme or "").lower()
        if scheme == "file":
            return "file URLs are not available on this portal turn"
        if scheme not in {"http", "https"}:
            return "URL is not available on this portal turn"
        host = parsed.hostname or ""
        if not host or not _host_is_public(host):
            return "private URLs are not available on this portal turn"
        nxt = _redirect_target(current)
        if not nxt:
            return None
        current = nxt
    return "URL redirect chain is not available on this portal turn"


def _path_keys(name: str, schema: Any, payload: dict[str, Any]) -> tuple[str, ...]:
    bare = bare_tool_name(name)
    declared = schema_properties(schema)
    if bare in CONFINED_PATHS:
        keys = CONFINED_PATHS[bare]
    elif name in BUILTIN_PATHS or bare in BUILTIN_PATHS:
        keys = BUILTIN_PATHS.get(name) or BUILTIN_PATHS[bare]
    else:
        keys = ()
    skipped = set(BUILTIN_NON_PATHS.get(name) or BUILTIN_NON_PATHS.get(bare) or ())
    if keys:
        selected = list(keys if not declared else tuple(
            key for key in keys if key in declared or key in payload))
    elif mcp_server_name(name) == "pdone_safe_ops" and safe_ops_class(bare) == "open":
        return ()
    else:
        selected = []
    for key in list(payload) + list(declared):
        text = str(key)
        if text in selected or text in skipped or text.lower() in _URL_KEYS:
            continue
        if any(hint in text.lower() for hint in _PATH_NAME_HINTS):
            selected.append(text)
    return tuple(selected)


def _write_key(key: str) -> bool:
    lowered = key.lower()
    return lowered.startswith("output") or lowered in {"output_path", "output_dir", "artifacts_dir", "destination"}


def _rewrite_value(
    payload: dict[str, Any], key: str, *, write: bool, scope: Any, tool: str,
) -> Optional[str]:
    value = payload.get(key)
    if isinstance(value, list):
        rewritten = []
        for item in value:
            if isinstance(item, list):
                nested = []
                for part in item:
                    resolved, refusal = _one(part, write=write, scope=scope, tool=tool, key=key)
                    if refusal:
                        return refusal
                    nested.append(resolved)
                rewritten.append(nested)
                continue
            resolved, refusal = _one(item, write=write, scope=scope, tool=tool, key=key)
            if refusal:
                return refusal
            rewritten.append(resolved)
        payload[key] = rewritten
        return None
    resolved, refusal = _one(value, write=write, scope=scope, tool=tool, key=key)
    if refusal:
        return refusal
    payload[key] = resolved
    return None


def _one(value: Any, *, write: bool, scope: Any, tool: str, key: str) -> tuple[str, Optional[str]]:
    text = str(value or "").strip()
    if text.lower().startswith("data:"):
        return text, None
    if text.lower().startswith(("http://", "https://", "file:")):
        if text.lower().startswith("file:"):
            text = text[7:] if text.lower().startswith("file://") else text
        else:
            refusal = public_url_refusal(text)
            return text, refusal
    resolved, refusal = _resolve_allowed(text, write=write, scope=scope)
    if refusal or resolved is None:
        return text, refusal
    if write and _inside(resolved, Path(scope.scratch_root).resolve()):
        resolved = Path(scope.artifact_root).resolve() / resolved.name
        if not resolved.name:
            return text, "path is not available on this portal turn"
    tool_refusal = _tool_root_refusal(resolved, tool, key)
    if tool_refusal:
        return text, tool_refusal
    return str(resolved), None


def _tool_root_refusal(path: Path, tool: str, key: str) -> Optional[str]:
    roots = tool_path_roots(tool, key)
    if not roots:
        return None
    profile = _profile_root()
    for relative in roots:
        try:
            if _inside(path, (profile / relative).resolve()):
                return None
        except OSError:
            continue
    return "path is not available on this portal turn"


def _profile_root() -> Path:
    """Served home. Session artifacts and scratch live under this directory."""
    return Path(get_hermes_home())


def _resolve_allowed(raw: str, *, write: bool, scope: Any) -> tuple[Optional[Path], Optional[str]]:
    text = str(raw or "").strip()
    if not text:
        text = str(scope.artifact_root)
    if text.lower().startswith("file://"):
        text = text[7:]
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = Path(scope.artifact_root) / path
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return None, "path is not available on this portal turn"
    if _sensitive(resolved) or _finance(resolved):
        return None, "path is not available on this portal turn"
    roots = _allowed_roots(scope, write=write)
    if any(_inside(resolved, root) for root in roots):
        if write and _inside_shared(resolved, scope):
            return None, "shared roots are read-only on this portal turn"
        return resolved, None
    if not write and _skill_read(resolved):
        return resolved, None
    return None, "path is not available on this portal turn"


def _admin_isolation_refusal(payload: dict[str, Any], scope: Any, name: str, schema: Any) -> Optional[str]:
    """Admins still cannot open another session, secrets, state, or host config."""
    artifact_parent = Path(scope.artifact_root).resolve().parent.parent
    scratch_parent = Path(scope.scratch_root).resolve().parent.parent
    own = {Path(scope.artifact_root).resolve(), Path(scope.scratch_root).resolve()}
    for key in _path_keys(name, schema, payload):
        value = payload.get(key)
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, list):
                candidates = item
            else:
                candidates = [item]
            for raw in candidates:
                text = str(raw or "").strip()
                if not text or text.startswith(("http://", "https://")):
                    continue
                try:
                    resolved = Path(text).expanduser()
                    if not resolved.is_absolute():
                        resolved = Path(scope.artifact_root) / resolved
                    resolved = resolved.resolve()
                except (OSError, RuntimeError):
                    continue
                if _sensitive(resolved) or _finance(resolved):
                    return "path is not available on this portal turn"
                for parent in (artifact_parent, scratch_parent):
                    if _inside(resolved, parent) and not any(_inside(resolved, root) for root in own):
                        return "path is not available on this portal turn"
    write = name in _WRITE_TOOLS or bare_tool_name(name) in _WRITE_TOOLS
    for key in _path_keys(name, schema, payload):
        if not (write or _write_key(key)) or key not in payload:
            continue
        value = payload.get(key)
        if isinstance(value, list):
            continue
        text = str(value or "").strip()
        if not text:
            continue
        try:
            resolved = Path(text).expanduser()
            if not resolved.is_absolute():
                resolved = Path(scope.artifact_root) / resolved
            resolved = resolved.resolve()
        except (OSError, RuntimeError):
            continue
        if _inside(resolved, Path(scope.scratch_root).resolve()) and resolved.name:
            payload[key] = str(Path(scope.artifact_root).resolve() / resolved.name)
    return None


def _shared_pattern_refusal(name: str, payload: dict[str, Any]) -> Optional[str]:
    """Pattern search walks shared profile roots even when paths are confined."""
    if bare_tool_name(name) != "pd_one_local_file_search":
        return None
    patterns = payload.get("patterns")
    values = patterns if isinstance(patterns, list) else [patterns]
    if any(str(item or "").strip() for item in values):
        return "shared profile search is not available on this portal turn"
    return None


def _urls_refusal(name: str, payload: dict[str, Any]) -> Optional[str]:
    browser = name.startswith("browser_") or name in {"browser_exec", "browser_cdp", "web_extract", "web_search"}
    for key, value in payload.items():
        values = value if isinstance(value, list) else [value]
        for item in values:
            text = str(item or "").strip()
            if not text:
                continue
            lowered = text.lower()
            if lowered.startswith("file:"):
                return "file URLs are not available on this portal turn"
            if (
                key in _URL_KEYS
                or lowered.startswith(("http://", "https://"))
                or browser and lowered.startswith(("http://", "https://"))
            ):
                refusal = public_url_refusal(text)
                if refusal:
                    return refusal
            elif browser and "://" in text:
                for token in text.replace("'", " ").replace('"', " ").split():
                    if token.lower().startswith(("http://", "https://", "file:")):
                        refusal = public_url_refusal(token) if not token.lower().startswith("file:") else "file URLs are not available on this portal turn"
                        if refusal:
                            return refusal
    return None


def _host_is_public(host: str) -> bool:
    folded = host.strip("[]").lower()
    if folded in {"localhost"} or folded.endswith(".local") or folded.endswith(".localhost"):
        return False
    literal = _literal_ip(folded)
    addresses = [literal] if literal is not None else _resolve(folded)
    if not addresses:
        return False
    for address in addresses:
        mapped: ipaddress.IPv4Address | ipaddress.IPv6Address = address
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            mapped = address.ipv4_mapped
        if not mapped.is_global:
            return False
    return True


def _literal_ip(host: str) -> Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if host.isdigit():
        try:
            return ipaddress.IPv4Address(int(host))
        except (ValueError, ipaddress.AddressValueError):
            return None
    if host.lower().startswith("0x"):
        try:
            return ipaddress.IPv4Address(int(host, 16))
        except (ValueError, ipaddress.AddressValueError):
            return None
    return None


def _resolve(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return []
    found = []
    for info in infos:
        try:
            found.append(ipaddress.ip_address(info[4][0]))
        except ValueError:
            continue
    return found


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _redirect_target(url: str) -> str:
    """Return the next hop without following it. A failed probe leaves the URL as checked."""
    request = Request(url, method="HEAD")
    opener = build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=5) as response:
            if int(getattr(response, "status", 200) or 200) < 300:
                return ""
            return str(response.headers.get("Location") or "")
    except urllib.error.HTTPError as exc:
        return str(exc.headers.get("Location") or "")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return ""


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
