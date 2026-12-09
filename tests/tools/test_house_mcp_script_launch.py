"""House MCP servers launched as ``python /path/tools/<script>.py`` must reach the real ``mcp`` SDK.

v0.23.6 added ``tools/mcp/``, which shadows the PyPI ``mcp`` package when Python puts the script
directory first on ``sys.path``. These scripts must harden ``sys.path`` before importing the SDK
and must answer initialize + tools/list over stdio when spawned that way.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"

HOUSE_MCP_SCRIPTS: tuple[tuple[str, int], ...] = (
    # MCP_TOOLS (121) plus pd_one_appsheet_row_get, registered beside the catalog.
    ("pd_one_safe_ops_mcp.py", 122),
    ("pd_one_worker_scheduling_mcp.py", 1),
)


def _shadow_probe() -> dict[str, object]:
    """Exercise path-launched import with the same hardening the servers use."""
    script = r"""
import importlib.util
import json
import sys
from pathlib import Path

script_dir = Path(__file__).resolve().parent
repo_root = str(script_dir.parent)

def resolves(entry: str) -> bool:
    if entry in ("", "."):
        try:
            return Path.cwd().resolve() == script_dir
        except OSError:
            return False
    try:
        return Path(entry).resolve() == script_dir
    except OSError:
        return False

if resolves(sys.path[0] if sys.path else ""):
    pass
else:
    sys.path.insert(0, str(script_dir))

before = importlib.util.find_spec("mcp.server") is not None

sys.path[:] = [p for p in sys.path if not resolves(p)]
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)
shadow_pkg = script_dir / "mcp"
if shadow_pkg.is_dir():
    for name, mod in list(sys.modules.items()):
        if name != "mcp" and not name.startswith("mcp."):
            continue
        mod_file = getattr(mod, "__file__", None)
        if not mod_file:
            continue
        try:
            if Path(mod_file).resolve().is_relative_to(shadow_pkg):
                sys.modules.pop(name, None)
        except (OSError, ValueError):
            continue

after = importlib.util.find_spec("mcp.server") is not None
print(json.dumps({"before": before, "after": after, "path0": sys.path[0]}))
"""
    probe = TOOLS / "_house_mcp_shadow_probe.py"
    probe.write_text(script, encoding="utf-8")
    try:
        proc = subprocess.run(
            [sys.executable, str(probe)],
            cwd=ROOT,
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)
    finally:
        probe.unlink(missing_ok=True)


def test_path_launch_can_shadow_mcp_server_before_hardening():
    payload = _shadow_probe()
    assert payload["before"] is False
    assert payload["after"] is True


async def _stdio_handshake(script: Path) -> int:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=[str(script)],
        env=os.environ.copy(),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=45)
            tools = await asyncio.wait_for(session.list_tools(), timeout=45)
            return len(tools.tools)


@pytest.mark.parametrize(("script_name", "expected_tools"), HOUSE_MCP_SCRIPTS)
@pytest.mark.usefixtures("require_mcp_2_sdk")
def test_house_mcp_script_launched_by_path_stdio_handshake(script_name: str, expected_tools: int):
    """Each release MCP entry script lists tools when spawned like Hermes config does."""
    script = TOOLS / script_name
    count = asyncio.run(_stdio_handshake(script.resolve()))
    assert count == expected_tools


@pytest.mark.parametrize("script_name", [name for name, _ in HOUSE_MCP_SCRIPTS])
def test_house_mcp_script_starts_without_python_p_flag(script_name: str):
    script = TOOLS / script_name
    proc = subprocess.run(
        [sys.executable, str(script.resolve())],
        cwd=ROOT,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert "No module named 'mcp" not in proc.stderr, proc.stderr