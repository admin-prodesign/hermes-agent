"""Parity chat/stream forwards controls, reports refusals, and does not stick after a lost turn."""
import os
import subprocess
import sys
from pathlib import Path

from tests.fixtures.child_env import hermes_child_env


def _run(tmp_path, *, gates: bool):
    repo = Path(__file__).resolve().parents[2]
    home, state = tmp_path / "home", tmp_path / "state"
    home.mkdir()
    state.mkdir()
    env = hermes_child_env(("PATH", "LANG", "TZ", "SYSTEMROOT"))
    env.update(
        HOME=str(home), USERPROFILE=str(home), HERMES_HOME=str(state), PYTHONPATH=str(repo),
        GATEWAY_ALLOW_ALL_USERS="true", PARITY_GATES="1" if gates else "0",
        HERMES_EXEC_ASK="1",
    )
    result = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "fixtures" / "portal_parity_stream_peer.py")],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=120, check=False)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert (state / "receipt.json").is_file() or not gates


def test_parity_chat_stream_answers_approval_and_clarify(tmp_path):
    _run(tmp_path, gates=True)
    assert (tmp_path / "state" / "receipt.json").is_file()


def test_parity_chat_stream_reports_missing_host_gates(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    home, state = tmp_path / "home", tmp_path / "state"
    home.mkdir()
    state.mkdir()
    env = hermes_child_env(("PATH", "LANG", "TZ", "SYSTEMROOT"))
    env.update(
        HOME=str(home), USERPROFILE=str(home), HERMES_HOME=str(state), PYTHONPATH=str(repo),
        GATEWAY_ALLOW_ALL_USERS="true", PARITY_GATES="0", HERMES_EXEC_ASK="1",
    )
    result = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "fixtures" / "portal_parity_stream_peer.py")],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=120, check=False)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
