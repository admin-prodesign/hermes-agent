"""Published nemo releases must ship bytecode that read-only imports can load.

``build.sh`` seals the tree with ``chmod a-w``, so a missing cache is paid on
every process start. These tests fail when the compile step is absent.
"""

from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
from importlib.machinery import SourcelessFileLoader
from pathlib import Path

import pytest

from scripts.deploy.nemo.bytecode import compile_release_bytecode
from scripts.deploy.nemo.venv_publish import publish_venv

ROOT = Path(__file__).resolve().parents[3]


def _venv_python(release: Path) -> Path:
    pybin = release / ".python" / "bin"
    pybin.mkdir(parents=True)
    os.symlink(sys.executable, pybin / "python3")
    subprocess.run(
        [str(pybin / "python3"), "-m", "venv", "--without-pip", str(release / ".venv")],
        check=True, timeout=30,
    )
    return release / ".venv" / "bin" / "python"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _mini_release(root: Path) -> Path:
    release = root / "hermes-agent-deadbeef01-auto"
    _write(release / "cron" / "__init__.py", "")
    _write(release / "cron" / "scheduler.py", "VALUE = 1\n")
    _write(release / "tests" / "test_skip.py", "SKIP = 1\n")
    _write(release / "node_modules" / "pkg" / "mod.py", "NODE = 1\n")
    _write(release / "pkg" / "fixtures" / "sample.py", "FIX = 1\n")
    _write(release / "broken.py", "def (\n")
    python = _venv_python(release)
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    site = release / ".venv" / "lib" / version / "site-packages"
    _write(site / "nemo_dep.py", "DEP = 1\n")
    stdlib = release / ".python" / "lib" / version
    _write(stdlib / "os.py", "# landmark\n")
    _write(stdlib / "nemo_std.py", "STD = 1\n")
    subprocess.run([str(python), "-c", "import sys"], check=True, timeout=20)
    return release


def _pyc(source: Path) -> Path:
    return Path(importlib.util.cache_from_source(str(source)))


def _co_filename(source: Path) -> str:
    loader = SourcelessFileLoader(source.stem, str(_pyc(source)))
    code = loader.get_code(source.stem)
    assert code is not None
    return str(code.co_filename)


def _chmod_read_only(path: Path) -> None:
    """Match ``build.sh``: drop write bits and keep execute bits. Skip symlinks."""
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        root = Path(dirpath)
        dirnames[:] = [name for name in dirnames if not (root / name).is_symlink()]
        for name in filenames:
            target = root / name
            if target.is_symlink():
                continue
            mode = target.stat().st_mode
            os.chmod(target, stat.S_IMODE(mode) & ~0o222)
        for name in dirnames:
            target = root / name
            mode = target.stat().st_mode
            os.chmod(target, stat.S_IMODE(mode) & ~0o222)
    os.chmod(path, stat.S_IMODE(path.stat().st_mode) & ~0o222)


def _restore_writable(path: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        os.chmod(dirpath, stat.S_IRWXU)
        for name in filenames:
            target = Path(dirpath) / name
            if target.is_symlink():
                continue
            os.chmod(target, stat.S_IMODE(target.stat().st_mode) | stat.S_IWUSR)


@pytest.mark.platforms("linux", "macos")
def test_compile_lets_a_read_only_import_load_bytecode(tmp_path: Path) -> None:
    release = _mini_release(tmp_path)
    source = release / "cron" / "scheduler.py"
    assert not _pyc(source).exists()
    compiled = compile_release_bytecode(release)
    assert compiled >= 1
    assert _pyc(source).is_file()
    _chmod_read_only(release)
    try:
        proc = subprocess.run(
            [str(release / ".venv" / "bin" / "python"), "-c",
             "import cron.scheduler as s; print(s.VALUE); print(s.__cached__)"],
            cwd=str(release), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=20, check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(release)},
        )
    finally:
        _restore_writable(release)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[0] == "1"
    assert Path(lines[1]).is_file()
    assert Path(lines[1]).resolve() == _pyc(source).resolve()


@pytest.mark.platforms("linux", "macos")
def test_recorded_paths_match_the_published_release_after_a_move(tmp_path: Path) -> None:
    staging = tmp_path / "releases" / ".staging-deadbeef01.xxxx"
    staging.mkdir(parents=True)
    release_src = _mini_release(staging)
    source = release_src / "cron" / "scheduler.py"
    compile_release_bytecode(release_src)
    assert str(staging) in _co_filename(source)

    final = tmp_path / "releases" / "hermes-agent-deadbeef01-auto"
    staging_release = release_src
    release_src.rename(final)
    publish_venv(final, staging_release)
    moved = final / "cron" / "scheduler.py"
    compile_release_bytecode(final)
    recorded = _co_filename(moved)
    assert str(final) in recorded
    assert ".staging-" not in recorded
    assert str(staging) not in recorded


@pytest.mark.platforms("linux", "macos")
def test_unparseable_file_does_not_fail_compile(tmp_path: Path) -> None:
    release = _mini_release(tmp_path)
    compiled = compile_release_bytecode(release)
    assert compiled >= 1
    assert _pyc(release / "cron" / "scheduler.py").is_file()
    assert not _pyc(release / "broken.py").exists()


@pytest.mark.platforms("linux", "macos")
def test_compile_skips_tests_node_modules_and_fixtures(tmp_path: Path) -> None:
    release = _mini_release(tmp_path)
    compile_release_bytecode(release)
    assert not _pyc(release / "tests" / "test_skip.py").exists()
    assert not _pyc(release / "node_modules" / "pkg" / "mod.py").exists()
    assert not _pyc(release / "pkg" / "fixtures" / "sample.py").exists()


@pytest.mark.platforms("linux", "macos")
def test_compile_covers_venv_site_packages_and_bundled_stdlib(tmp_path: Path) -> None:
    release = _mini_release(tmp_path)
    compile_release_bytecode(release)
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    assert _pyc(release / ".venv" / "lib" / version / "site-packages" / "nemo_dep.py").is_file()
    assert _pyc(release / ".python" / "lib" / version / "nemo_std.py").is_file()


@pytest.mark.platforms("linux", "macos")
def test_compile_ignores_an_inherited_pycache_prefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release = _mini_release(tmp_path)
    prefix = tmp_path / "elsewhere"
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(prefix))
    compile_release_bytecode(release)
    assert _pyc(release / "cron" / "scheduler.py").is_file()
    assert not prefix.exists()


@pytest.mark.platforms("linux", "macos")
def test_compile_bytecode_cli_writes_beside_the_release(tmp_path: Path) -> None:
    release = _mini_release(tmp_path)
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.deploy.nemo.cli", "compile-bytecode",
         "--release", str(release)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "bytecode " in proc.stdout
    assert _pyc(release / "cron" / "scheduler.py").is_file()
    flags = int.from_bytes(_pyc(release / "cron" / "scheduler.py").read_bytes()[4:8], "little")
    assert flags == 1
