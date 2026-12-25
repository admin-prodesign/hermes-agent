"""Supervisor gateway unit mapping in legacy and multiplex modes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from scripts import hermes_autonomous_supervisor as supervisor

PDONE = "pdone"
SHARED = "hermes-gateway.service"
LEGACY_PDONE = "hermes-gateway-pdone.service"


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "hermes"
    (home / "profiles" / PDONE).mkdir(parents=True)
    return home


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _migration(home: Path) -> None:
    _write_json(home / "gateway_migration.json", {
        "version": 1,
        "default": {"profile": "default", "home": str(home)},
        "secondaries": [{"profile": PDONE, "home": str(home / "profiles" / PDONE)}],
    })


def _live_mux_state(home: Path, *, served: list[str] | None = None, gateway_state: str = "running") -> None:
    stamp = datetime.now(UTC).isoformat()
    _write_json(home / "gateway_state.json", {
        "gateway_state": gateway_state,
        "pid": 4100,
        "updated_at": stamp,
        "served_profiles": served if served is not None else ["default", PDONE],
        "platforms": {
            "webhook": {"state": "connected", "updated_at": stamp},
            "pdone:mattermost": {"state": "connected", "updated_at": stamp},
        },
    })


def _stale_pdone_state(home: Path) -> None:
    _write_json(home / "profiles" / PDONE / "gateway_state.json", {
        "gateway_state": "stopped",
        "updated_at": "2000-01-01T00:00:00+00:00",
        "platforms": {"mattermost": {"state": "fatal", "updated_at": "2000-01-01T00:00:00+00:00"}},
    })


def _legacy_states(home: Path) -> None:
    stamp = datetime.now(UTC).isoformat()
    _write_json(home / "gateway_state.json", {
        "gateway_state": "running",
        "updated_at": stamp,
        "platforms": {"webhook": {"state": "connected", "updated_at": stamp}},
    })
    _write_json(home / "profiles" / PDONE / "gateway_state.json", {
        "gateway_state": "running",
        "updated_at": stamp,
        "platforms": {"mattermost": {"state": "connected", "updated_at": stamp}},
    })


def test_legacy_supervisor_keeps_per_profile_units(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _legacy_states(home)
    assert supervisor.gateway_unit_for_scope("default", home) == SHARED
    assert supervisor.gateway_unit_for_scope(PDONE, home) == LEGACY_PDONE
    assert supervisor.unique_gateway_units(home=home) == [SHARED, LEGACY_PDONE]
    runtime = supervisor.read_gateway_runtime_state(PDONE, home)
    assert runtime["platforms"]["mattermost"]["state"] == "connected"


def test_multiplex_supervisor_maps_pdone_to_shared_unit_once(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    _live_mux_state(home)
    _stale_pdone_state(home)
    assert supervisor.gateway_unit_for_scope("default", home) == SHARED
    assert supervisor.gateway_unit_for_scope(PDONE, home) == SHARED
    assert supervisor.unique_gateway_units(home=home) == [SHARED]
    runtime = supervisor.read_gateway_runtime_state(PDONE, home)
    assert runtime["gateway_state"] == "running"
    assert "pdone" in runtime["served_profiles"]
    assert runtime["platforms"]["pdone:mattermost"]["state"] == "connected"


def test_served_profiles_detect_multiplex_without_migration_file(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _live_mux_state(home)
    assert supervisor.gateway_unit_for_scope(PDONE, home) == SHARED
    assert supervisor.unique_gateway_units(home=home) == [SHARED]


def test_read_gateway_info_queries_mapped_unit(tmp_path: Path, monkeypatch) -> None:
    home = _home(tmp_path)
    _migration(home)
    _live_mux_state(home)
    seen: list[str] = []

    def fake_run(argv, **kwargs):
        seen.append(argv[3])
        class Proc:
            stdout = "ActiveState=active\nActiveEnterTimestamp=Fri 2026-12-25 04:00:00 UTC\n"
        return Proc()

    monkeypatch.setattr(supervisor.subprocess, "run", fake_run)
    info = supervisor.read_gateway_info(PDONE, home=home)
    assert seen == [SHARED]
    assert info["unit"] == SHARED
    assert info["state"] == "active"
    assert info["gateway_state"] == "running"


def test_legacy_read_gateway_info_queries_pdone_unit(tmp_path: Path, monkeypatch) -> None:
    home = _home(tmp_path)
    _legacy_states(home)
    seen: list[str] = []

    def fake_run(argv, **kwargs):
        seen.append(argv[3])
        class Proc:
            stdout = "ActiveState=active\nActiveEnterTimestamp=n/a\n"
        return Proc()

    monkeypatch.setattr(supervisor.subprocess, "run", fake_run)
    info = supervisor.read_gateway_info(PDONE, home=home)
    assert seen == [LEGACY_PDONE]
    assert info["unit"] == LEGACY_PDONE
    assert info["gateway_state"] == "running"


def test_multiplex_stopped_gateway_is_not_treated_as_active(tmp_path: Path, monkeypatch) -> None:
    home = _home(tmp_path)
    _migration(home)
    _live_mux_state(home, gateway_state="stopped")

    def fake_run(argv, **kwargs):
        class Proc:
            stdout = "ActiveState=active\nActiveEnterTimestamp=n/a\n"
        return Proc()

    monkeypatch.setattr(supervisor.subprocess, "run", fake_run)
    info = supervisor.read_gateway_info(PDONE, home=home)
    assert info["unit"] == SHARED
    assert info["state"] == "inactive"
