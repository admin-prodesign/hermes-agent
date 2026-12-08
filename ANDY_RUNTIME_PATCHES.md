# House runtime overlay ledger

Source of truth for the next tagged rebase. Score every custom commit
(`git log <tag>..HEAD --oneline`) against this file. Do not skip KEEP.
Do not replay DROP or UPSTREAM-NOW.

## Current base

| | |
|---|---|
| Destination tag | official `v1.0.0` (NousResearch/hermes-agent, 2026-12-08), annotated `c53eb4ed1981d8343aa7f64dbdf2444b3628a7a1`, peeled `2e0157dd930767521e3f9ed1a7f61a7b59a0576d` |
| Before (previous main) | `a8a1ae8310` (fork main: v0.23.6 overlay plus #121 FEISHU, #122 dbus move, #123 MCP shadow fix, #141 rare-cron warn, #143 wrapped tool_call, and the Mattermost attachment KEEP). |
| After (rebase merge) | this overlay merge — first parent the peeled tag, second parent `a8a1ae8310`. SHA stamped in the follow-up docs commit. |
| Previous overlay | `v0.23.6` peeled `a6d60eda2aa6d0bf59189a79647ca8e35600a141` (PR #120, merge `50edc2f0db`). |
| Method | checkout the peeled tag, branch `overlay/v1.0.0`, then `git merge --no-ff origin/main`. A linear `rebase --onto` would replay fork-only history or drop the overlay. Do not squash: the tag must stay an ancestor. Destination is the tag, not upstream main. |
| Recorded before state | HEAD `a8a1ae8310`; dirty list empty on this run. |

## KEEP scorecard (v1.0.0 rebase)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `agent/tool_executor.py` | v1.0.0 connector-batch sentinel stays wrapped. Main's directly-listed `tool_call` unwrap (#143) is applied first, with `session_tool_names`. |
| `cron/jobs.py` | v1.0.0 `silent` / queued-delivery stamp kept. Main's `token_budget_warning` → `last_token_budget_warning` kept. Both keyword args. |
| `cron/scheduler_bookkeeping.py` | v1.0.0 `finish_completed_run(..., adapters, loop)` kept. Main's warn-mode helpers (`arm_cron_token_budget`, `_record_token_budget_warning`) kept. Both `logging` and `os`. |
| `hermes_cli/web_routers/chat_ws.py` | v1.0.0 `retirement` and `terminal_admission` kept. Main's `TerminalDepsUnavailable` kept. All three are used. |
| `tools/calls.py` | v1.0.0 parked-MCP revival and `(name, args, needs_validation)` triple kept. Main's `directly_listed_target` unwrap returns `needs_validation=False`. |
| `tui_gateway/contracts/canonical_sessions.py` | v1.0.0 `Field` kept. Main's `SessionCreateSource` built from `gateway.session_policy.SURFACES` (includes `pdapp-executor`) kept. |
| `tools/mcp/config.py` | Deleted upstream (MCP client split, `61765a9684`). Not resurrected. House dbus injection moved to `tools/mcp/transport.py::_build_safe_env`. Compat name `tools.mcp_tool_config` already points at `tools.mcp.transport`. |
| `tests/tools/mcp/test_mcp_tool.py` | Deleted upstream. House dbus cases already live in `tests/tools/test_dbus_session_env.py`, now importing `tools.mcp.transport`. |
| `agent/secret_sources/base.py` | Auto-merge left two `ErrorKind.RATE_LIMITED` dict entries. Kept the single v1.0.0 sentence (the one that already wins on fork main). |
| `uv.lock` / `pyproject.toml` | Auto-merged. House `[nemo]` extra unchanged. Upstream added `defusedxml==0.7.1` on Python 3.14+. No `uv lock` rerun (`uv` is not in this environment); the lock already names `defusedxml`. |

## Classification rule

No `ANDY_RUNTIME_PATCHES.md` existed on main, in history, or on the house
branches searched before this rebase. The standing rule from the v0.23.1
rebase (PR #92, same as PR #66) still applies: every house change since the
previous overlay is KEEP. DROP none. UPSTREAM-NOW none. This rebase did not
invent drops.

`git log v0.23.3..87bded4803 --oneline` is 50850 commits (the whole fork-only
history, not a linear KEEP series). The commits that landed after the v0.23.1
overlay (#93–#105) are all KEEP and `git cherry v0.23.3` marks each non-merge
as not equivalent (`+`):

- `9ade5d00e3` fix(nemo) provision pinned pnpm and Node for autodeploy builds
- `e6b6ac271c` docs(pdone) route notify guidance to Mattermost
- `491719929a` fix(pdone) show real finding on failure-autofix decision pages
- `7e9ae7993f` fix(pdone) parse self-heal markdown on decision pages
- `07b35a6f61` feat(pdone) vendor live office skills from 2026-11-17 nemo snapshot
- `c30a162001` fix(pdone) retarget pptx-author at firm template
- `afffef2431` build(pdone) pin matplotlib 3.11.2 and guard office skills
- `aec536ab47` chore(pdone) waive lint on vendored office-skill scripts
- `f8d4e9591f` fix(pdone) drop firm-template gallery slides
- `f72a2c94d7` fix(pd_one_ops) Google Docs ops via live Drive writer ACL
- `a247b26be6` andy-auto fix `_PdUnset` shadowing in `execute_document_ops`
- `f6c2f80d0e` andy-auto AppSheet live apply from Andy origin posts
- `6d81a4caa6` andy-auto `pd_one_gateway_restart` safe-ops MCP
- `f7c4110237` fix(deploy) ignore release build scratch in nemo drift check
- `7960ce23bb` fix(nemo) hold failure-autofix pages for Neo webhook
- `22f8c5db81` fix(deploy) build desktop webapp into every nemo release
- `fd53e24157` feat(pdone) Andy Mattermost post auth for Google group member ops

## KEEP scorecard (v0.23.6 rebase)

Conflicted, kept (8 content conflicts). None were skipped.

| Surface | Result |
|---|---|
| `Dockerfile` | v0.23.6 adds `matrix-e2ee` to the release closure. Main carries `--extra nemo`. Kept both. |
| `agent/auxiliary_unavailable.py` | v0.23.6 refines `_nous_credential_present(exc, state)`. Main carries house `explicit_route_rescue`. Kept both. |
| `agent/secret_sources/bitwarden.py` | v0.23.6 HTTP-status classification and `_fetch_with_rate_limit_retry`. Kept upstream; dropped main's superseded `_run_bws_list_retrying`. |
| `cron/scheduler.py` | v0.23.6 moves `enabled_mcp_server_names` to `tools.toolsets`; main still needs `toolsets_request_no_tools` from `hermes_cli.tools_config`. Both imports kept. |
| `gateway/run_turn.py` | v0.23.6 Feishu thread metadata for progress. Main keeps Mattermost `_mm_reply_to` cron/thread delivery (#107). Combined. |
| `hermes_cli/tools_config.py` | v0.23.6 trimmed platform toolset helpers. Main's `_recover_platform_native_toolsets`, `toolsets_request_no_tools`, and MCP merge helpers restored. |
| `scripts/install_root_lint_baseline.json` | House nemo / pd_one install-root baseline from main. |
| `uv.lock` | Regenerated with `uv lock` after merging upstream `pyproject.toml` with house `[nemo]` pins. |

Post-merge fix: duplicate `ErrorKind.RATE_LIMITED` member in `agent/secret_sources/base.py` from an auto-merge hunk (removed the stray second definition).

Auto-merged (replayed clean, not hand-edited): the full house tree from the v0.23.5 overlay plus #114–#119, including PD One ops, pdapp approval gates, and runtime-drift release-root fix.

House commits on main since the v0.23.5 overlay merge (`9707ed7a03..fb603bfa16`, non-merge):

- `a88f9e94a0` fix(pdapp): require goal, boundaries, and read-vs-write before notifying Andy (#114)
- `f05b651a25` fix(pdapp): treat a plain Andy reply in the bound thread as the decision (#116)
- `e8ddcebed1` fix(pdapp): skip a ticket when the sender may already do reversible work (#115)
- `a9b15c2682` Fix runtime drift release-root lookup through symlinked interpreters (#118)
- `d82e376eba` Write AppSheet notification groups on HR_Employees, not Settings formulas (#119)

## KEEP — rare cron jobs warn on the token cap instead of stopping

House behavior. A cron job whose schedule fires fewer than twice in any 24h window, and a job with explicit `max_tokens_mode: warn`, must not be hard-stopped when it crosses `max_tokens`. The run finishes, `last_status` stays `ok`, `failure_streak` stays 0, and the job records `last_token_budget_warning` `{at, used, budget}`. This process posts nothing; the nemo tripwire owns the PD Error channel. `max_tokens_mode: stop`, a schedule that fires twice a day or more, and a schedule that cannot be parsed keep today's hard stop and `token_budget_exceeded`.

- `cron/jobs_time.py` — `fires_per_24h` (croniter; interval is `1440/minutes`; once is 1; unparseable is None) and `resolve_max_tokens_mode` (`auto|stop|warn`, default `auto`)
- `cron/scheduler_bookkeeping.py` — warn mode does not arm `_cron_max_tokens`; an over-budget warn run stamps `_token_budget_warning` instead of `_token_budget_stop` and logs a WARNING
- `agent/turn_iteration_prep.py` — `cron_token_budget_exhausted` / `_apply_cron_token_budget` still stop only an armed cap, so an unarmed warn run finishes the turn
- `cron/jobs.py` — run bookkeeping persists `last_token_budget_warning` on the same write as `last_status`

## KEEP scorecard (v0.23.5 rebase)

Conflicted, kept (1 content conflict). None were skipped.

| Surface | Result |
|---|---|
| `hermes_cli/main_tui_launch.py` | v0.23.5 adds `program_resume` / OSC7577 resume hand-off for the TUI child. Main carries house `TerminalDepsUnavailable` handling around `_make_tui_argv`. Kept both: upstream resume env wiring plus the house try/except and user-facing deps message. |

Auto-merged (replayed clean, not hand-edited): the full house tree from the v0.23.4 overlay plus #110–#112, including PD One ops, nemo neo-watch delivery, and AppSheet editor cookies.

House commits on main since the v0.23.4 overlay merge (`006353b54f..34513ee95f`, non-merge):

- `bae8d76c7f` fix(nemo): load neo-watch webhook secrets from HERMES_HOME on delivery (#110)
- `6ef5de308b` Register three typed pd_one_safe_ops MCP actions (#111)
- `26464ccb1a` Fix AppSheet editor cookie decrypt after MCP env strips session bus (#112)

## KEEP scorecard (v0.23.4 rebase)

Conflicted, kept (2 content conflicts). None were skipped.

| Surface | Result |
|---|---|
| `tui_gateway/contracts/canonical_sessions.py` | v0.23.4 moved `CanonicalClientIdentity` to `tui_gateway/contracts/common.py`. Kept the tag import from `.common`, added house `WireEnum` + `SessionCreateSource` built from `gateway.session_policy.SURFACES` (includes `pdapp-executor`). |
| `apps/shared/src/gateway-contract.generated.ts` | Dropped the duplicate `CanonicalClientIdentity` hunk from main; kept v0.23.4's definition (with `kind`) and house `SessionCreateSource` including `pdapp-executor`. Regenerated with `scripts/gen_gateway_contracts.py`. |

Auto-merged (replayed clean, not hand-edited): the full house tree from the v0.23.3 overlay plus #107 (Mattermost cron thread delivery) and #108 (Mattermost member usernames with dots), including `gateway/session_policy.py`, PD One ops, nemo extras, and Mattermost cron targeting.

House commits on main since the v0.23.3 overlay merge (`7119fda28b..607472c055`, non-merge):

- `bc9a7e8acf` fix(cron): deliver Mattermost jobs into the named thread (#107)
- `34cddc8948` fix(pd_one_ops): allow dots in Mattermost member usernames (#108)

## KEEP scorecard (v0.23.3 rebase, PR #106)

Historical reference — eleven content conflicts; see git history at `7119fda28b` and the PR #106 description.

## DROP / UPSTREAM-NOW

None. Nothing in those classes was replayed, because there is nothing in those classes.

## Schema / `_config_version`

`_config_version` on this tree is **57** (`hermes_cli/config_defaults.py`). Fork main was **56**. The only new migration is 56 → 57: `delegation.max_iterations` is removed when it is still the old default `250` (unlimited, same as `agent.max_turns`). A value a profile set itself is kept. No config keys were removed. New keys that deep-merge: `onboarding.step`, `plugins.mcp_tools`.

This rebase does not edit host or profile configs, does not set `prompt_caching.cache_ttl`, and does not replace `jobs.json`. pdneo and pdone pick up migration 57 on first startup if their stamp is below 57. They need a hand edit only if they were relying on the implicit 250 iteration cap and want that cap to stay: set `delegation.max_iterations` to a number that is not the stale default before upgrade, or set it again after the migration clears 250.

## Lockfiles

`needs_manual`: no for house pins. `uv` was not available here, so `uv.lock` is the auto-merge, not a fresh `uv lock`. Direct `[nemo]` pins are unchanged versus fork main.

- `pyproject.toml` vs main at `a8a1ae8310`: **changed** — core gains `defusedxml==0.7.1` when `python_version >= 3.14`. `requires-python` stays `>=3.11,<3.15`. No extra was added or removed. `dingtalk` / `wecom` are not extras (a comment notes dingtalk is a plugin).
- `uv.lock` vs main at `a8a1ae8310`: **changed** — `semver` 3.1.0 → 3.2.0, `ty` 0.0.89 → 1.1.0. `defusedxml` is already in the lock.
- `pm/lock.json` vs main at `a8a1ae8310`: **changed** — llama.cpp builds `b12144` → `b12969` (cpu, cuda, hip, metal, vulkan).
- Node: `.nvmrc` stays `26`, root `package.json` `engines.node` stays `>=26`, `.python-version` stays `3.14`. Root devDependencies replace ESLint with oxlint 1.94.0, oxfmt 0.79.0, and tsrs 7.1.0-beta.tsrs2. `pnpm-lock.yaml` drops the ESLint/Babel 7 duplicate closure; `react-router` 8.4.0 → 8.5.2, `dompurify` 3.4.17 → 3.5.0, `ws` 8.22.0 → 8.23.0.
- `website/package-lock.json`: `cross-spawn` 7.0.6 → 7.1.2, `dompurify` 3.4.17 → 3.5.0, `http-proxy-middleware` 2.0.10 → 2.0.12, `terser` 5.51.2 → 5.51.4, `ws` 8.22.0 → 8.23.0 (and 7.5.13 → 7.5.14).
- `scripts/whatsapp-bridge/package-lock.json`: `ws` 8.22.0 → 8.23.0.

## CI adaptations on top of the merge

v0.23.4 merge (on top of #106's adaptations): `scripts/check` failed on ruff until `tools/pd_one_ops/pd_one_safe_ops_part1.py` sorted `validate_mattermost_member_username` before `validate_mattermost_name` in `__all__` and used `str.removeprefix('@')` for member username normalization (#108).

`python scripts/check` then reported 22 checks ok. No `boundary_lint` or `catalog_core_imports` baseline changes were required (unlike PR #106).

## Rollback

```
git reset --hard fb603bfa16
```

## KEEP (not yet in a rebase scorecard)

- `plugins/platforms/mattermost/adapter.py` `_standalone_send`: cron MEDIA items arrive as `(path, is_voice)`. Accept a str, `{"path": ...}`, or a `(path, is_voice)` tuple/list before `os.path.exists`. Live `send_voice` ignores `is_voice` and uploads the file (`_send_local_file`); the standalone path does the same. Without this, `hermes cron run` raises `stat: path should be string, bytes, os.PathLike or integer, not tuple` and posts nothing (PD One cron, 2026-12-07, PDF/PNG `MEDIA:` lines).

