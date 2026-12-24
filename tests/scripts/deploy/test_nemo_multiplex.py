"""Nemo deploy helpers in legacy per-profile gateways and in multiplex mode.

After ``hermes gateway migrate --multiplex``, pdone is served by
``hermes-gateway.service``. Live state is the top-level ``gateway_state.json``
and ``gateway.sock``; leftover files under ``profiles/pdone`` are stale.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts.deploy.nemo.adapter_gate import plan_probes
from scripts.deploy.nemo.autodeploy import Config, cutover_argv
from scripts.deploy.nemo.changes import RESTART
from scripts.deploy.nemo.gate import gateway_busy
from scripts.deploy.nemo.health_targets import socket_profile_homes
from scripts.deploy.nemo.layout import gateway_unit_name
from scripts.deploy.nemo.multiplex import (
    gateway_unit_cli_args, merged_gateway_units, multiplex_active, profile_is_multiplexed,
    runtime_home,
)
from scripts.deploy.nemo.rollout import Restart, plan_stages
from scripts.deploy.nemo.rollout_run import Plan
from scripts.deploy.nemo.runtime_drift import gateway_units
from scripts.deploy.nemo.units import Target, UnitFile
from scripts.deploy.nemo.verify import Expectation, check, expectations
from tests.scripts.deploy.idle_gateway import serve_gateway

PDONE = "pdone"
SHARED = "hermes-gateway.service"
LEGACY_PDONE = "hermes-gateway-pdone.service"


def _now() -> str:
    return datetime.now(UTC).isoformat()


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


def _live_mux_state(home: Path, *, served: list[str] | None = None,
                    platforms: dict[str, str] | None = None, stamp: str | None = None) -> None:
    stamp = stamp or _now()
    plats = platforms or {"webhook": "connected", "pdone:mattermost": "connected", "pdone:line": "connected"}
    _write_json(home / "gateway_state.json", {
        "gateway_state": "running",
        "pid": 4100,
        "updated_at": stamp,
        "served_profiles": served if served is not None else ["default", PDONE],
        "platforms": {name: {"state": state, "updated_at": stamp} for name, state in plats.items()},
    })


def _stale_pdone_state(home: Path) -> None:
    _write_json(home / "profiles" / PDONE / "gateway_state.json", {
        "gateway_state": "running",
        "updated_at": "2000-01-01T00:00:00+00:00",
        "platforms": {"mattermost": {"state": "fatal", "updated_at": "2000-01-01T00:00:00+00:00"}},
    })


def _answer_busy(home: Path) -> None:
    serve_gateway(home)


# ---------------------------------------------------------------- detection / units


def test_legacy_home_keeps_one_unit_per_profile(tmp_path: Path) -> None:
    home = _home(tmp_path)
    assert multiplex_active(home) is False
    assert gateway_unit_name(PDONE, home=home) == LEGACY_PDONE
    assert gateway_unit_name("default", home=home) == SHARED
    assert gateway_unit_name(PDONE) == LEGACY_PDONE
    assert runtime_home(home, PDONE) == home / "profiles" / PDONE


def test_migration_record_maps_pdone_onto_the_shared_unit(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    assert multiplex_active(home) is True
    assert profile_is_multiplexed(home, PDONE) is True
    assert gateway_unit_name(PDONE, home=home) == SHARED
    assert runtime_home(home, PDONE) == home


def test_served_profiles_detect_multiplex_without_a_migration_file(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _live_mux_state(home)
    assert multiplex_active(home) is True
    assert gateway_unit_name(PDONE, home=home) == SHARED


def test_explicit_multiplex_false_keeps_legacy_units(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    (home / "config.yaml").write_text("deploy:\n  multiplex: false\n", encoding="utf-8")
    assert multiplex_active(home) is False
    assert gateway_unit_name(PDONE, home=home) == LEGACY_PDONE


def test_config_and_cli_gateway_unit_overrides(tmp_path: Path) -> None:
    home = _home(tmp_path)
    (home / "config.yaml").write_text(
        "deploy:\n  cutover:\n    gateway_units:\n      pdone: hermes-gateway.service\n",
        encoding="utf-8",
    )
    assert gateway_unit_name(PDONE, home=home) == SHARED
    merged = merged_gateway_units(home, {PDONE: "custom-pdone.service"})
    assert gateway_unit_name(PDONE, merged, home=home) == "custom-pdone.service"


def test_runtime_drift_lists_the_shared_unit_once(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    assert gateway_units((PDONE, "default"), home=home) == [SHARED]
    assert gateway_units((PDONE, "default")) == [LEGACY_PDONE, SHARED]


# ---------------------------------------------------------------- adapter gate


def _target(tmp_path: Path) -> Target:
    release = tmp_path / "release"
    release.mkdir()
    return Target(roots=(str(release),), release=release)


def test_adapter_gate_legacy_reads_the_pdone_unit(tmp_path: Path) -> None:
    home = _home(tmp_path)
    unit_dir = tmp_path / "units"
    unit_dir.mkdir()
    pdone_home = home / "profiles" / PDONE
    (unit_dir / LEGACY_PDONE).write_text(
        f"[Service]\nEnvironment=HERMES_HOME={pdone_home}\nEnvironment=FROM_UNIT=pdone\n",
        encoding="utf-8",
    )
    files = [UnitFile(unit_dir / LEGACY_PDONE, LEGACY_PDONE, True)]
    probes = plan_probes(home, (PDONE,), files, _target(tmp_path))
    assert probes[0].unit == LEGACY_PDONE
    assert probes[0].home == pdone_home
    assert probes[0].env["FROM_UNIT"] == "pdone"


def test_adapter_gate_multiplex_uses_shared_unit_and_pdone_env(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    pdone_home = home / "profiles" / PDONE
    (home / ".env").write_text("DEFAULT_TOKEN=default-secret\n", encoding="utf-8")
    (pdone_home / ".env").write_text("PDONE_TOKEN=pdone-secret\n", encoding="utf-8")
    unit_dir = tmp_path / "units"
    unit_dir.mkdir()
    (unit_dir / SHARED).write_text(
        "[Service]\n"
        f"Environment=HERMES_HOME={home}\n"
        "Environment=FROM_UNIT=shared\n"
        f"EnvironmentFile={home / '.env'}\n",
        encoding="utf-8",
    )
    files = [UnitFile(unit_dir / SHARED, SHARED, True)]
    probes = plan_probes(home, (PDONE, "default"), files, _target(tmp_path))
    by_name = {probe.profile: probe for probe in probes}
    assert by_name[PDONE].unit == SHARED
    assert by_name[PDONE].home == pdone_home
    assert by_name[PDONE].env["HERMES_HOME"] == str(pdone_home)
    assert by_name[PDONE].env["FROM_UNIT"] == "shared"
    assert by_name[PDONE].env["PDONE_TOKEN"] == "pdone-secret"
    assert "DEFAULT_TOKEN" not in by_name[PDONE].env
    assert by_name["default"].home == home
    assert by_name["default"].env.get("DEFAULT_TOKEN") == "default-secret"


def test_adapter_gate_multiplex_falls_back_when_the_pdone_unit_is_gone(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    pdone_home = home / "profiles" / PDONE
    (pdone_home / ".env").write_text("LINE_CHANNEL_TOKEN=from-profile\n", encoding="utf-8")
    probes = plan_probes(home, (PDONE,), [], _target(tmp_path))
    assert probes[0].unit == SHARED
    assert probes[0].home == pdone_home
    assert probes[0].env["HERMES_HOME"] == str(pdone_home)
    assert probes[0].env["LINE_CHANNEL_TOKEN"] == "from-profile"
    assert probes[0].errors == []


# ---------------------------------------------------------------- verify


def test_verify_legacy_still_reads_the_profile_state_file(tmp_path: Path) -> None:
    home = _home(tmp_path)
    stamp = _now()
    _write_json(home / "profiles" / PDONE / "gateway_state.json", {
        "gateway_state": "running", "updated_at": stamp,
        "platforms": {
            "mattermost": {"state": "connected", "updated_at": stamp},
            "line": {"state": "connected", "updated_at": stamp},
        },
    })
    exp = Expectation(PDONE, home / "profiles" / PDONE, ("mattermost", "line"), ())
    since = datetime.fromisoformat(stamp).timestamp() - 1
    assert all(item.ok for item in check(exp, since, connect=lambda *_: True))


def test_verify_multiplex_reads_prefixed_adapters_from_the_top_level_state(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    _live_mux_state(home)
    _stale_pdone_state(home)
    found = expectations(home, (PDONE,), verify_config={PDONE: {"platforms": ["mattermost", "line"]}},
                         platforms={}, ports={}, gate={})
    assert found[0].multiplex is True
    assert found[0].state_home == home
    since = datetime.now(UTC).timestamp() - 5
    checks = check(found[0], since, connect=lambda *_: True)
    assert all(item.ok for item in checks), checks


def test_verify_multiplex_fails_when_pdone_is_not_served(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    _live_mux_state(home, served=["default"])
    exp = Expectation(PDONE, home / "profiles" / PDONE, ("mattermost",), (),
                      state_home=home, multiplex=True)
    failed = [item.detail for item in check(exp, 0.0, connect=lambda *_: True) if not item.ok]
    assert any("served_profiles" in detail for detail in failed)


def test_verify_multiplex_accepts_ingress_8646_or_shared_8644(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    _live_mux_state(home)
    exp = Expectation(PDONE, home / "profiles" / PDONE, (), (8646,),
                      state_home=home, multiplex=True)
    since = datetime.now(UTC).timestamp() - 5

    def only_8646(_host: str, port: int, _timeout: float) -> bool:
        return port == 8646

    def only_8644(_host: str, port: int, _timeout: float) -> bool:
        return port == 8644

    def neither(_host: str, port: int, _timeout: float) -> bool:
        return False

    assert all(item.ok for item in check(exp, since, connect=only_8646))
    assert all(item.ok for item in check(exp, since, connect=only_8644))
    failed = [item.name for item in check(exp, since, connect=neither) if not item.ok]
    assert failed == ["pdone:port 8646"]


# ---------------------------------------------------------------- health / gate sockets


def test_health_sockets_legacy_include_the_pdone_profile_home(tmp_path: Path) -> None:
    home = _home(tmp_path)
    sockets = socket_profile_homes(home, (PDONE, "default"))
    paths = {path.resolve() for _label, path in sockets}
    assert (home / "profiles" / PDONE).resolve() in paths
    assert home.resolve() in paths


def test_health_sockets_multiplex_use_the_shared_control_socket(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    sockets = socket_profile_homes(home, (PDONE, "default"))
    paths = [path.resolve() for _label, path in sockets]
    assert paths == [home.resolve()]


@pytest.mark.platforms("linux", "macos")
def test_gate_legacy_pdone_busy_uses_the_profile_socket(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _answer_busy(home / "profiles" / PDONE)
    assert gateway_busy(home, PDONE) is False
    assert gateway_busy(home, "default") is True


@pytest.mark.platforms("linux", "macos")
def test_gate_multiplex_pdone_busy_uses_the_shared_socket(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    _answer_busy(home)
    assert gateway_busy(home, PDONE) is False
    assert gateway_busy(home, "default") is False


# ---------------------------------------------------------------- rollout


def test_legacy_canary_still_restarts_pdone_after_default() -> None:
    restarts = [Restart(LEGACY_PDONE, True), Restart(SHARED, True)]
    stages = plan_stages(restarts, (PDONE, "default"), canary=True)
    assert [stage.profiles for stage in stages] == [("default",), (PDONE,)]
    assert [item.unit for item in stages[0].restarts] == [SHARED]
    assert [item.unit for item in stages[1].restarts] == [LEGACY_PDONE]


def test_multiplex_rollout_restarts_the_shared_unit_once_and_verifies_both(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    restarts = [Restart(SHARED, True)]
    stages = plan_stages(restarts, (PDONE, "default"), canary=True, home=home)
    assert len(stages) == 1
    assert stages[0].profiles == ("default", PDONE)
    assert [item.unit for item in stages[0].restarts] == [SHARED]

    pdone = Expectation(PDONE, home / "profiles" / PDONE, ("mattermost", "line"), (),
                        state_home=home, multiplex=True)
    default = Expectation("default", home, ("webhook",), ())
    plan = Plan(home, (PDONE, "default"), {}, {PDONE: pdone, "default": default},
                90.0, 2.0, "127.0.0.1", 0.0, False, {PDONE: 180.0, "default": 90.0})
    mapped = plan.gateways()
    assert list(mapped) == [SHARED]
    assert mapped[SHARED].state_home == home
    assert plan._settle_timeout(Restart(SHARED, True)) == 180.0
    assert plan.unit_for(PDONE) == SHARED
    assert plan.unit_for("default") == SHARED


def test_legacy_plan_keeps_separate_gateway_records(tmp_path: Path) -> None:
    home = _home(tmp_path)
    pdone = Expectation(PDONE, home / "profiles" / PDONE, ("line",), ())
    default = Expectation("default", home, ("webhook",), ())
    plan = Plan(home, (PDONE, "default"), {}, {PDONE: pdone, "default": default},
                90.0, 2.0, "127.0.0.1", 0.0, False, {PDONE: 180.0, "default": 90.0})
    mapped = plan.gateways()
    assert mapped[LEGACY_PDONE].profile == PDONE
    assert mapped[SHARED].profile == "default"


# ---------------------------------------------------------------- autodeploy


def test_autodeploy_legacy_cutover_omits_gateway_unit_flags(tmp_path: Path) -> None:
    home = _home(tmp_path)
    cfg = Config(home=home, mirror=tmp_path / "mirror", releases=home / "releases")
    argv = cutover_argv(cfg, "a" * 40, "build", "b" * 40, RESTART)
    assert "--gateway-unit" not in argv
    assert gateway_unit_cli_args(home, cfg.profiles) == []


def test_autodeploy_multiplex_passes_the_shared_unit_mapping(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _migration(home)
    cfg = Config(home=home, mirror=tmp_path / "mirror", releases=home / "releases")
    argv = cutover_argv(cfg, "a" * 40, "build", "b" * 40, RESTART)
    assert argv[argv.index("--gateway-unit") + 1] == f"{PDONE}={SHARED}"


def test_autodeploy_honors_config_gateway_units_without_cli(tmp_path: Path) -> None:
    home = _home(tmp_path)
    (home / "config.yaml").write_text(
        "deploy:\n  gateway_units:\n    pdone: hermes-gateway.service\n",
        encoding="utf-8",
    )
    cfg = Config(home=home, mirror=tmp_path / "mirror", releases=home / "releases")
    argv = cutover_argv(cfg, "a" * 40, "build", None, RESTART)
    assert f"{PDONE}={SHARED}" in argv
