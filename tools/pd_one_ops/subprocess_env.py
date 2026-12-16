"""Subprocess environment builders for PD One spawns (subprocess env guard compliant)."""

from __future__ import annotations

import os

from terminal_backends.local import build_subprocess_env

from tools.pd_one_ops.site_config import resolve_configured_path


def hermes_local_cli_env() -> dict[str, str]:
    """Env for PD One ``call_pd_*`` scripts that shell out to ``hermes chat``."""
    env = build_subprocess_env(scrub_secrets=False, inherit_profile_home=True)
    env["PATH"] = resolve_configured_path("~/.local/bin:") + env.get("PATH", "")
    return env


def pd_one_profile_home_env(**extra: str) -> dict[str, str]:
    """Env with routed profile home; optional overrides (e.g. scheduler / gog children)."""
    merged = {"HOME": resolve_configured_path("~")}
    merged.update(extra)
    return build_subprocess_env(scrub_secrets=False, inherit_profile_home=True, extra=merged)


def hermes_canary_subprocess_env(*, release_root: str) -> dict[str, str]:
    """Isolated one-shot agent canary: yolo + release tree on PYTHONPATH."""
    extra: dict[str, str] = {
        "HERMES_IGNORE_RULES": "1",
        "HERMES_YOLO_MODE": "1",
    }
    env = build_subprocess_env(scrub_secrets=False, inherit_profile_home=True, extra=extra)
    if release_root:
        paths = [release_root] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
        env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths))
    return env