"""Scoped portal turns stay bound on the session-authority path, including a cached agent."""
import os
import subprocess
import sys
from pathlib import Path

from tests.fixtures.child_env import hermes_child_env


def test_session_authority_portal_turns_keep_scope_on_a_cached_agent(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    home, state = tmp_path / "home", tmp_path / "state"
    home.mkdir()
    state.mkdir()
    env = hermes_child_env(("PATH", "LANG", "TZ", "SYSTEMROOT"))
    env.update(
        HOME=str(home), USERPROFILE=str(home), HERMES_HOME=str(state), PYTHONPATH=str(repo),
        GATEWAY_ALLOW_ALL_USERS="true",
    )
    result = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "fixtures" / "portal_authority_peer.py")],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=120, check=False)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert (state / "receipt.json").is_file()
