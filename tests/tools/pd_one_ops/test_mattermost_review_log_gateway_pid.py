"""PD One review-log gateway PID lookup in legacy and multiplex modes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

PD_ONE_OPS = Path(__file__).resolve().parents[3] / "tools" / "pd_one_ops"


@pytest.fixture
def review_part0(monkeypatch):
    monkeypatch.syspath_prepend(str(PD_ONE_OPS))
    from tools.pd_one_ops import mattermost_review_log_part0

    return mattermost_review_log_part0


def _home(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "hermes"
    (home / "profiles" / "pdone").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return home


def test_legacy_gateway_pid_queries_pdone_unit(review_part0, tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    seen: list[str] = []

    def fake_run(argv, **kwargs):
        seen.append(argv[3])
        return subprocess.CompletedProcess(argv, 0, "0\n", "")

    monkeypatch.setattr(review_part0.subprocess, "run", fake_run)
    monkeypatch.setattr(review_part0.Path, "iterdir", lambda self: iter(()))
    assert review_part0.gateway_pid() is None
    assert seen == ["hermes-gateway-pdone.service"]


def test_multiplex_gateway_pid_queries_shared_unit(review_part0, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    (home / "gateway_migration.json").write_text(
        json.dumps({"version": 1, "secondaries": [{"profile": "pdone"}]}),
        encoding="utf-8",
    )
    seen: list[str] = []

    def fake_run(argv, **kwargs):
        seen.append(argv[3])
        return subprocess.CompletedProcess(argv, 0, "0\n", "")

    monkeypatch.setattr(review_part0.subprocess, "run", fake_run)
    monkeypatch.setattr(review_part0.Path, "iterdir", lambda self: iter(()))
    assert review_part0.gateway_pid() is None
    assert seen == ["hermes-gateway.service"]
