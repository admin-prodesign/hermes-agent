"""Opt-in per-employee caller identity and PD One policy bridge for api_server.

Default profiles leave this module inert. When ``require_caller_identity`` is
set on the served profile, Bearer auth is followed by fail-closed parsing of
trusted localhost portal headers, policy refusal, and session ownership checks.
"""

from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import unquote

from gateway.pd_one_data_access import drive_writer_in_place_edits, summarize_data_access
from gateway.session_context import set_session_vars
from persistence.core.identity import SessionId

logger = logging.getLogger(__name__)

HEADER_EMPLOYEE_ID = "X-PD-Employee-Id"
HEADER_EMPLOYEE_EMAIL = "X-PD-Employee-Email"
HEADER_EMPLOYEE_USERNAME = "X-PD-Employee-Username"
HEADER_EMPLOYEE_NAME = "X-PD-Employee-Name"
PORTAL_OWNER_KEY = "_pd_portal_owner"

_LOOPBACK_REMOTES = frozenset({"127.0.0.1", "::1", "localhost"})
_EMPLOYEE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,127}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,127}$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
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
    "pd_one_portal_company_reads",
)
_SCOPED_EXACT = frozenset({
    ("GET", "/health"), ("GET", "/health/detailed"), ("GET", "/v1/health"),
    ("GET", "/v1/models"), ("GET", "/api/model/options"), ("GET", "/v1/capabilities"),
    ("GET", "/api/sessions"), ("POST", "/api/sessions"),
    ("POST", "/v1/runs"),
})
_SCOPED_PREFIXES = (
    "/api/sessions/",
    "/v1/runs/",
)

_caller_identity: ContextVar[Optional[CallerIdentity]] = ContextVar(
    "api_server_portal_caller", default=None)
_settings_cache: ContextVar[Optional[tuple[str, PortalSettings]]] = ContextVar(
    "api_server_portal_settings", default=None)
_turn_injected: ContextVar[Optional[str]] = ContextVar(
    "api_server_portal_turn_injected", default=None)


class PortalConfigError(RuntimeError):
    """Profile config could not be read; scoping must fail closed."""


class PortalTurnRefused(RuntimeError):
    """A scoped turn has no proven caller identity."""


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


def restore_caller(caller: Optional[CallerIdentity]) -> None:
    """Rebind a caller captured on the request task. Executor threads do not inherit ContextVars."""
    _caller_identity.set(caller)


def portal_session_user_id() -> str:
    caller = current_caller()
    if caller is None:
        return ""
    return caller.mattermost_user_id or caller.employee_id


def bind_api_server_session(
    *, chat_id: str = "", session_key: str = "", session_id: str = "", profile: str = "",
    session_history_delivery: str = "", portal_caller: Any = None) -> list:
    """Bind an API turn with push disabled and history delivery default-denied.

    ``profile`` is the ``/p/<profile>/`` prefix serving the request (``""`` = default).
    It must reach ``HERMES_SESSION_PROFILE``: the persistent-Docker container key is
    derived from it, so an unbound profile collapses every profile's turns onto the
    default sandbox. Executor threads do not inherit the request ContextVar, so a
    captured ``portal_caller`` is restored before ``HERMES_SESSION_USER_ID`` is set.
    """
    if portal_caller is not None:
        restore_caller(portal_caller)
    tokens = set_session_vars(
        platform="api_server", chat_id=chat_id, session_key=session_key, session_id=session_id,
        user_id=portal_session_user_id(), profile=profile, async_delivery=False, cron_session="",
        session_history_delivery=session_history_delivery)
    from tools.session_search_portal import profile_scoping_on
    # An unscoped API turn keeps the pre-portal bind: session vars only. The config
    # load and persistence open stay on the scoped path, which still fails closed.
    if not profile_scoping_on():
        return tokens
    try:
        from gateway.portal_turn_scope import bind_portal_turn_scope
        from hermes_cli.config_effective import load_user_config_effective
        from hermes_constants import get_hermes_home
        from persistence_assembly import open_persistence, profile_scope
        loaded = load_user_config_effective(get_hermes_home() / "config.yaml", fail_closed=True, backup=False)
        store = open_persistence(profile_scope())
        try:
            bind_portal_turn_scope(
                store, session_id, loaded if isinstance(loaded, dict) else {}, platform="api_server")
        finally:
            store.close()
    except PortalTurnRefused:
        from gateway.session_context import clear_session_vars
        clear_session_vars(tokens)
        raise
    except Exception as exc:
        from gateway.session_context import clear_session_vars
        clear_session_vars(tokens)
        raise PortalTurnRefused("portal turn scope could not be established") from exc
    return tokens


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


def _read_profile_config() -> dict[str, Any]:
    """Read the active profile config. A missing file is empty; a read error raises."""
    from hermes_constants import get_hermes_home
    from hermes_cli.config_effective import load_user_config_effective
    path = Path(get_hermes_home()) / "config.yaml"
    try:
        loaded = load_user_config_effective(path, fail_closed=True, backup=False)
    except Exception as exc:
        logger.exception("portal identity: profile config unreadable")
        raise PortalConfigError("portal profile config is unreadable") from exc
    return loaded if isinstance(loaded, dict) else {}


