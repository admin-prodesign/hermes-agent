#!/usr/bin/env bash
# Restore the previous release links, unit files and drop-ins, and configs from an audit manifest.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "${here}/common.sh"

usage() {
  cat <<'EOF'
Usage: rollback.sh --manifest PATH [--no-restart] [--skip-verify] [--restart-delay SEC]

Holds deploy.lock for the whole run (the autodeploy worker's lock is inherited).
Exits non-zero when another deploy holds it. If releases/current no longer points
at the build this manifest switched to, restore is skipped and nothing is restarted.

Restores unit files, drop-ins, and configs from the backups named in the manifest,
then puts back releases/current, previous, the runtime links, and .running. Then
daemon-reload and restart the units the cutover restarted, each with the verb the
cutover used, one at a time (a gateway must be running before the next unit). A unit
that was stopped before the cutover, a oneshot, or a template is never started.
Then the same verify as the cutover (gateway running, adapters connected, ports bound);
exit 1 with a summary when a restart or the verify fails. The new release directory is
left in place. --no-restart skips systemctl.
EOF
}

manifest=""
no_restart=0
restart_args=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --manifest) manifest="${2:-}"; shift 2 ;;
    --no-restart) no_restart=1; shift ;;
    --skip-verify) restart_args+=(--skip-verify); shift ;;
    --restart-delay) restart_args+=(--restart-delay "${2:-}"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

[[ -n "${manifest}" ]] || die "pass --manifest"
[[ -f "${manifest}" ]] || die "manifest missing: ${manifest}"

rollback_home() {
  local manifest="$1"
  local build_dir audits
  build_dir="$(cd "$(dirname "${manifest}")" && pwd)"
  audits="$(dirname "${build_dir}")"
  if [[ "$(basename "${audits}")" == "upgrade-audits" ]]; then
    dirname "${audits}"
    return 0
  fi
  if [[ -n "${HERMES_HOME:-}" ]]; then
    printf '%s\n' "${HERMES_HOME}"
    return 0
  fi
  return 1
}

home="$(rollback_home "${manifest}")" || die "cannot find the Hermes home for ${manifest}"
hold_deploy_lock "${home}"

result="$(nemo_python -m scripts.deploy.nemo.cli rollback --manifest "${manifest}")" && status=0 || status=$?
printf '%s\n' "${result}"
if [[ "${status}" -ne 0 ]]; then
  exit "${status}"
fi
if [[ "${result}" == *'"skipped": true'* ]]; then
  exit 0
fi
if [[ "${no_restart}" != "1" ]]; then
  restart_units "${manifest}" "${restart_args[@]}"
fi
printf '%s\n' "rolled back ${manifest}"
