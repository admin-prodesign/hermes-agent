"""PD One gateway unit and live state on legacy vs multiplex nemo hosts.

Multiplex is on when ``gateway_migration.json`` exists or top-level
``served_profiles`` includes ``pdone``. Live state then lives in the top-level
``gateway_state.json``; leftover ``profiles/pdone/gateway_state.json`` is stale.
The deploy helpers in ``scripts/deploy/nemo/multiplex.py`` use the same files.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hermes_constants import get_default_hermes_root

PDONE_PROFILE = "pdone"
SHARED_GATEWAY_UNIT = "hermes-gateway.service"
LEGACY_PDONE_GATEWAY_UNIT = "hermes-gateway-pdone.service"
MIGRATION_FILE = "gateway_migration.json"
STATE_FILE = "gateway_state.json"


def hermes_root() -> Path:
    """Top-level Hermes home, even when ``HERMES_HOME`` is the pdone profile."""
    return get_default_hermes_root().expanduser()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _served_names(raw: Any) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        return None
    names: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            names.append(item.strip())
        elif isinstance(item, dict):
            label = item.get("profile") or item.get("name") or item.get("profile_id")
            if label:
                names.append(str(label).rstrip("/").rsplit("/", 1)[-1])
    return tuple(dict.fromkeys(names))


def load_top_level_gateway_state(root: Path | None = None) -> dict[str, Any]:
    return _read_json((root or hermes_root()) / STATE_FILE)


def pdone_is_multiplexed(root: Path | None = None) -> bool:
    home = root or hermes_root()
    if (home / MIGRATION_FILE).is_file():
        return True
    served = _served_names(load_top_level_gateway_state(home).get("served_profiles"))
    return bool(served) and PDONE_PROFILE in served


def pdone_gateway_unit(root: Path | None = None) -> str:
    if pdone_is_multiplexed(root):
        return SHARED_GATEWAY_UNIT
    return LEGACY_PDONE_GATEWAY_UNIT


def pdone_served(state: dict[str, Any]) -> bool:
    served = _served_names(state.get("served_profiles"))
    return bool(served) and PDONE_PROFILE in served


def pdone_mattermost_state(state: dict[str, Any]) -> str:
    plats = state.get("platforms")
    if not isinstance(plats, dict):
        return ""
    mattermost = plats.get(f"{PDONE_PROFILE}:mattermost")
    if isinstance(mattermost, dict):
        return str(mattermost.get("state") or "")
    if isinstance(mattermost, str):
        return mattermost
    return ""
