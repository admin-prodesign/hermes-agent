"""Compile a published nemo release so read-only imports can load bytecode.

``build.sh`` publishes a tree that is ``chmod a-w``. Runtime imports therefore
cannot write ``__pycache__``, and a source archive arrives with no cache, so
every process cold-compiles. Compile after the staging directory has been
renamed and venv paths rewritten, with the release's own interpreter, so the
recorded filenames match the published tree.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

# Directories whose modules are not imported by cron, gateway, or CLI workers.
# ``test`` covers the stdlib test package that ships beside ``.python``.
_SKIP_DIR = re.compile(
    r"(?:^|/)(?:tests|tests-js|test|fixtures|node_modules|evals|"
    r"__pycache__|\.git|\.build|\.cache|\.pytest_cache|\.mypy_cache|"
    r"\.ruff_cache)(?:/|$)"
)
_DROP_ENV = ("PYTHONPYCACHEPREFIX", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "PYTHONHOME")
DEFAULT_TIMEOUT_S = 20 * 60


def release_interpreter(release: Path) -> Path:
    python = release / ".venv" / "bin" / "python"
    if not os.access(python, os.X_OK):
        raise RuntimeError(f"release interpreter missing: {python}")
    return python


def _compile_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in _DROP_ENV:
        env.pop(key, None)
    return env


def count_bytecode(release: Path) -> int:
    return sum(1 for _ in release.rglob("__pycache__/*.pyc"))


def compile_release_bytecode(release: Path, *, timeout: float = DEFAULT_TIMEOUT_S) -> int:
    """Write hash-based pycs under ``release`` and return how many are present.

    A file that does not compile is skipped: ``compileall`` keeps going, and a
    non-zero status does not fail the deploy. The interpreter itself must start.
    """
    root = release.resolve()
    python = release_interpreter(root)
    argv = [
        str(python), "-I", "-B", "-m", "compileall",
        "-f", "-q", "-j", "0",
        "--invalidation-mode", "unchecked-hash",
        "-x", _SKIP_DIR.pattern,
        str(root),
    ]
    try:
        done = subprocess.run(
            argv,
            cwd=str(root),
            env=_compile_env(),
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"release bytecode compile timed out at {root}") from exc
    except OSError as exc:
        raise RuntimeError(f"release bytecode compile could not start at {python}: {exc}") from exc
    detail = (done.stderr or done.stdout or "").strip()
    if detail:
        print(detail, file=sys.stderr)
    return count_bytecode(root)
