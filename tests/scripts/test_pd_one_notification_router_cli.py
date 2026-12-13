"""CLI contracts for ``pd_one_notification_router`` and release-root invocation.

Global flags (``--config``, ``--state-dir``, ``--hermes-home``, ``--dry-run``)
must parse identically whether passed before or after any subcommand. Passing
them after ``send``/``flush`` previously exited 2 and dropped notifications in
PR #88 (``3a0d08ec1a``) and PR #103 (``7960ce23bb``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.hermes_release_paths import build_router_invocation
from scripts.pd_one_notification_router import build_parser

SUBCOMMAND_CASES: list[tuple[str, list[str]]] = [
    (
        "send",
        [
            "send",
            "--route",
            "pd_one_failure_escalations",
            "--event-id",
            "evt-1",
            "--title",
            "Title",
            "--body",
            "Body",
        ],
    ),
    ("flush", ["flush", "--route", "pd_one_failure_escalations"]),
    ("ack", ["ack", "--correlation-key", "corr-1"]),
    ("is-acked", ["is-acked", "--correlation-key", "corr-1"]),
    ("audit", ["audit"]),
]


@pytest.mark.parametrize(("name", "sub_argv"), SUBCOMMAND_CASES, ids=[c[0] for c in SUBCOMMAND_CASES])
def test_global_flags_parse_identically_before_and_after_subcommand(
    tmp_path: Path, name: str, sub_argv: list[str]
) -> None:
    cfg = tmp_path / "routes.json"
    state = tmp_path / "state"
    home = tmp_path / "home"
    global_flags = [
        "--config",
        str(cfg),
        "--state-dir",
        str(state),
        "--hermes-home",
        str(home),
        "--dry-run",
    ]
    parser = build_parser()
    before = parser.parse_args([*global_flags, *sub_argv])
    after = parser.parse_args([*sub_argv, *global_flags])

    assert before.command == name
    assert after.command == name
    assert before.config == after.config == cfg
    assert before.state_dir == after.state_dir == state
    assert before.hermes_home == after.hermes_home == str(home)
    assert before.dry_run is True
    assert after.dry_run is True


def test_split_global_flags_before_and_after_do_not_clobber_each_other(tmp_path: Path) -> None:
    cfg = tmp_path / "routes.json"
    state = tmp_path / "state"
    parser = build_parser()
    parsed = parser.parse_args(
        [
            "--config",
            str(cfg),
            "--dry-run",
            "send",
            "--route",
            "pd_one_failure_escalations",
            "--state-dir",
            str(state),
            "--event-id",
            "evt-1",
            "--title",
            "Title",
            "--body",
            "Body",
        ]
    )
    assert parsed.config == cfg
    assert parsed.state_dir == state
    assert parsed.dry_run is True


def test_build_router_invocation_prefers_release_venv_and_falls_back(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    release = tmp_path / "release"
    (release / "scripts").mkdir(parents=True)
    (release / "scripts" / "pd_one_notification_router.py").write_text("# marker\n", encoding="utf-8")
    venv_py = release / ".venv" / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("#!/bin/sh\n", encoding="utf-8")

    monkeypatch.setenv("HERMES_AGENT_DIR", str(release))
    argv, cwd = build_router_invocation(
        ["send", "--route", "pd_one_failure_escalations"],
        fallback_script=tmp_path / "fallback_router.py",
    )
    assert argv == [str(venv_py), "-m", "scripts.pd_one_notification_router", "send", "--route", "pd_one_failure_escalations"]
    assert cwd == str(release)

    monkeypatch.delenv("HERMES_AGENT_DIR")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "empty-home"))
    fallback = tmp_path / "fallback_router.py"
    argv2, cwd2 = build_router_invocation(
        ["send", "--route", "pd_one_failure_escalations"],
        fallback_script=fallback,
    )
    assert argv2[1:] == [str(fallback), "send", "--route", "pd_one_failure_escalations"]
    assert cwd2 is None
    assert "falling back" in capsys.readouterr().err