def _profile_api_server_extra() -> dict[str, Any]:
    raw = _read_profile_config()
    extra = _section_extra(raw, "api_server")
    mattermost = _section_extra(raw, "mattermost")
    for key in _PORTAL_KEYS:
        if key == "require_caller_identity":
            continue
        if key not in extra and key in mattermost:
            extra[key] = mattermost[key]
    return extra


def _settings_cache_key() -> str:
    from hermes_constants import get_hermes_home
    return str(get_hermes_home())


def load_portal_settings_from_config(raw: Any) -> PortalSettings:
    """Portal settings from a profile config mapping, without an adapter."""
    extra = _section_extra(raw if isinstance(raw, dict) else {}, "api_server")
    mattermost = _section_extra(raw if isinstance(raw, dict) else {}, "mattermost")
    for key in _PORTAL_KEYS:
        if key == "require_caller_identity":
            continue
        if key not in extra and key in mattermost:
            extra[key] = mattermost[key]
    return _settings_from_extra(extra)


def load_portal_settings(adapter: Any) -> PortalSettings:
    cache_key = _settings_cache_key()
    cached = _settings_cache.get()
    if cached is not None and cached[0] == cache_key:
        return cached[1]
    extra = dict(getattr(getattr(adapter, "config", None), "extra", None) or {})
    extra.update(_profile_api_server_extra())
    settings = _settings_from_extra(extra)
    _settings_cache.set((cache_key, settings))
    return settings


def _settings_from_extra(extra: dict[str, Any]) -> PortalSettings:
    root = str(
        extra.get("pd_one_hermes_policy_root")
        or extra.get("pd_one_policy_root")
        or extra.get("pd_one_openclaw_workspace")
        or ""
    ).strip()
    cache = str(extra.get("pd_one_policy_cache_users") or "").strip()
    settings = PortalSettings(
        require_caller_identity=_truthy(extra.get("require_caller_identity")),
        policy_bridge=_truthy(extra.get("pd_one_policy_bridge")),
        policy_root=root,
        policy_cache_users=cache,
        policy_bridge_mode=str(extra.get("pd_one_policy_bridge_mode") or "compact").strip().lower() or "compact",
        runtime=str(extra.get("pd_one_runtime") or "").strip(),
    )
    return settings


def identity_required(adapter: Any) -> bool:
    return load_portal_settings(adapter).require_caller_identity


def _web():
    from aiohttp import web  # health: allow PLC0415 -- gateway import must work when aiohttp is absent
    return web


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


def _decode_display_name(value: str) -> str:
    if "%" not in value:
        return value
    try:
        decoded = unquote(value, encoding="utf-8", errors="strict")
    except UnicodeError:
        return value
    return decoded.strip() or value


def _invalid_optional(value: str, pattern: re.Pattern[str]) -> bool:
    return bool(value) and (len(value) > 256 or pattern.fullmatch(value) is None or ".." in value)


def parse_caller_identity(request: Any) -> tuple[Optional[CallerIdentity], Optional[Any]]:
    employee_id = _header(request, HEADER_EMPLOYEE_ID)
    email = _header(request, HEADER_EMPLOYEE_EMAIL)
    username = _header(request, HEADER_EMPLOYEE_USERNAME)
    name = _decode_display_name(_header(request, HEADER_EMPLOYEE_NAME))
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


def _request_path(request: Any) -> str:
    path = str(getattr(request, "path", "") or "")
    if path.startswith("/p/"):
        parts = path.split("/", 3)
        if len(parts) == 4:
            return "/" + parts[3]
        return "/"
    return path or "/"


_SCOPED_RUN_DENY_SUFFIXES = ("/approval", "/clarify", "/steer", "/resolve-unknown")


def _public_title_error(exc: BaseException) -> str:
    text = str(exc)
    if "already in use by session" in text or text == "Title is already in use":
        return "Title is already in use"
    return text


def patch_title_error(adapter: Any, exc: BaseException) -> str:
    """Scoped patch errors never include another session's id."""
    try:
        if identity_required(adapter):
            return _public_title_error(exc)
    except PortalConfigError:
        return "Title is already in use" if "already in use" in str(exc) else str(exc)
    return str(exc)


def scoped_route_allowed(request: Any) -> bool:
    method = str(getattr(request, "method", "") or "").upper()
    path = _request_path(request)
    if path.startswith("/v1/runs/") and path.endswith(_SCOPED_RUN_DENY_SUFFIXES):
        from gateway.portal_dm_parity import parity_enabled
        if parity_enabled() and path.endswith(("/approval", "/clarify")):
            return True
        return False
    if (method, path) in _SCOPED_EXACT:
        return True
    return any(path.startswith(prefix) for prefix in _SCOPED_PREFIXES)


