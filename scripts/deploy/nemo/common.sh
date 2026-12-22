# Shared helpers for the nemo deploy scripts. Source this file; do not execute it.
# shellcheck shell=bash

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  printf '%s\n' "source scripts/deploy/nemo/common.sh; do not execute it" >&2
  exit 1
fi

nemo_here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
nemo_repo="$(cd "${nemo_here}/../../.." && pwd)"

# uv and other user-local tools (matches service_path_env in autodeploy_units.py).
export PATH="${HOME}/.local/bin:${PATH}"

if [[ -z "${NEMO_PYTHON:-}" ]]; then
  if command -v python >/dev/null 2>&1; then
    NEMO_PYTHON="$(command -v python)"
  elif command -v python3 >/dev/null 2>&1; then
    NEMO_PYTHON="$(command -v python3)"
  else
    printf '%s\n' "python is required" >&2
    return 1
  fi
fi

die() {
  printf '%s\n' "$*" >&2
  exit 1
}

# Hold <home>/deploy/deploy.lock until this process exits.
# The autodeploy worker exports NEMO_DEPLOY_LOCK_FD (an inherited fd that already
# holds the lock) and NEMO_AUTODEPLOY_WORKER=1. Re-locking that file would fail
# or deadlock, so the fd is reused and never unlocked here. Anyone else takes a
# non-blocking lock or exits. nemo_deploy_from_worker=1 only when both the
# inherited hold and the worker marker are present; that is what allows --skip-gate.
hold_deploy_lock() {
  local home="$1"
  local lock="${home}/deploy/deploy.lock"
  local claim=""
  # cutover.sh reads this after sourcing; shellcheck still treats common.sh as its own input.
  # shellcheck disable=SC2034
  nemo_deploy_from_worker=0
  mkdir -p "${home}/deploy"
  if [[ -n "${NEMO_DEPLOY_LOCK_FD:-}" ]]; then
    nemo_lock_fd="${NEMO_DEPLOY_LOCK_FD}"
  else
    exec {nemo_lock_fd}>>"${lock}"
  fi
  if ! claim="$(nemo_python -c 'import sys; from scripts.deploy.nemo.autodeploy import claim_from_args; print(claim_from_args(sys.argv[1], sys.argv[2]))' "${nemo_lock_fd}" "${lock}")"; then
    die "could not take ${lock}"
  fi
  case "${claim}" in
    inherited)
      export NEMO_DEPLOY_LOCK_FD="${nemo_lock_fd}"
      if [[ "${NEMO_AUTODEPLOY_WORKER:-}" == "1" ]]; then
        # shellcheck disable=SC2034
        nemo_deploy_from_worker=1
      fi
      ;;
    acquired)
      export NEMO_DEPLOY_LOCK_FD="${nemo_lock_fd}"
      ;;
    busy)
      die "another deploy holds ${lock}"
      ;;
    *)
      die "refusing to continue; deploy lock fd is not ${lock}"
      ;;
  esac
}

# An interrupted build can leave audit files chmod a-w. Unlink before rewrite so
# ``cp``, shell redirects, and Python writers can replace them on retry.
audit_prepare() {
  rm -f "$@"
}

nemo_python() {
  local prefix="${nemo_repo}"
  if [[ -n "${PYTHONPATH:-}" ]]; then
    prefix="${nemo_repo}:${PYTHONPATH}"
  fi
  PYTHONPATH="${prefix}" "${NEMO_PYTHON}" "$@"
}

# daemon-reload, restart the units a rollout restarted with the verbs it used, then verify.
# Unit files must already be restored for a rollback.
restart_units() {
  local manifest="$1"
  shift
  nemo_python -m scripts.deploy.nemo.cli restart --manifest "${manifest}" "$@"
}
