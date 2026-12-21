"""Worker-scheduling tools resolve the live Hermes project, not retired OpenClaw trees."""
from __future__ import annotations

from pathlib import Path

import pytest

import tools.worker_scheduling_execution_tool as execution
from tools.pd_one_ops import pd_one_safe_ops_mcp_part0 as mcp
from tools.pd_one_ops.site_config import profile_root


_PROFILE_ENV = (
    "HERMES_PROFILE_HOME",
    "PD_ONE_PROFILE_HOME",
    "HERMES_PROFILE",
    "HERMES_PROFILE_NAME",
    "PD_ONE_WORKER_SCHEDULING_PROJECT_DIR",
)


@pytest.fixture
def pdone_home(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    profile = home / "profiles" / "pdone"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    for name in _PROFILE_ENV:
        monkeypatch.delenv(name, raising=False)
    return profile


def test_scheduler_project_defaults_to_hermes_profile_projects(pdone_home):
    resolved = mcp.SCHEDULER_PROJECT()
    assert resolved == Path(profile_root()) / "projects" / "automatic-worker-scheduling"
    assert "legacy-openclaw" not in resolved.parts
    assert ".openclaw" not in resolved.parts


def test_scheduler_project_honors_env_override(pdone_home, tmp_path, monkeypatch):
    override = tmp_path / "custom-scheduler"
    monkeypatch.setenv("PD_ONE_WORKER_SCHEDULING_PROJECT_DIR", str(override))
    assert mcp.SCHEDULER_PROJECT() == override


def test_worker_output_dir_allows_profile_tmp_and_rejects_legacy_workspace_tmp(pdone_home):
    allowed = pdone_home / "tmp" / "worker-scheduling-mcp" / "run"
    approved = mcp._approved_output_dir(str(allowed), "preflight")
    assert approved == allowed

    retired = pdone_home / "legacy-openclaw" / "workspace" / "tmp" / "shift-scheduler"
    with pytest.raises(ValueError, match="approved PD One tmp/scheduler receipt roots"):
        mcp._approved_output_dir(str(retired), "preflight")


def test_execution_tool_defaults_to_hermes_profile_projects(pdone_home):
    resolved = execution._project_dir()
    assert resolved == Path(profile_root()) / "projects" / "automatic-worker-scheduling"
    assert "legacy-openclaw" not in resolved.parts
    assert ".openclaw" not in resolved.parts


def test_execution_tool_honors_env_override(pdone_home, tmp_path, monkeypatch):
    override = tmp_path / "custom-scheduler"
    monkeypatch.setenv("PD_ONE_WORKER_SCHEDULING_PROJECT_DIR", str(override))
    assert execution._project_dir() == override
