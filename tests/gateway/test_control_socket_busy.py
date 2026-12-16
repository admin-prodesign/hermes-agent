"""The read-only ``busy`` verb: drain counts plus Desktop/TUI turns.

Messaging turn leases never cover a Desktop or TUI session. The verb has to
report those turns, including a legacy ``tui_gateway`` session the drain's
agent count does not hold.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from types import ModuleType, SimpleNamespace

from gateway.control_socket import GatewayControlServer, busy_snapshot, busy_verb
from gateway.run_runtime import managed_turn_count


def _legacy(sessions: dict) -> ModuleType:
    server = ModuleType("tui_gateway.server")
    server._sessions = sessions
    server._sessions_lock = threading.Lock()
    return server


def _install_legacy(sessions: dict):
    previous = sys.modules.get("tui_gateway.server")
    sys.modules["tui_gateway.server"] = _legacy(sessions)
    return previous


def _restore_legacy(previous) -> None:
    if previous is None:
        sys.modules.pop("tui_gateway.server", None)
    else:
        sys.modules["tui_gateway.server"] = previous


def test_busy_snapshot_reports_a_legacy_desktop_turn_the_drain_misses():
    previous = _install_legacy({
        "desk": {"running": True, "source": "desktop"},
        "gui": {"running": True, "source": "gui"},
        "idle": {"running": False, "source": "tui"},
        "chat": {"running": True, "source": "telegram"},
    })
    try:
        runner = SimpleNamespace(
            _drain_work_counts=lambda: (0, 0, 0, 0, 0),
            _running_agents={},
        )
        snap = busy_snapshot(runner)
    finally:
        _restore_legacy(previous)

    assert snap["counts"] == {"agents": 0, "cron": 0, "api": 0, "deferred": 0, "delegations": 0}
    assert snap["desktop_tui"] == 2
    assert snap["desktop_tui_uncovered"] == 2
    assert snap["busy"] is True


def test_an_authority_desktop_turn_is_already_inside_the_drain_count():
    live = SimpleNamespace(
        route="desktop-route",
        source="gui",
        task=SimpleNamespace(done=lambda: False),
        event_stream=SimpleNamespace(execution={"execution_generation": 3}),
    )
    authority = SimpleNamespace(
        sessions={"s": live},
        _managed_workers={},
        _side_agents={},
        _mutation_tasks=set(),
    )
    runner = SimpleNamespace(_running_agents={}, session_authority=authority)
    runner._drain_work_counts = lambda: (managed_turn_count(runner), 0, 0, 0, 0)

    snap = busy_snapshot(runner)

    assert snap["counts"]["agents"] >= 1
    assert snap["desktop_tui"] >= 1
    assert snap["desktop_tui_uncovered"] == 0
    assert snap["busy"] is True


def test_busy_verb_dispatches_the_snapshot(tmp_path):
    previous = _install_legacy({"desk": {"running": True, "source": "tui"}})
    try:
        runner = SimpleNamespace(
            _drain_work_counts=lambda: (0, 0, 0, 0, 0),
            _running_agents={},
        )
        server = GatewayControlServer(
            home=tmp_path, verb_handlers={"busy": lambda: busy_snapshot(runner)},
        )
        raw = json.dumps({"verb": "busy", "id": 3}).encode()
        response = json.loads(server.handle_request_line(raw).decode())
    finally:
        _restore_legacy(previous)

    assert response["ok"] is True
    assert response["id"] == 3
    assert response["result"]["desktop_tui_uncovered"] == 1
    assert response["result"]["busy"] is True


def test_unknown_busy_verb_uses_the_carve_out_error(tmp_path):
    server = GatewayControlServer(home=tmp_path)
    response = json.loads(server.handle_request_line(json.dumps({"verb": "busy"}).encode()).decode())
    assert response["ok"] is False
    assert response["error"] == "unknown verb: 'busy'"


def test_busy_verb_runs_the_snapshot_on_the_gateway_loop():
    runner = SimpleNamespace(
        _drain_work_counts=lambda: (0, 1, 0, 0, 0),
        _running_agents={},
    )

    async def scenario():
        loop = asyncio.get_running_loop()
        return await asyncio.to_thread(busy_verb(runner, loop))

    snap = asyncio.run(scenario())
    assert snap["busy"] is True
    assert snap["counts"]["cron"] == 1
    assert snap["desktop_tui_uncovered"] == 0
