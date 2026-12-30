"""Opt-in portal-only mode for the default api_server listener.

When ``platforms.api_server.portal_only_profiles`` is set on the listener
profile, the listener binds loopback only and serves named profiles at
``/p/<name>/`` only while that profile has ``require_caller_identity`` on.
The root API, ``/p/default``, and every other profile return 404, apart from
a bare health check.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_BARE_HEALTH = frozenset({"/health", "/v1/health"})


def _portal_only_raw(adapter: Any) -> tuple[bool, Any]:
    extra = dict(getattr(getattr(adapter, "config", None), "extra", None) or {})
    if "portal_only_profiles" not in extra:
        return False, None
    return True, extra.get("portal_only_profiles")


def portal_only_profiles(adapter: Any) -> tuple[str, ...]:
    present, raw = _portal_only_raw(adapter)
    if not present:
        return ()
    if isinstance(raw, str):
        names = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, (list, tuple)):
        names = [str(part).strip() for part in raw]
    else:
        return ()
    return tuple(name for name in names if name and name != "default")


def portal_only_invalid(adapter: Any) -> bool:
    """True when the key is present but names no usable profile."""
    present, _raw = _portal_only_raw(adapter)
    return present and not portal_only_profiles(adapter)


def portal_only_bind_refusal(adapter: Any) -> Optional[str]:
    if portal_only_invalid(adapter):
        return "portal_only_profiles names no valid profile"
    if not portal_only_profiles(adapter):
        return None
    host = str(getattr(adapter, "_host", "") or "").strip().lower()
    if host in _LOOPBACK_HOSTS:
        return None
    return "portal-only api_server listener binds loopback only"


def portal_only_denial(adapter: Any, request: Any) -> Optional[Any]:
    if portal_only_invalid(adapter):
        path = str(getattr(request, "path", "") or "") or "/"
        method = str(getattr(request, "method", "") or "").upper()
        if method == "GET" and path in _BARE_HEALTH:
            return None
        from gateway.platforms.api_server import _error_response
        return _error_response("Not found", 404, code="not_found")
    names = portal_only_profiles(adapter)
    if not names:
        return None
    path = str(getattr(request, "path", "") or "") or "/"
    method = str(getattr(request, "method", "") or "").upper()
    if method == "GET" and path in _BARE_HEALTH:
        return None
    profile = _path_profile(path)
    if profile is None or profile not in names or not _profile_scoping_on(profile):
        from gateway.platforms.api_server import _error_response
        return _error_response("Not found", 404, code="not_found")
    return None


def _path_profile(path: str) -> Optional[str]:
    if not path.startswith("/p/"):
        return None
    parts = path.split("/", 3)
    if len(parts) < 3 or not parts[2]:
        return None
    return parts[2]


def _profile_scoping_on(profile: str) -> bool:
    try:
        from hermes_cli.profiles import get_profile_dir
        from hermes_cli.config_effective import load_user_config_effective
        loaded = load_user_config_effective(
            Path(get_profile_dir(profile)) / "config.yaml", fail_closed=True, backup=False)
    except Exception:
        logger.exception("portal-only listener: profile config unreadable")
        return False
    if not isinstance(loaded, dict):
        return False
    value = _section_value(loaded, "require_caller_identity")
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _section_value(raw: dict[str, Any], key: str) -> Any:
    gateway_raw = raw.get("gateway")
    platforms_raw = raw.get("platforms")
    gateway = gateway_raw if isinstance(gateway_raw, dict) else {}
    platforms = platforms_raw if isinstance(platforms_raw, dict) else {}
    nested_platforms = gateway.get("platforms")
    gateway_platforms = nested_platforms if isinstance(nested_platforms, dict) else {}
    for section in (
        platforms.get("api_server"),
        gateway.get("api_server"),
        gateway_platforms.get("api_server"),
    ):
        if not isinstance(section, dict):
            continue
        if key in section:
            return section.get(key)
        nested = section.get("extra")
        if isinstance(nested, dict) and key in nested:
            return nested.get(key)
    return None
