"""Enforce upstream static guards (`footguns` and `install-root`) on fork-owned production trees.

Because upstream `.github/workflows/lint.yml` uses private runners that do not run on this fork,
these checks are wired into pytest so regressions cannot silently land on fork PRs.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from scripts import install_root_lint

REPO = Path(__file__).resolve().parents[2]

FORK_FOOTGUN_TREES = (
    "terminal_backends",
    "tools/mcp",
    "tools/pd_one_ops",
    "plugins/platforms/mattermost",
    "scripts/deploy/nemo",
)

FORK_INSTALL_ROOT_PREFIXES = (
    "tools/pd_one_ops/",
    "terminal_backends/dbus_session_env.py",
    "plugins/platforms/mattermost/",
    "tools/mcp/",
)


def _fork_install_root_regressions(root: Path = REPO) -> list[str]:
    found = install_root_lint.collect(root)
    current = install_root_lint.tally(found)
    baseline = install_root_lint.read_baseline(root / "scripts" / "install_root_lint_baseline.json")
    all_rises = install_root_lint.regressions(current, baseline)
    return [
        rise
        for rise in all_rises
        if any(
            rise.split(": ", 1)[1].startswith(prefix)
            for prefix in FORK_INSTALL_ROOT_PREFIXES
        )
    ]


def test_fork_trees_have_zero_windows_footguns():
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "check-windows-footguns.py"), *FORK_FOOTGUN_TREES],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        "Windows footguns detected in fork-owned trees "
        "(fix encoding='utf-8-sig' on reads or gate POSIX-only os.getuid() calls):\n"
        f"{proc.stdout}{proc.stderr}"
    )


def test_fork_trees_have_zero_new_install_root_sites():
    rises = _fork_install_root_regressions(REPO)
    assert rises == [], (
        "New install-root __file__ climb or module-level sys.path edits in fork trees:\n  "
        + "\n  ".join(rises)
        + f"\n{install_root_lint.FIX_HINT}"
    )
