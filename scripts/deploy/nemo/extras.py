"""Are the requirements a release declares for its extras installed in this interpreter?

Read from the installed ``hermes-agent`` metadata, so the list is whatever
``pyproject.toml`` declares for the extra at that SHA (self-references such as
``hermes-agent[messaging]`` are followed). Run it with the release's own
interpreter: ``build.sh`` does after the install, and the adapter gate does
again before cutover.

CI and a source checkout run this module with an interpreter that has the
project's dependencies but no installed ``hermes-agent`` distribution. In that
case the same lists are read from the tree's ``pyproject.toml``.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

DIST = "hermes-agent"
_PYPROJECT = Path(__file__).resolve().parents[3] / "pyproject.toml"


def _mentions_extra(marker: Marker | None) -> bool:
    return marker is not None and "extra" in str(marker)


def _project_table() -> dict:
    with _PYPROJECT.open("rb") as handle:
        project = tomllib.load(handle).get("project") or {}
    if canonicalize_name(str(project.get("name") or "")) != canonicalize_name(DIST):
        raise metadata.PackageNotFoundError(DIST)
    return project


def _requirement_with_extra(text: str, extra: str) -> str:
    extra_marker = f'extra == "{extra}"'
    if ";" in text:
        base, marker = text.split(";", 1)
        return f"{base.strip()} ; ({marker.strip()}) and {extra_marker}"
    return f"{text.strip()} ; {extra_marker}"


def _requires_from_pyproject() -> list[str]:
    project = _project_table()
    requires = [str(item) for item in project.get("dependencies") or []]
    for extra, deps in (project.get("optional-dependencies") or {}).items():
        requires.extend(_requirement_with_extra(str(dep), str(extra)) for dep in deps)
    return requires


def provided_extras(*, dist: str = DIST) -> list[str]:
    """Extra names declared by the installed distribution, or by ``pyproject.toml``."""
    try:
        return list(metadata.metadata(dist).get_all("Provides-Extra") or [])
    except metadata.PackageNotFoundError:
        if canonicalize_name(dist) != canonicalize_name(DIST):
            raise
        return list(_project_table().get("optional-dependencies") or {})


def _requires(dist: str) -> list[str]:
    try:
        return list(metadata.requires(dist) or [])
    except metadata.PackageNotFoundError:
        if canonicalize_name(dist) != canonicalize_name(DIST):
            raise
        return _requires_from_pyproject()


def declared(extras: list[str], *, dist: str = DIST) -> list[Requirement]:
    """Base requirements plus those of ``extras`` (transitively), for this platform."""
    own = canonicalize_name(dist)
    reqs = [Requirement(text) for text in _requires(dist)]
    chosen: dict[str, Requirement] = {}
    for req in reqs:
        if not _mentions_extra(req.marker) and (req.marker is None or req.marker.evaluate({"extra": ""})):
            chosen.setdefault(str(req), req)
    pending = [canonicalize_name(name) for name in extras]
    seen: set[str] = set()
    while pending:
        extra = pending.pop()
        if extra in seen:
            continue
        seen.add(extra)
        for req in reqs:
            if not _mentions_extra(req.marker) or not req.marker.evaluate({"extra": extra}):
                continue
            if canonicalize_name(req.name) == own:
                pending.extend(canonicalize_name(name) for name in req.extras)
            else:
                chosen.setdefault(str(req), req)
    return list(chosen.values())


def missing(requirements: list[Requirement]) -> list[str]:
    problems: list[str] = []
    for req in requirements:
        try:
            version = metadata.version(req.name)
        except metadata.PackageNotFoundError:
            problems.append(f"{req.name} is not installed (declared {req})")
            continue
        if req.specifier and not req.specifier.contains(version, prereleases=True):
            problems.append(f"{req.name} {version} does not satisfy {req}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nemo-extras")
    parser.add_argument("--extra", action="append", default=[], help="repeatable or comma-separated")
    args = parser.parse_args(argv)
    extras = [name for item in args.extra for name in item.split(",") if name.strip()]
    try:
        problems = missing(declared(extras))
    except metadata.PackageNotFoundError:
        print(f"{DIST} is not installed in {sys.executable}", file=sys.stderr)
        return 1
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
