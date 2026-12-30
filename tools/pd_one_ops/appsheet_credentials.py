"""Resolve PD One AppSheet credentials from the environment, then Bitwarden.

Deployed and prototype app ids and access keys live in ``PDONE_APPSHEET_*``
environment variables, or in Bitwarden Secrets Manager project ``nemo``.
Values are never printed. A missing required key raises with that key named.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from agent.secret_scope import UnscopedSecretError, get_secret
from agent.secret_sources.base import build_minimal_provider_env, run_cli
from agent.secret_sources.bitwarden import (
    BWS_ENV_ALLOW,
    fetch_bitwarden_secrets,
    find_bws,
)

BWS_PROJECT_NAME = "nemo"
APPSHEET_ENV_NAMES = ("deployed", "prototype")

_REQUIRED_SUFFIXES = ("APP_ID", "APP_ACCESS_KEY")
_OPTIONAL_SUFFIXES = ("RUN_AS_USER_EMAIL",)


class AppsheetCredentialError(RuntimeError):
    """A required AppSheet credential is missing. The message names the key only."""


def APPSHEET_ENV_FILES() -> dict[str, str]:
    """Env names accepted by AppSheet safe-ops. Values are names, not file paths."""
    return {name: name for name in APPSHEET_ENV_NAMES}


def credential_key(env_key: str, suffix: str) -> str:
    env_name = str(env_key or "").strip().upper()
    return f"PDONE_APPSHEET_{env_name}_{suffix}"


def _secret(name: str) -> str:
    try:
        return str(get_secret(name, "") or "").strip()
    except UnscopedSecretError:
        return ""


def _bws_token() -> str:
    return _secret("BWS_ACCESS_TOKEN")


def _bws_cli_env(token: str) -> dict[str, str]:
    return build_minimal_provider_env(
        allow_env=BWS_ENV_ALLOW,
        extra_env={"BWS_ACCESS_TOKEN": token},
    )


def _project_id_named_nemo(bws: Path, token: str) -> str:
    proc = run_cli(
        [str(bws), "project", "list", "--output", "json"],
        env=_bws_cli_env(token),
        timeout=30,
        label="bws",
        timeout_message="bws timed out listing projects",
    )
    if proc.returncode != 0:
        return ""
    try:
        payload = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, list):
        return ""
    for item in payload:
        if not isinstance(item, dict):
            continue
        if str(item.get("name") or "").strip() == BWS_PROJECT_NAME:
            return str(item.get("id") or "").strip()
    return ""


def load_bws_secrets() -> dict[str, str]:
    """Return Bitwarden project ``nemo`` secrets keyed by name. Empty on failure."""
    token = _bws_token()
    if not token:
        return {}
    bws = find_bws(install_if_missing=False)
    if bws is None:
        return {}
    project_id = _project_id_named_nemo(bws, token)
    if not project_id:
        return {}
    try:
        secrets, _warnings = fetch_bitwarden_secrets(
            access_token=token,
            project_id=project_id,
            binary=bws,
            use_cache=True,
        )
    except (RuntimeError, ValueError, OSError):
        return {}
    if not isinstance(secrets, dict):
        return {}
    return {str(key): str(value) for key, value in secrets.items() if str(value).strip()}


def resolve_appsheet_credentials(env_key: str) -> dict[str, str]:
    """Return APP_ID / APP_ACCESS_KEY / optional RUN_AS_USER_EMAIL for ``env_key``."""
    key = str(env_key or "").strip().lower()
    if key not in APPSHEET_ENV_NAMES:
        raise AppsheetCredentialError(
            f"env must be one of: {sorted(APPSHEET_ENV_NAMES)}"
        )
    resolved: dict[str, str] = {}
    bws_secrets: dict[str, str] | None = None
    for suffix in _REQUIRED_SUFFIXES + _OPTIONAL_SUFFIXES:
        name = credential_key(key, suffix)
        value = _secret(name)
        if not value:
            if bws_secrets is None:
                bws_secrets = load_bws_secrets()
            value = str(bws_secrets.get(name) or "").strip()
        if suffix in _REQUIRED_SUFFIXES and not value:
            raise AppsheetCredentialError(f"missing AppSheet credential: {name}")
        if value:
            resolved[suffix] = value
    return resolved


def write_appsheet_env_file(env_key: str) -> Path:
    """Write a 0600 temp env file for helpers that still take ``--env-file``."""
    creds = resolve_appsheet_credentials(env_key)
    fd, raw_path = tempfile.mkstemp(prefix="pdone-appsheet-", suffix=".env")
    path = Path(raw_path)
    try:
        lines = [f"{key}={creds[key]}" for key in ("APP_ID", "APP_ACCESS_KEY") if key in creds]
        if creds.get("RUN_AS_USER_EMAIL"):
            lines.append(f"RUN_AS_USER_EMAIL={creds['RUN_AS_USER_EMAIL']}")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        os.chmod(path, 0o600)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


def remove_appsheet_env_file(path: Path | str | None) -> None:
    if not path:
        return
    Path(path).unlink(missing_ok=True)


def appsheet_client(module: Any, env_key: str, schema_map: str) -> Any:
    """Build an AppSheetClient from resolved credentials, then drop the temp file."""
    path = write_appsheet_env_file(env_key)
    try:
        return module.AppSheetClient(str(path), str(schema_map))
    finally:
        remove_appsheet_env_file(path)