async def portal_scope_middleware(request: Any, handler: Any):
    """Deny unaudited routes on a scoped profile, including doors that skip Bearer auth."""
    adapter = request.app.get("api_server_adapter") if getattr(request, "app", None) is not None else None
    if adapter is None:
        return await handler(request)
    from gateway.platforms.api_server_portal_listener import portal_only_denial
    denied = portal_only_denial(adapter, request)
    if denied is not None:
        return denied
    try:
        required = identity_required(adapter)
    except (PortalConfigError, OSError):
        logger.warning("portal identity: profile config unreadable", exc_info=True)
        return _error("Portal profile config is unreadable", 503, "portal_config_unavailable")
    if required and not scoped_route_allowed(request):
        return _error("Not found", 404, "not_found")
    return await handler(request)


portal_scope_middleware.__middleware_version__ = 1  # ty: ignore[unresolved-attribute]


def enforce_caller_identity(adapter: Any, request: Any) -> Optional[Any]:
    """None when identity is not required or the caller is valid; else a 401/403/503."""
    _settings_cache.set(None)
    _turn_injected.set(None)
    try:
        required = identity_required(adapter)
    except (PortalConfigError, OSError):
        logger.warning("portal identity: profile config unreadable", exc_info=True)
        return _error("Portal profile config is unreadable", 503, "portal_config_unavailable")
    if not required:
        _caller_identity.set(None)
        return None
    if not scoped_route_allowed(request):
        return _error("Not found", 404, "not_found")
    if _header(request, "X-Hermes-Session-Key"):
        return _error("X-Hermes-Session-Key is not accepted on a scoped portal profile", 403, "session_key_rejected")
    if not _remote_is_loopback(request):
        return _error("Caller identity is accepted only from the local portal proxy", 403, "caller_identity_untrusted")
    identity, err = parse_caller_identity(request)
    if err is not None:
        return err
    settings = load_portal_settings(adapter)
    resolved, policy_err = resolve_and_authorize(identity, settings) if identity is not None else ("", None)
    if policy_err is not None:
        return policy_err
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


def _policy_ids(policy: Mapping[str, Any], path: Path) -> set[str]:
    raw_ident = policy.get("identity")
    ident = raw_ident if isinstance(raw_ident, dict) else {}
    values = {
        str(policy.get("mattermostUserId") or ""),
        str(ident.get("appsheetPersonId") or policy.get("appsheetPersonId") or ""),
        str(policy.get("mattermostUsername") or ""),
        path.stem,
    }
    return {value for value in values if value}


def _field_matches(policy: Mapping[str, Any], path: Path, identity: CallerIdentity) -> dict[str, bool]:
    ids = _policy_ids(policy, path)
    email = str(policy.get("mattermostEmail") or "")
    username = str(policy.get("mattermostUsername") or "")
    return {
        "id": bool(identity.employee_id) and identity.employee_id in ids,
        "email": bool(identity.email and email and identity.email.lower() == email.lower()),
        "username": bool(identity.username and username and identity.username == username),
    }


def resolve_policy_user_id(identity: CallerIdentity, settings: PortalSettings) -> str:
    resolved, _err = resolve_and_authorize(identity, settings, authorize=False)
    return resolved


