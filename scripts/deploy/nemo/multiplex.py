"""Detect a multiplexed host gateway and resolve per-profile deploy targets.

After ``hermes gateway migrate --multiplex``, named profiles such as ``pdone``
are served by ``hermes-gateway.service``. Live status lives in the top-level
``gateway_state.json`` (``served_profiles``, ``<profile>:<platform>`` adapter
keys) and the control socket is ``<home>/gateway.sock``. A leftover
``profiles/<name>/gateway_state.json`` is stale and must not be trusted.

Detection, in order: ``deploy.multiplex`` / ``deploy.cutover.multiplex`` in
``<home>/config.yaml`` (explicit false keeps the per-profile units), then
``gateway_migration.json``, then a live ``served_profiles`` list that names a
secondary. ``deploy.gateway_units`` and ``deploy.cutover.gateway_units`` map
profiles to units; CLI ``--gateway-unit`` still wins over those.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.deploy.nemo.layout import TOP_LEVEL_PROFILE_ALIASES, profile_home

MIGRATION_FILE = "gateway_migration.json"
STATE_FILE = "gateway_state.json"
SHARED_GATEWAY_UNIT = "hermes-gateway.service"
SHARED_GATEWAY_PORT = 8644
PDONE_INGRESS_PORT = 8646
_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _load_deploy(home: Path) -> dict[str, Any]:
    path = home / "config.yaml"
    if not path.is_file():
        return {}
    try:
        from utils import fast_safe_load

        data = fast_safe_load(path.read_text(encoding="utf-8-sig"))
    except (ImportError, OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    deploy = data.get("deploy")
    return deploy if isinstance(deploy, dict) else {}


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
    return None


def canonical_profile(name: str) -> str:
    return "default" if name in TOP_LEVEL_PROFILE_ALIASES else name


def _profile_names(raw: Any) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        return None
    names: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            names.append(canonical_profile(item.strip()))
        elif isinstance(item, dict):
            label = item.get("profile") or item.get("name") or item.get("profile_id")
            if label:
                text = str(label).rstrip("/").rsplit("/", 1)[-1]
                names.append(canonical_profile(text))
    return tuple(dict.fromkeys(names))


def migration_record(home: Path) -> dict[str, Any]:
    return _read_json(home / MIGRATION_FILE)


def migration_profiles(home: Path) -> tuple[str, ...]:
    record = migration_record(home)
    if not record:
        return ()
    names: list[str] = ["default"]
    default = record.get("default")
    if isinstance(default, dict) and default.get("profile"):
        names.append(canonical_profile(str(default["profile"])))
    for item in record.get("secondaries") or []:
        if isinstance(item, dict) and item.get("profile"):
            names.append(canonical_profile(str(item["profile"])))
        elif isinstance(item, str) and item.strip():
            names.append(canonical_profile(item.strip()))
    return tuple(dict.fromkeys(names))


def live_served_profiles(home: Path) -> tuple[str, ...] | None:
    return _profile_names(_read_json(home / STATE_FILE).get("served_profiles"))


def explicit_multiplex(home: Path) -> bool | None:
    deploy = _load_deploy(home)
    flag = _as_bool(deploy.get("multiplex"))
    if flag is not None:
        return flag
    cutover = deploy.get("cutover")
    if isinstance(cutover, dict):
        return _as_bool(cutover.get("multiplex"))
    return None


def multiplex_active(home: Path) -> bool:
    """True when this home's default gateway serves (or is migrating) named profiles."""
    flag = explicit_multiplex(home)
    if flag is not None:
        return flag
    if migration_record(home):
        return True
    served = live_served_profiles(home)
    return bool(served) and any(name not in TOP_LEVEL_PROFILE_ALIASES and name != "default" for name in served)


def profile_is_multiplexed(home: Path, profile: str) -> bool:
    """True when ``profile`` is served by the shared default gateway."""
    if canonical_profile(profile) == "default":
        return multiplex_active(home)
    if not multiplex_active(home):
        return False
    served = live_served_profiles(home)
    if served is not None:
        return canonical_profile(profile) in served or profile in served
    migrated = migration_profiles(home)
    if migrated:
        return canonical_profile(profile) in migrated or profile in migrated
    return True


