"""Opt-in per-employee caller identity and PD One policy bridge for api_server.

Default profiles leave this module inert. When ``require_caller_identity`` is
set on the served profile, Bearer auth is followed by fail-closed parsing of
trusted localhost portal headers and session ownership checks.
"""

from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from persistence.core.identity import SessionId

logger = logging.getLogger(__name__)

HEADER_EMPLOYEE_ID = "X-PD-Employee-Id"
HEADER_EMPLOYEE_EMAIL = "X-PD-Employee-Email"
HEADER_EMPLOYEE_USERNAME = "X-PD-Employee-Username"
HEADER_EMPLOYEE_NAME = "X-PD-Employee-Name"

_LOOPBACK_REMOTES = frozenset({"127.0.0.1", "::1", "localhost"})
_EMPLOYEE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,127}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,127}$")
_TRUE = frozenset({"1", "true", "yes", "on"})
_PORTAL_KEYS = (
    "require_caller_identity",
    "pd_one_policy_bridge",
    "pd_one_hermes_policy_root",
    "pd_one_policy_root",
    "pd_one_openclaw_workspace",
    "pd_one_policy_cache_users",
    "pd_one_policy_bridge_mode",
    "pd_one_runtime",
)

_caller_identity: ContextVar[Optional[CallerIdentity]] = ContextVar(
    "api_server_portal_caller", default=None)


@dataclass(frozen=True)
class CallerIdentity:
    employee_id: str
    email: str = ""
    username: str = ""
    name: str = ""
    mattermost_user_id: str = ""


@dataclass(frozen=True)
class PortalSettings:
    require_caller_identity: bool
    policy_bridge: bool
    policy_root: str
    policy_cache_users: str
    policy_bridge_mode: str
    runtime: str


def current_caller() -> Optional[CallerIdentity]:
    return _caller_identity.get()


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in _TRUE