def resolve_and_authorize(
    identity: CallerIdentity, settings: PortalSettings, *, authorize: bool = True,
) -> tuple[str, Optional[Any]]:
    """Resolve one Mattermost user. Conflicting or missing identity is refused when authorizing."""
    cache_dir = _cache_users_dir(settings)
    if cache_dir is None:
        if authorize and settings.policy_bridge:
            return "", _error("Caller policy is unavailable", 403, "caller_policy_denied")
        return identity.employee_id, None
    matches: dict[str, dict[str, bool]] = {}
    try:
        files = sorted(cache_dir.glob("*.json"))
    except OSError:
        if authorize and settings.policy_bridge:
            return "", _error("Caller policy is unavailable", 403, "caller_policy_denied")
        return identity.employee_id, None
    for path in files:
        policy = _load_policy_file(path)
        if policy is None:
            continue
        fields = _field_matches(policy, path, identity)
        if not any(fields.values()):
            continue
        user_id = str(policy.get("mattermostUserId") or path.stem)
        matches[user_id] = fields
    if len(matches) != 1:
        if not authorize or not settings.policy_bridge:
            return identity.employee_id, None
        code = "caller_identity_ambiguous" if len(matches) > 1 else "caller_policy_denied"
        return "", _error("Caller identity is not uniquely authorized", 403, code)
    user_id, fields = next(iter(matches.items()))
    claimed = [name for name, hit in (("email", fields["email"]), ("username", fields["username"])) if (
        (name == "email" and identity.email) or (name == "username" and identity.username))]
    if claimed and not fields["id"] and identity.employee_id not in {user_id}:
        # Id matched nothing, but a secondary field uniquely matched. Accept only that unique user.
        pass
    if identity.email and not fields["email"]:
        policy = load_user_policy(settings, user_id)
        stored = str(policy.get("mattermostEmail") or "")
        if stored and identity.email.lower() != stored.lower():
            if authorize and settings.policy_bridge:
                return "", _error("Caller identity fields conflict", 403, "caller_identity_ambiguous")
    if identity.username and not fields["username"]:
        policy = load_user_policy(settings, user_id)
        stored = str(policy.get("mattermostUsername") or "")
        if stored and identity.username != stored:
            if authorize and settings.policy_bridge:
                return "", _error("Caller identity fields conflict", 403, "caller_identity_ambiguous")
    if authorize and settings.policy_bridge:
        policy = load_user_policy(settings, user_id)
        if (not policy.get("found") or policy.get("active") is False
                or str(policy.get("decision") or "").startswith("deny")):
            return "", _error("Caller is not allowed", 403, "caller_policy_denied")
    return user_id, None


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
    from gateway.portal_dm_parity import parity_enabled
    parity = parity_enabled()
    user_id = identity.mattermost_user_id if parity else (identity.mattermost_user_id or identity.employee_id)
    if parity and not user_id:
        return None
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
        if parity:
            summary = summarize_data_access(policy.get("dataAccess"))
            if summary:
                compact["dataAccessSummary"] = summary
            drive_writer = drive_writer_in_place_edits(policy.get("dataAccess"))
            if drive_writer:
                compact["driveGroupWriterInPlaceEdits"] = drive_writer
        elif policy.get("dataAccess"):
            compact["dataAccessSummary"] = policy.get("dataAccess")
        if policy.get("channels"):
            compact["channelAccess"] = policy.get("channels")
    if parity:
        compact.update({
            "requesterMattermostUserId": user_id,
            "currentChannelId": f"portal-dm:{user_id}",
            "currentChatType": "dm",
        })
    else:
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
        + (
            "Mattermost channel/group replies must be fully bilingual English + Traditional Chinese with 1:1 equivalent substance and detail. "
            "For multi-part answers, mirror every heading, paragraph, bullet, numbered item, condition, caveat, feedback/recommendation, source/provenance note, question, and promised action in the other language. "
            "Before sending, compare paired sections; never make one language a summary or omit a section. "
            if parity else
            "Portal chat is a DM-equivalent employee surface: apply the same per-employee tool and data permissions as Mattermost DMs. "
        )
        + "Do not treat approval.writes=false or tools.writes=confirm-by-admin as a ban on Google file edits. "
        + "If live Drive ACL plus Google Group membership grants writer/owner on the exact Sheet/Doc, execute non-destructive in-place edits with typed Sheets/Docs tools and do not create a PDAPP ticket. Viewer/commenter stays answer-only. "
        + "Writes/external sends/destructive/gateway/config/policy/source edits/broad history/permission expansion require approved-user authorization plus dry-run where practical. "
        + (
            "Requester-provided current-thread document writing/polishing/formatting/translation is a non-destructive drafting artifact; do not treat it as protected source-system/private-record access merely because the topic is HR/personnel/discipline.\n"
            if parity else "\n"
        )
        + f"Policy sources: {workspace}/policies/mattermost-channels.md; {workspace}/policies/mattermost-users.json; "
        + f"{workspace}/policies/mattermost-roles.json; {cache_path}\n"
        + f"Policy JSON ({mode}): {payload}"
    )


def _model_config(session: Mapping[str, Any] | None) -> dict[str, Any]:
    if not session:
        return {}
    raw = session.get("model_config")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = None
    return dict(raw) if isinstance(raw, dict) else {}


def portal_owner_marker(session: Mapping[str, Any] | None) -> dict[str, Any]:
    marker = _model_config(session).get(PORTAL_OWNER_KEY)
    return dict(marker) if isinstance(marker, dict) else {}


def session_owner_id(session: Mapping[str, Any] | None) -> str:
    return str(portal_owner_marker(session).get("employee_id") or "").strip()


def artifact_session_id_for(session: Mapping[str, Any] | None, session_id: str) -> str:
    marked = str(portal_owner_marker(session).get("artifact_session_id") or "").strip()
    return marked or session_id


def portal_owner_config(
    employee_id: str, session_id: str, existing: Optional[Mapping[str, Any]] = None,
    mattermost_user_id: str = "",
) -> dict[str, Any]:
    config = dict(existing or {})
    prior = config.get(PORTAL_OWNER_KEY)
    prior_id = ""
    if isinstance(prior, dict):
        prior_id = str(prior.get("mattermost_user_id") or "").strip()
    marker = {"employee_id": employee_id, "artifact_session_id": session_id}
    stored = str(mattermost_user_id or prior_id).strip()
    if stored:
        marker["mattermost_user_id"] = stored
    config[PORTAL_OWNER_KEY] = marker
    return config


def session_visible_to_caller(adapter: Any, session: Mapping[str, Any] | None) -> bool:
    try:
        if not identity_required(adapter):
            return True
    except PortalConfigError:
        return False
    caller = current_caller()
    if caller is None or session is None:
        return False
    return session_owner_id(session) == caller.employee_id