def _unit_map(raw: Any) -> dict[str, str]:
    found: dict[str, str] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if str(key).strip() and str(value).strip():
                found[str(key).strip()] = str(value).strip()
        return found
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and "=" in item:
                key, _, value = item.partition("=")
                if key.strip() and value.strip():
                    found[key.strip()] = value.strip()
            elif isinstance(item, dict):
                profile = item.get("profile") or item.get("name")
                unit = item.get("unit") or item.get("gateway_unit")
                if profile and unit:
                    found[str(profile).strip()] = str(unit).strip()
    return found


def config_gateway_units(home: Path) -> dict[str, str]:
    deploy = _load_deploy(home)
    found = _unit_map(deploy.get("gateway_units"))
    cutover = deploy.get("cutover")
    if isinstance(cutover, dict):
        found.update(_unit_map(cutover.get("gateway_units")))
    return found


def merged_gateway_units(home: Path, cli: dict[str, str] | None = None) -> dict[str, str]:
    """Config unit map, then CLI ``--gateway-unit`` overrides."""
    found = config_gateway_units(home)
    if cli:
        found.update(cli)
    return found


def legacy_gateway_unit(profile: str) -> str:
    if profile in TOP_LEVEL_PROFILE_ALIASES:
        return SHARED_GATEWAY_UNIT
    return f"hermes-gateway-{profile}.service"


def gateway_unit_name(profile: str, overrides: dict[str, str] | None = None,
                      home: Path | None = None) -> str:
    if overrides and profile in overrides:
        return overrides[profile]
    if home is not None:
        mapped = config_gateway_units(home)
        if profile in mapped:
            return mapped[profile]
        if profile_is_multiplexed(home, profile) and profile not in TOP_LEVEL_PROFILE_ALIASES:
            return SHARED_GATEWAY_UNIT
    return legacy_gateway_unit(profile)


def runtime_home(home: Path, profile: str) -> Path:
    """Directory whose ``gateway_state.json`` and ``gateway.sock`` are live for ``profile``."""
    if profile_is_multiplexed(home, profile) and canonical_profile(profile) != "default":
        return home
    return profile_home(home, profile)


def control_home(home: Path, profile: str) -> Path:
    return runtime_home(home, profile)


def profile_platforms(state: dict[str, Any], profile: str) -> dict[str, Any]:
    """Adapter map for ``profile``, with ``<profile>:<platform>`` keys stripped."""
    plats = state.get("platforms")
    if not isinstance(plats, dict):
        return {}
    if canonical_profile(profile) == "default":
        return {key: value for key, value in plats.items()
                if isinstance(key, str) and ":" not in key and isinstance(value, dict)}
    prefix = f"{profile}:"
    own = {key[len(prefix):]: value for key, value in plats.items()
           if isinstance(key, str) and key.startswith(prefix) and isinstance(value, dict)}
    if own:
        return own
    return {key: value for key, value in plats.items()
            if isinstance(key, str) and ":" not in key and isinstance(value, dict)}


def served_profile_ok(state: dict[str, Any], profile: str) -> bool | None:
    """``True``/``False`` when ``served_profiles`` is present; ``None`` when the key is absent."""
    served = _profile_names(state.get("served_profiles"))
    if served is None:
        return None
    return canonical_profile(profile) in served or profile in served


def gateway_unit_cli_args(home: Path, profiles: tuple[str, ...]) -> list[str]:
    """``PROFILE=UNIT`` pairs autodeploy should pass when they differ from legacy names."""
    args: list[str] = []
    overrides = config_gateway_units(home)
    for name in profiles:
        unit = gateway_unit_name(name, overrides or None, home=home)
        if unit != legacy_gateway_unit(name) or name in overrides:
            args.append(f"{name}={unit}")
    return args