def _section_extra(raw: Any, name: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    gateway_section = raw.get("gateway") if isinstance(raw.get("gateway"), dict) else {}
    try:
        from gateway.config import PlatformConfig
        from gateway.config_loader import merge_platform_sections
        merged = merge_platform_sections(raw, gateway_section, {}).get(name) or {}
    except Exception:
        logger.debug("portal identity: platform section %s unreadable", name, exc_info=True)
        merged = {}
    extra = dict(PlatformConfig.from_dict(merged).extra) if isinstance(merged, dict) else {}
    nested = merged.get("extra") if isinstance(merged, dict) else None
    if isinstance(nested, dict):
        extra.update(nested)
    for section in (
        merged if isinstance(merged, dict) else {},
        gateway_section.get(name) if isinstance(gateway_section.get(name), dict) else {},
        (raw.get("platforms") or {}).get(name) if isinstance(raw.get("platforms"), dict) else {},
        gateway_section.get("platforms", {}).get(name)
        if isinstance(gateway_section.get("platforms"), dict) else {},
    ):
        if isinstance(section, dict):
            extra.update({key: section[key] for key in section if key != "extra"})
            if isinstance(section.get("extra"), dict):
                extra.update(section["extra"])
    return extra


def _profile_api_server_extra() -> dict[str, Any]:
    try:
        from gateway.run import _load_gateway_config  # circular: gateway.run imports api_server
        raw = _load_gateway_config()
    except Exception:
        logger.debug("portal identity: profile config unreadable", exc_info=True)
        return {}
    extra = _section_extra(raw, "api_server")
    mattermost = _section_extra(raw, "mattermost")
    for key in _PORTAL_KEYS:
        if key == "require_caller_identity":
            continue
        if key not in extra and key in mattermost:
            extra[key] = mattermost[key]
    return extra


def load_portal_settings(adapter: Any) -> PortalSettings:
    extra = dict(getattr(getattr(adapter, "config", None), "extra", None) or {})
    extra.update(_profile_api_server_extra())
    root = str(
        extra.get("pd_one_hermes_policy_root")
        or extra.get("pd_one_policy_root")
        or extra.get("pd_one_openclaw_workspace")
        or ""
    ).strip()
    cache = str(extra.get("pd_one_policy_cache_users") or "").strip()
    return PortalSettings(
        require_caller_identity=_truthy(extra.get("require_caller_identity")),
        policy_bridge=_truthy(extra.get("pd_one_policy_bridge")),
        policy_root=root,
        policy_cache_users=cache,
        policy_bridge_mode=str(extra.get("pd_one_policy_bridge_mode") or "compact").strip().lower() or "compact",
        runtime=str(extra.get("pd_one_runtime") or "").strip(),
    )


def identity_required(adapter: Any) -> bool:
    return load_portal_settings(adapter).require_caller_identity


def _error(message: str, status: int, code: str):
    from gateway.platforms.api_server import _error_response
    return _error_response(message, status, err_type="gateway_auth_error", code=code)


def _remote_is_loopback(request: Any) -> bool:
    remote = str(getattr(request, "remote", "") or "").split("%", 1)[0].strip().lower()
    remote = remote.removeprefix("::ffff:")
    return remote in _LOOPBACK_REMOTES


def _header(request: Any, name: str) -> str:
    headers = getattr(request, "headers", {}) or {}
    return str(headers.get(name, "") or "").strip()


def _invalid_optional(value: str, pattern: re.Pattern[str]) -> bool:
    return bool(value) and (len(value) > 256 or pattern.fullmatch(value) is None or ".." in value)


def parse_caller_identity(request: Any) -> tuple[Optional[CallerIdentity], Optional[Any]]:
    employee_id = _header(request, HEADER_EMPLOYEE_ID)
    email = _header(request, HEADER_EMPLOYEE_EMAIL)
    username = _header(request, HEADER_EMPLOYEE_USERNAME)
    name = _header(request, HEADER_EMPLOYEE_NAME)
    if not employee_id:
        return None, _error("Missing caller identity", 401, "caller_identity_required")
    if _EMPLOYEE_ID_RE.fullmatch(employee_id) is None or ".." in employee_id:
        return None, _error("Invalid caller identity", 403, "caller_identity_invalid")
    if _invalid_optional(email, _EMAIL_RE):
        return None, _error("Invalid caller identity", 403, "caller_identity_invalid")
    if _invalid_optional(username, _USERNAME_RE):
        return None, _error("Invalid caller identity", 403, "caller_identity_invalid")
    if name and (len(name) > 256 or any(ch in name for ch in "\r\n\x00")):
        return None, _error("Invalid caller identity", 403, "caller_identity_invalid")
    return CallerIdentity(employee_id=employee_id, email=email, username=username, name=name), None


def enforce_caller_identity(adapter: Any, request: Any) -> Optional[Any]:
    """None when identity is not required or the caller is valid; else a 401/403."""
    if not identity_required(adapter):
        _caller_identity.set(None)
        return None
    if not _remote_is_loopback(request):
        return _error("Caller identity is accepted only from the local portal proxy", 403, "caller_identity_untrusted")
    identity, err = parse_caller_identity(request)
    if err is not None:
        return err
    settings = load_portal_settings(adapter)
    resolved = resolve_policy_user_id(identity, settings) if identity is not None else ""
    bound = CallerIdentity(
        employee_id=identity.employee_id, email=identity.email, username=identity.username,
        name=identity.name, mattermost_user_id=resolved) if identity is not None else None
    _caller_identity.set(bound)
    request["pd_portal_caller"] = bound
    return None


def _cache_users_dir(settings: PortalSettings) -> Optional[Path]:
    raw = settings.policy_cache_users
    if not raw and settings.policy_root:
        raw = str(Path(settings.policy_root) / "policy-cache" / "mattermost" / "users")
    if not raw:
        return None
    path = Path(raw).expanduser()
    if path.name != "users" and (path / "users").is_dir():
        path = path / "users"
    return path


def _load_policy_file(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError, UnicodeError):
        logger.warning("portal identity: unreadable policy cache %s", path.name)
        return None
    return data if isinstance(data, dict) else None


def _policy_matches(policy: Mapping[str, Any], identity: CallerIdentity) -> bool:
    raw_ident = policy.get("identity")
    ident = raw_ident if isinstance(raw_ident, dict) else {}
    person_id = str(ident.get("appsheetPersonId") or policy.get("appsheetPersonId") or "")
    email = str(policy.get("mattermostEmail") or "")
    username = str(policy.get("mattermostUsername") or "")
    user_id = str(policy.get("mattermostUserId") or "")
    if identity.employee_id and identity.employee_id in {user_id, person_id, username}:
        return True
    if identity.email and email and identity.email.lower() == email.lower():
        return True
    if identity.username and username and identity.username == username:
        return True
    return False


def resolve_policy_user_id(identity: CallerIdentity, settings: PortalSettings) -> str:
    cache_dir = _cache_users_dir(settings)
    if cache_dir is None:
        return identity.employee_id
    direct = _load_policy_file(cache_dir / f"{identity.employee_id}.json")
    if direct is not None:
        return str(direct.get("mattermostUserId") or identity.employee_id)
    matches: list[str] = []
    try:
        files = sorted(cache_dir.glob("*.json"))
    except OSError:
        return identity.employee_id
    for path in files:
        policy = _load_policy_file(path)
        if policy is None or not _policy_matches(policy, identity):
            continue
        matches.append(str(policy.get("mattermostUserId") or path.stem))
    if len(matches) == 1:
        return matches[0]
    return identity.employee_id


def load_user_policy(settings: PortalSettings, user_id: str) -> dict[str, Any]:
    cache_dir = _cache_users_dir(settings)
    if cache_dir is None or not user_id:
        return {"found": False, "mattermostUserId": user_id}
    path = cache_dir / f"{user_id}.json"
    data = _load_policy_file(path)
    if data is None:
        return {"found": False, "mattermostUserId": user_id, "policyPath": str(path)}
    data = dict(data)
    data["policyPath"] = str(path)
    return data


def _compact_identity(identity: Any) -> dict[str, Any]:
    if not isinstance(identity, dict):
        return {}
    result = {key: identity.get(key) for key in ("nameZh", "nameEn", "appsheetPersonId") if identity.get(key)}
    result["identityRule"] = "Exact Mattermost sender id only; no name/fuzzy fallback."
    return result


def build_policy_bridge_context(adapter: Any, identity: CallerIdentity) -> Optional[str]:
    settings = load_portal_settings(adapter)
    if not settings.policy_bridge:
        return None
    user_id = identity.mattermost_user_id or identity.employee_id
    workspace = settings.policy_root
    if not workspace:
        from hermes_constants import get_hermes_home
        workspace = str(get_hermes_home())
    policy = load_user_policy(settings, user_id)
    mode = settings.policy_bridge_mode
    if mode in {"full", "legacy"}:
        allowed = (
            "schema", "generatedAtUtc", "found", "active", "decision", "turnHandling", "dmEnabled",
            "language", "roles", "safeScopes", "approval", "tools", "channels", "dataAccess",
            "identity", "setupResponse", "lookupFailureResponse", "employeeFacingNotes", "policyPath")
        compact = {key: policy.get(key) for key in allowed if key in policy}
    else:
        compact = {key: policy.get(key) for key in (
            "schema", "generatedAtUtc", "found", "active", "decision", "turnHandling", "dmEnabled",
            "language", "roles", "safeScopes", "approval", "tools", "policyPath") if key in policy}
        needs_refusal = (
            not policy.get("found") or not policy.get("active", True)
            or str(policy.get("decision", "")).startswith("deny"))
        if needs_refusal:
            for key in ("setupResponse", "lookupFailureResponse"):
                if key in policy:
                    compact[key] = policy.get(key)
        if "identity" in policy:
            compact["identity"] = _compact_identity(policy.get("identity"))
        if policy.get("dataAccess"):
            compact["dataAccessSummary"] = policy.get("dataAccess")
        if policy.get("channels"):
            compact["channelAccess"] = policy.get("channels")
    compact.update({
        "requesterMattermostUserId": user_id,
        "requesterEmployeeId": identity.employee_id,
        "currentChannelId": "pd-one-portal",
        "currentChatType": "dm",
    })
    if settings.runtime:
        compact["pdOneRuntime"] = settings.runtime
    payload = json.dumps(compact, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    cache_dir = _cache_users_dir(settings)
    cache_path = f"{cache_dir}/{user_id}.json" if cache_dir is not None else ""
    return (
        "[PD One Hermes permission bridge]\n"
        "Authorize by exact sender id only; never name/fuzzy/prior-session identity. "
        "If found=false, lookup failed, inactive, or not allowed, use setup/lookup-failure response and stop scoped work. "
        "Portal chat is a DM-equivalent employee surface: apply the same per-employee tool and data permissions as Mattermost DMs. "
        "Do not treat approval.writes=false or tools.writes=confirm-by-admin as a ban on Google file edits. "
        "If live Drive ACL plus Google Group membership grants writer/owner on the exact Sheet/Doc, execute non-destructive in-place edits with typed Sheets/Docs tools and do not create a PDAPP ticket. Viewer/commenter stays answer-only. "
        "Writes/external sends/destructive/gateway/config/policy/source edits/broad history/permission expansion require approved-user authorization plus dry-run where practical.\n"
        f"Policy sources: {workspace}/policies/mattermost-channels.md; {workspace}/policies/mattermost-users.json; "
        f"{workspace}/policies/mattermost-roles.json; {cache_path}\n"
        f"Policy JSON ({mode}): {payload}"
    )


def session_owner_id(session: Mapping[str, Any] | None) -> str:
    if not session:
        return ""
    owner = str(session.get("user_id") or "").strip()
    if owner:
        return owner
    raw = session.get("model_config")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = None
    if isinstance(raw, dict):
        return str(raw.get("portal_employee_id") or "").strip()
    return ""


def session_visible_to_caller(adapter: Any, session: Mapping[str, Any] | None) -> bool:
    if not identity_required(adapter):
        return True
    caller = current_caller()
    if caller is None or session is None:
        return False
    return session_owner_id(session) == caller.employee_id


def deny_foreign_session(adapter: Any, session_id: str):
    from gateway.platforms.api_server import _error_response
    return _error_response(f"Session not found: {session_id}", 404, code="session_not_found")


def filter_owned_sessions(adapter: Any, sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not identity_required(adapter):
        return sessions
    return [row for row in sessions if session_visible_to_caller(adapter, row)]


def bind_session_owner_kwargs(adapter: Any) -> dict[str, Any]:
    caller = current_caller()
    if not identity_required(adapter) or caller is None:
        return {}
    return {"user_id": caller.employee_id}


_BRIDGE_MARK = "[PD One Hermes permission bridge]"
_ARTIFACT_MARK = "[PD One portal session artifacts]"


def apply_turn_context(adapter: Any, ephemeral_system_prompt: Optional[str], session_id: Optional[str]) -> Optional[str]:
    if not identity_required(adapter):
        return ephemeral_system_prompt
    caller = current_caller()
    if caller is None:
        return ephemeral_system_prompt
    existing = ephemeral_system_prompt or ""
    parts: list[str] = []
    policy = build_policy_bridge_context(adapter, caller)
    if policy and _BRIDGE_MARK not in existing:
        parts.append(policy)
    if session_id and _ARTIFACT_MARK not in existing:
        from gateway.platforms.api_server_artifacts import ensure_session_artifact_root, artifact_turn_instruction
        root = ensure_session_artifact_root(caller.employee_id, session_id)
        parts.append(artifact_turn_instruction(root))
    if ephemeral_system_prompt:
        parts.append(ephemeral_system_prompt)
    return "\n\n".join(parts) if parts else ephemeral_system_prompt


def listing_fetch_window(adapter: Any, limit: int, offset: int) -> tuple[int | None, int]:
    if identity_required(adapter):
        return None, 0
    return limit, offset


def paginate_owned_sessions(
    adapter: Any, sessions: list[dict[str, Any]], limit: int, offset: int,
) -> list[dict[str, Any]]:
    owned = filter_owned_sessions(adapter, sessions)
    if not identity_required(adapter):
        return owned
    return owned[offset:offset + limit]


def session_id_owned_by_caller(adapter: Any, session_id: str) -> bool:
    if not identity_required(adapter):
        return True
    store = adapter._store_beside(adapter._ensure_store())
    if store is None:
        return False
    session = store.sessions.get(session_id)
    if session is None:
        return True
    row = {"user_id": session.user_id, "model_config": dict(session.model_config or {})}
    return session_visible_to_caller(adapter, row)


def run_visible_to_caller(adapter: Any, run_id: str) -> bool:
    if not identity_required(adapter):
        return True
    session_id = run_session_id(adapter, run_id)
    if not session_id:
        return True
    return session_id_owned_by_caller(adapter, session_id)


async def create_owned_session(adapter: Any, *, session_id: str, source: str, model_name: Optional[str],
                               model_config: Optional[dict[str, Any]], system_prompt: Optional[str],
                               title: Any) -> Optional[Any]:
    """Create a caller-owned session when identity scoping is on; None keeps the default path."""
    owner = bind_session_owner_kwargs(adapter)
    if not owner:
        return None
    from aiohttp import web
    from gateway.platforms.api_server import (
        CanonicalTitleLocked, NewSession, RetiredSessionError, TitleConflict, _error_response, _session_row)
    from gateway.platforms.api_server_artifacts import ensure_session_artifact_root
    store = adapter._store_beside(await adapter._ensure_store_async())
    if store is None:
        return adapter._session_db_unavailable()
    sessions = store.aio.sessions
    if await sessions.get(session_id) is not None:
        return _error_response(f"Session already exists: {session_id}", 409, code="session_exists")
    try:
        await sessions.create(NewSession(
            session_id=SessionId(session_id), source=source, model=model_name, model_config=model_config,
            system_prompt=system_prompt, user_id=owner["user_id"]))
        if title is not None:
            await sessions.set_title(session_id, str(title))
    except RetiredSessionError:
        return _error_response(
            f"Session was deleted; its id cannot be reused: {session_id}", 409, code="session_deleted")
    except (TitleConflict, CanonicalTitleLocked, ValueError) as exc:
        return _error_response(str(exc), 400, code="invalid_title")
    ensure_session_artifact_root(owner["user_id"], session_id)
    created = await sessions.get(session_id)
    session = _session_row(created) if created is not None else {"id": session_id, "user_id": owner["user_id"]}
    return web.json_response(
        {"object": "hermes.session", "session": adapter._session_response(session)}, status=201)


def run_session_id(adapter: Any, run_id: str) -> str:
    status = getattr(adapter, "_run_statuses", {}).get(run_id) or {}
    return str(status.get("session_id") or "")


async def deny_foreign_run(adapter: Any, run_id: str):
    if not identity_required(adapter):
        return None
    session_id = run_session_id(adapter, run_id)
    if not session_id:
        return None
    store = adapter._store_beside(await adapter._ensure_store_async())
    if store is None:
        return adapter._session_db_unavailable()
    session = await store.aio.sessions.get(session_id)
    row = None if session is None else {"user_id": session.user_id, "model_config": dict(session.model_config)}
    if session_visible_to_caller(adapter, row):
        return None
    from gateway.platforms.api_server import _openai_error
    from aiohttp import web
    return web.json_response(_openai_error(f"Run not found: {run_id}", code="run_not_found"), status=404)