def deny_foreign_session(adapter: Any, session_id: str):
    from gateway.platforms.api_server import _error_response
    return _error_response(f"Session not found: {session_id}", 404, code="session_not_found")


def filter_owned_sessions(adapter: Any, sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        required = identity_required(adapter)
    except PortalConfigError:
        return []
    if not required:
        return sessions
    return [row for row in sessions if session_visible_to_caller(adapter, row)]


def bind_session_owner_kwargs(adapter: Any) -> dict[str, Any]:
    caller = current_caller()
    try:
        required = identity_required(adapter)
    except PortalConfigError:
        return {}
    if not required or caller is None:
        return {}
    return {"user_id": caller.employee_id}


def portal_fork_fields(adapter: Any, source: Mapping[str, Any], fork_id: str) -> dict[str, Any]:
    """Fork ownership. Unscoped forks keep the historical unset ``user_id``."""
    owner = bind_session_owner_kwargs(adapter)
    if not owner:
        return {}
    marker = portal_owner_marker(source)
    employee_id = str(marker.get("employee_id") or owner["user_id"])
    caller = current_caller()
    stored_id = str(marker.get("mattermost_user_id") or (caller.mattermost_user_id if caller is not None else "") or "")
    config = portal_owner_config(
        employee_id, fork_id,
        source.get("model_config") if isinstance(source.get("model_config"), dict) else None,
        mattermost_user_id=stored_id)
    if caller is not None:
        from gateway.platforms.api_server_artifacts import ensure_session_artifact_root
        ensure_session_artifact_root(caller.employee_id, fork_id)
    return {"user_id": employee_id, "model_config": config}


def bind_caller_from_session(adapter: Any, session: Mapping[str, Any] | None) -> CallerIdentity:
    """Bind the portal owner stored on a session. Used by internal wake turns."""
    if not identity_required(adapter):
        raise PortalTurnRefused("portal scoping is off")
    marker = portal_owner_marker(session)
    employee_id = str(marker.get("employee_id") or "").strip()
    if not employee_id:
        raise PortalTurnRefused("portal session has no owner marker")
    stored = str(marker.get("mattermost_user_id") or "").strip()
    identity = CallerIdentity(employee_id=employee_id, mattermost_user_id=stored)
    settings = load_portal_settings(adapter)
    resolved = stored or resolve_policy_user_id(identity, settings)
    if stored:
        policy = load_user_policy(settings, stored)
        if settings.policy_bridge and (
                not policy.get("found") or policy.get("active") is False
                or str(policy.get("decision") or "").startswith("deny")):
            raise PortalTurnRefused("portal session owner is not authorized")
        resolved = stored if policy.get("found") else ""
    elif resolved == employee_id and not load_user_policy(settings, resolved).get("found"):
        resolved = ""
    if settings.policy_bridge and not resolved:
        raise PortalTurnRefused("portal session owner is not authorized")
    bound = CallerIdentity(employee_id=employee_id, mattermost_user_id=resolved)
    _caller_identity.set(bound)
    return bound


def apply_turn_context(adapter: Any, ephemeral_system_prompt: Optional[str], session_id: Optional[str]) -> Optional[str]:
    try:
        required = identity_required(adapter)
    except PortalConfigError as exc:
        raise PortalTurnRefused("portal profile config is unreadable") from exc
    if not required:
        return ephemeral_system_prompt
    caller = current_caller()
    if caller is None:
        raise PortalTurnRefused("scoped turn has no caller identity")
    token = f"{caller.employee_id}:{session_id or ''}"
    if _turn_injected.get() == token:
        return ephemeral_system_prompt
    parts: list[str] = []
    policy = build_policy_bridge_context(adapter, caller)
    if policy:
        parts.append(policy)
    if session_id:
        from gateway.platforms.api_server_artifacts import artifact_root_for_session, artifact_turn_instruction
        root = artifact_root_for_session(adapter, caller.employee_id, session_id)
        from gateway.portal_dm_parity import parity_enabled, parity_turn_instruction
        from gateway.portal_turn_scope import current_portal_turn_scope, portal_scratch_root
        scope = current_portal_turn_scope()
        if parity_enabled():
            artifact_id = scope.artifact_session_id if scope is not None else artifact_session_id_for(None, session_id)
            scratch = scope.scratch_root if scope is not None else portal_scratch_root(caller.employee_id, artifact_id)
            parts.append(parity_turn_instruction(scope.artifact_root if scope is not None else root, scratch))
        else:
            parts.append(artifact_turn_instruction(root))
    if ephemeral_system_prompt:
        parts.append(ephemeral_system_prompt)
    _turn_injected.set(token)
    return "\n\n".join(parts) if parts else ephemeral_system_prompt


def listing_fetch_window(adapter: Any, limit: int, offset: int) -> tuple[int | None, int]:
    try:
        required = identity_required(adapter)
    except PortalConfigError:
        return None, 0
    if required:
        return None, 0
    return limit, offset


def paginate_owned_sessions(
    adapter: Any, sessions: list[dict[str, Any]], limit: int, offset: int,
) -> list[dict[str, Any]]:
    owned = filter_owned_sessions(adapter, sessions)
    try:
        required = identity_required(adapter)
    except PortalConfigError:
        return []
    if not required:
        return owned
    return owned[offset:offset + limit]


def session_id_owned_by_caller(adapter: Any, session_id: str) -> bool:
    try:
        if not identity_required(adapter):
            return True
    except PortalConfigError:
        return False
    store = adapter._store_beside(adapter._ensure_store())
    if store is None:
        return False
    session = store.sessions.get(session_id)
    if session is None:
        return False
    row = {"user_id": session.user_id, "model_config": dict(session.model_config or {})}
    return session_visible_to_caller(adapter, row)


def run_session_id(adapter: Any, run_id: str) -> str:
    status = getattr(adapter, "_run_statuses", {}).get(run_id) or {}
    session_id = str(status.get("session_id") or "")
    if session_id:
        return session_id
    store = getattr(adapter, "_run_idempotency_store", None)
    lookup = getattr(store, "session_id_for_run", None)
    if callable(lookup):
        return str(lookup(run_id) or "")
    return ""


def run_visible_to_caller(adapter: Any, run_id: str) -> bool:
    try:
        if not identity_required(adapter):
            return True
    except PortalConfigError:
        return False
    session_id = run_session_id(adapter, run_id)
    if not session_id:
        return False
    return session_id_owned_by_caller(adapter, session_id)


def deny_unsafe_scoped_fork(adapter: Any, fork_id: str):
    """Refuse an unsafe fork id before the row exists. None when the fork may proceed."""
    from gateway.platforms.api_server import _error_response
    try:
        if not identity_required(adapter):
            return None
    except PortalConfigError:
        return _error_response("Portal profile config is unreadable", 503, code="portal_config_unavailable")
    if portal_session_id_ok(fork_id):
        return None
    return _error_response("Invalid session ID", 400, code="invalid_session_id")


def portal_session_id_ok(session_id: str) -> bool:
    return bool(session_id) and _SESSION_ID_RE.fullmatch(session_id) is not None and ".." not in session_id


async def create_owned_session(adapter: Any, *, session_id: str, source: str, model_name: Optional[str],
                               model_config: Optional[dict[str, Any]], system_prompt: Optional[str],
                               title: Any) -> Optional[Any]:
    """Create a caller-owned session when identity scoping is on; None keeps the default path."""
    try:
        required = identity_required(adapter)
    except PortalConfigError:
        from gateway.platforms.api_server import _error_response
        return _error_response("Portal profile config is unreadable", 503, code="portal_config_unavailable")
    owner = bind_session_owner_kwargs(adapter)
    if not required:
        return None
    if not owner:
        from gateway.platforms.api_server import _error_response
        return _error_response("Missing caller identity", 401, code="caller_identity_required")
    from aiohttp import web
    from gateway.platforms.api_server import (
        CanonicalTitleLocked, RetiredSessionError, SessionExists, TitleConflict, _error_response, _session_row)
    from gateway.platforms.api_server_artifacts import ensure_session_artifact_root
    if not portal_session_id_ok(session_id):
        return _error_response("Invalid session ID", 400, code="invalid_session_id")
    store = adapter._store_beside(await adapter._ensure_store_async())
    if store is None:
        return adapter._session_db_unavailable()
    sessions = store.aio.sessions
    caller = current_caller()
    config = portal_owner_config(
        owner["user_id"], session_id, model_config,
        mattermost_user_id=caller.mattermost_user_id if caller is not None else "")
    try:
        created = await sessions.create_exclusive(
            SessionId(session_id), source=source, model=model_name, model_config=config,
            system_prompt=system_prompt, title=None if title is None else str(title),
            user_id=owner["user_id"])
    except SessionExists as exc:
        return _error_response(f"{exc}: {session_id}", 409, code=exc.code)
    except RetiredSessionError:
        return _error_response(
            f"Session was deleted; its id cannot be reused: {session_id}", 409, code="session_deleted")
    except (TitleConflict, CanonicalTitleLocked, ValueError) as exc:
        return _error_response(_public_title_error(exc), 400, code="invalid_title")
    ensure_session_artifact_root(owner["user_id"], session_id)
    session = _session_row(created) if created is not None else {"id": session_id, "user_id": owner["user_id"]}
    return _web().json_response(
        {"object": "hermes.session", "session": adapter._session_response(session)}, status=201)


async def deny_foreign_run(adapter: Any, run_id: str):
    try:
        required = identity_required(adapter)
    except PortalConfigError:
        required = True
    if not required:
        return None
    if run_visible_to_caller(adapter, run_id):
        return None
    from gateway.platforms.api_server import _openai_error
    from aiohttp import web
    return _web().json_response(_openai_error(f"Run not found: {run_id}", code="run_not_found"), status=404)


def prepare_scoped_run(adapter: Any, session_id: Optional[str], instructions: Optional[str]) -> tuple[Optional[str], Optional[str], Optional[Any]]:
    """Bind a scoped run to an owned session and inject policy. ``(session_id, prompt, error)``."""
    try:
        required = identity_required(adapter)
    except PortalConfigError:
        from gateway.platforms.api_server import _openai_error
        from aiohttp import web
        return None, instructions, _web().json_response(
            _openai_error("Portal profile config is unreadable", code="portal_config_unavailable"), status=503)
    if not required:
        return session_id, instructions, None
    if not session_id or not session_id_owned_by_caller(adapter, str(session_id)):
        from gateway.platforms.api_server import _openai_error
        from aiohttp import web
        status = 400 if not session_id else 404
        code = "session_required" if not session_id else "session_not_found"
        message = "session_id is required" if not session_id else f"Session not found: {session_id}"
        return None, instructions, _web().json_response(_openai_error(message, code=code), status=status)
    try:
        prompt = apply_turn_context(adapter, instructions, str(session_id))
    except PortalTurnRefused:
        from gateway.platforms.api_server import _openai_error
        from aiohttp import web
        return None, instructions, _web().json_response(
            _openai_error("Caller identity required", code="caller_identity_required"), status=401)
    return str(session_id), prompt, None


async def bind_internal_wake_caller(adapter: Any, session_id: str) -> None:
    try:
        required = identity_required(adapter)
    except PortalConfigError as exc:
        raise PortalTurnRefused("portal profile config is unreadable") from exc
    if not required:
        return
    store = adapter._store_beside(await adapter._ensure_store_async())
    if store is None:
        raise PortalTurnRefused("portal session store unavailable")
    session = await store.aio.sessions.get(session_id)
    row = None if session is None else {"user_id": session.user_id, "model_config": dict(session.model_config or {})}
    bind_caller_from_session(adapter, row)


def session_portal_employee(adapter: Any, session_id: Optional[str]) -> str:
    """Employee id from the session marker, walking parents. Empty when unmarked."""
    if not session_id:
        return ""
    store = adapter._ensure_store()
    if store is None:
        return ""
    from tools.session_search_portal import employee_for_session
    return employee_for_session(store, str(session_id))


def scoped_portal_toolsets(user_config: dict[str, Any], *, activate: bool = False) -> list[str]:
    """Default-deny portal toolsets. An explicit api_server list may only narrow them."""
    from hermes_cli.tools_config import _platform_toolsets_explicitly_saved
    from tools.portal_allowlist import activate_portal_allowlist, company_reads_enabled
    from tools.toolsets import _get_platform_tools

    if activate:
        activate_portal_allowlist(user_config)
    allowed = ["web", "todo", "session_search", "portal_artifacts"]
    if company_reads_enabled(user_config):
        allowed.append("portal_company_reads")
    if _platform_toolsets_explicitly_saved(user_config, "api_server"):
        explicit = set(_get_platform_tools(user_config, "api_server"))
        allowed = [name for name in allowed if name in explicit]
    return allowed


def _marker_unresolved(adapter: Any, session_id: Optional[str]) -> bool:
    store = adapter._ensure_store()
    if store is None:
        return True
    if not session_id:
        return True
    from tools.session_search_portal import employee_for_session
    if store.sessions.get(str(session_id)) is None:
        return True
    return not employee_for_session(store, str(session_id))


def portal_agent_limits(adapter: Any, user_config: dict[str, Any], session_id: Optional[str]) -> tuple[list[str], bool, Any]:
    """``(enabled_toolsets, skip_memory, memory_manager)`` for an api_server agent.

    A portal-marked session uses the default-deny portal tool allowlist.
    ``platform_toolsets.api_server`` may only narrow that list. Memory stays off. If the profile or caller is scoped and the marker cannot be
    resolved, apply those limits from the bound caller or refuse the turn.
    Unmarked sessions on an unscoped profile keep the api_server toolsets and
    the session memory checkout.
    """
    from tools.toolsets import _get_platform_tools
    try:
        scoped = identity_required(adapter)
    except PortalConfigError as exc:
        raise PortalTurnRefused("portal profile config is unreadable") from exc
    caller = current_caller()
    employee = session_portal_employee(adapter, session_id)
    if employee or ((scoped or caller is not None) and _marker_unresolved(adapter, session_id)):
        if not employee and caller is None:
            raise PortalTurnRefused("portal session owner could not be resolved")
        from tools.session_search_portal import remember_session_owner
        remember_session_owner(session_id, employee or portal_session_user_id())
        from gateway.portal_dm_parity import parity_enabled
        if parity_enabled(user_config):
            from gateway.portal_dm_parity import parity_toolsets
            caller_id = (caller.mattermost_user_id if caller is not None else "") or ""
            return parity_toolsets(user_config, caller_id), True, None
        return scoped_portal_toolsets(user_config), True, None
    from tools.portal_allowlist import clear_portal_allowlist
    clear_portal_allowlist()
    return (
        sorted(_get_platform_tools(user_config, "api_server")),
        False,
        adapter._memory_sessions.checkout(session_id),
    )


def reject_scoped_previous_response(adapter: Any, body: Any):
    """Reject ``previous_response_id`` while caller-identity scoping is on."""
    if not isinstance(body, dict) or not body.get("previous_response_id"):
        return None
    try:
        required = identity_required(adapter)
    except PortalConfigError:
        from gateway.platforms.api_server import _openai_error
        return _web().json_response(
            _openai_error("Portal profile config is unreadable", code="portal_config_unavailable"), status=503)
    if not required:
        return None
    from gateway.platforms.api_server import _openai_error
    return _web().json_response(
        _openai_error(
            "previous_response_id is not accepted while caller identity is required",
            code="previous_response_id_rejected"),
        status=400)


async def handle_fork_session(adapter: Any, request: Any) -> Any:
    """Fork a session. Scoped forks write the title in the same insert as the row."""
    from contextlib import suppress
    import re
    import time
    import uuid

    from gateway.platforms.api_server import _error_response, _session_row
    from persistence.conversation.messages import NewMessage, ReplaceMode
    from persistence.conversation.sessions import NewSession, SessionLineageKind

    source_id = request.match_info["session_id"]
    source, err = await adapter._get_existing_session_or_404(source_id)
    if err or source is None:
        return err or _error_response(f"Session not found: {source_id}", 404, code="session_not_found")
    body, err = await adapter._read_json_body(request)
    if err:
        return err
    store = adapter._store_beside(await adapter._ensure_store_async())
    sessions = store.aio.sessions
    fork_id = str(body.get("id") or body.get("session_id") or f"api_{int(time.time())}_{uuid.uuid4().hex[:8]}").strip()
    if not fork_id or re.search(r"[\r\n\x00]", fork_id):
        return _error_response("Invalid session ID", 400, code="invalid_session_id")
    if (fork_err := deny_unsafe_scoped_fork(adapter, fork_id)) is not None:
        return fork_err
    if await sessions.get(fork_id) is not None:
        return _error_response(f"Session already exists: {fork_id}", 409, code="session_exists")

    try:
        scoped = identity_required(adapter)
    except PortalConfigError:
        return _error_response("Portal profile config is unreadable", 503, code="portal_config_unavailable")

    title = body.get("title")
    explicit_title = title is not None
    if title is None:
        base = source.get("title") or "fork"
        title = f"{base} fork"
        with suppress(Exception):
            title = await sessions.next_title_in_lineage(base)

    if scoped:
        fields = portal_fork_fields(adapter, source, fork_id)
        config = dict(fields.get("model_config") or {})
        config["_branched_from"] = source_id
        base = source.get("title") or "fork"
        attempt = str(title)
        created = False
        last_title_error: Optional[BaseException] = None
        for suffix in range(2, 40):
            try:
                await sessions.create_exclusive(
                    SessionId(fork_id), source="api_server", model=source.get("model"),
                    model_config=config, system_prompt=source.get("system_prompt"),
                    title=attempt, user_id=fields.get("user_id"))
                created = True
                break
            except Exception as exc:
                from gateway.platforms.api_server import CanonicalTitleLocked, SessionExists, TitleConflict
                if isinstance(exc, SessionExists):
                    return _error_response(f"{exc}: {fork_id}", 409, code=exc.code)
                if isinstance(exc, (TitleConflict, CanonicalTitleLocked, ValueError)):
                    last_title_error = exc
                    if explicit_title or suffix == 39:
                        return _error_response(_public_title_error(exc), 400, code="invalid_title")
                    attempt = f"{base} #{suffix}"
                    continue
                raise
        if not created:
            return _error_response(_public_title_error(last_title_error or ValueError("Title is already in use")), 400, code="invalid_title")
        await sessions.create(NewSession(
            session_id=SessionId(fork_id), source="api_server", model=source.get("model"),
            system_prompt=source.get("system_prompt"), parent_session_id=SessionId(source_id),
            lineage_kind=SessionLineageKind.BRANCH, user_id=fields.get("user_id"),
            model_config=config))
    else:
        await sessions.create(NewSession(
            session_id=SessionId(fork_id), source="api_server", model=source.get("model"),
            system_prompt=source.get("system_prompt"), parent_session_id=SessionId(source_id),
            lineage_kind=SessionLineageKind.BRANCH, **portal_fork_fields(adapter, source, fork_id)))

    await sessions.end(source_id, "branched")
    rows = await store.aio.messages.read_transcript(source_id)
    await store.aio.messages.replace_transcript(
        fork_id, [NewMessage.from_live(row.as_wire_row()) for row in rows], ReplaceMode.DESTRUCTIVE)
    if not scoped:
        try:
            await sessions.set_title(fork_id, str(title))
        except ValueError as exc:
            return _error_response(_public_title_error(exc), 400, code="invalid_title")
    fork = _session_row(found) if (found := await sessions.get(fork_id)) else {
        "id": fork_id, "parent_session_id": source_id}
    return _web().json_response(
        {"object": "hermes.session", "session": adapter._session_response(fork)}, status=201)
