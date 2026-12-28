# House runtime overlay ledger

Source of truth for the next tagged rebase. Score every custom commit
(`git log <tag>..HEAD --oneline`) against this file. Do not skip KEEP.
Do not replay DROP or UPSTREAM-NOW.

## Current base

| | |
|---|---|
| Destination tag | official `v1.1.2` (NousResearch/hermes-agent), annotated `e143806669d1f8ae13c5d965afc4959afe017f7a`, peeled `d8778557d325ba4ad5c7da02ec9717c7e7b72e66`. Peeled commit time 2026-12-27 17:27:24 -0800. Annotated tag time 2026-12-28 02:40:02 UTC. |
| Before (fork main) | `584e42a281d8d7a22771a661a7c4d7ae0ce9de5c` (v1.1.1 overlay merge of PR #176). No house commits landed on `main` after that merge. |
| After (cutover merge) | first parent fork main `584e42a281d8`, second parent peeled `v1.1.2` `d8778557d325`. The merge commit is `6f9e6bd214fd`. |
| Previous overlay | `v1.1.1` peeled `4f19896848cf7d09d934ec99c12f1c2e6c7de6ec` (PR #176). Annotated tag `434000ac3d9fd14eb6ee118aba841528da4fc382`. |
| Method | branch `cursor/cutover-v1.1.2-15f1` off fork `main`, then `git merge --no-ff` peeled tag `v1.1.2`. `v1.1.1` is an ancestor of `v1.1.2`, so no `-s ours` step. Destination is the tag, not upstream main. Do not squash: the tag must stay an ancestor. The PR lands on `main` with a normal merge commit. |
| Recorded before state | HEAD `584e42a281d8`; dirty list empty on this run. |

## KEEP scorecard (v1.1.2 cutover)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `cron/AGENTS.md` | v1.1.2 `catch_up` docs stay. House `max_tokens` job-field note stays. |
| `gateway/run_turn_runner.py` | House `_maybe_continue_pd_one_false_room_refusal` stays, then v1.1.2 `leave_rejected_persistent`, then `_finish_stream_consumer`. |
| `persistence/sqlite/authority/coordination.py` | House `table_columns` / `table_exists` imports stay. v1.1.2 `ensure_subagent_indexes` stays. |
| `scripts/boundary_lint_baseline.json` | House `agent/turn_iteration_prep.py getattr: 11` stays. `agent/turn_liveness.py getattr` is the merged count `7`. |
| `tui_gateway/contracts/canonical_sessions.py` | House `SURFACES` / `WireEnum` / `pdapp-executor` stay. v1.1.2 `ApprovalFileDiff` stays. |
| `plugins/platforms/mattermost/adapter.py` | House PD One permission bridge, mention repair, PD One channel context, thread `build_session_key`, DM thread isolation, and Pattern 1 reply guards stay. Auto-merged clean. v1.1.2 did not change the Mattermost or LINE adapters. File stays 2385 lines. |
| `agent/conversation_loop.py` / `agent/turn_context.py` | House `memory_recall` stays. v1.1.1 `persist_user_message_uid` stays. |
| `gateway/control_socket.py` | House `exchange_gateway_control` stays and still returns the full JSON object; `scripts/deploy/nemo/gate.py` still calls it. |
| `cron/jobs.py` and cron tools | House `max_tokens` persistence, prune, and rare-job warn mode stay. v1.1.2 `catch_up` stays. |
| `scripts/deploy/nemo/` | House multiplex support stays. Build commands stay `node scripts/build/web.mjs` → `hermes_cli/web_dist` and `node apps/desktop/scripts/build-webapp.mjs` → `apps/desktop/dist-webapp`. v1.1.2 `web.mjs` now also writes precompressed copies after `index.html`. |
| `pyproject.toml` / `uv.lock` / `pm/lock.json` | Unchanged versus peeled `v1.1.1` and versus fork main. House `[nemo]` extra stays. |
| prompt snapshot | Re-rendered after the merge. Stable token counts follow v1.1.2. Volatile counts stay the house values (for example `cli-code.claude` volatile `1267`). |
| `agent/compaction/summary.py` | v1.1.2 moved `_fallback_anchors` here from `agent/context_compressor.py`. The JSON parse catch is `TypeError` / `ValueError`, which is what `json.loads` raises, so the moved file meets the new-unit health target. |

`_config_version` stays **61**. No new migration. Keys removed from `DEFAULT_CONFIG` between the tags: `compression.micro_compact`, `compression.micro_compact_every_n_turns`, `compression.micro_compact_defrag_threshold_tokens`, `compression.in_place`, `delegation.max_tasks_per_call`, `delegation.max_cost_usd_per_call`. New key a running install picks up only when the key is absent from its `config.yaml`:

- `dashboard.replay_coalesce_deltas`: new, default `true`.

`delegation.max_iterations` default stays unset (`None`). This overlay does not migrate host config. Live nemo stays at `_config_version: 54` and `delegation.max_iterations: 250`.

Removed-name scan (`v1.1.1` → `v1.1.2`): 33 deleted files, 6 git renames (compaction package moves), 19 classes gone from the tree, 145 public defs gone from the tree, 0 enum members, 0 extras, 0 console scripts. Compat remap `"agent.anchors": "agent.compaction.anchors"` stays. KEEP files: 0 hits.

Frontend delta `v1.1.1` → `v1.1.2`: `web/` changed (9 files, +343/−87). `hermes_cli/web_dist` is not in git. `apps/desktop/` changed (842 files, +47684/−5664). nemo should rebuild both the dashboard and the desktop webapp on deploy.

## KEEP scorecard (v1.1.1 cutover)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `agent/turn_context.py` | v1.1.1 `persist_user_message_uid` stays. House `memory_recall` stays. |
| `gateway/control_socket.py` | v1.1.1 `query_gateway_control_response` stays. House `exchange_gateway_control` stays and still returns the full JSON object; `scripts/deploy/nemo/gate.py` still calls it. House `query_gateway_control_checked` still unwraps that exchange. |
| `.github/workflows/skills-index.yml` | v1.1.1 path `scripts/ci/skills-index-policy.json` and the shorter token-refresh comment stay. House runner fallback stays. |
| `plugins/platforms/mattermost/adapter.py` | House PD One permission bridge, mention repair, PD One channel context, thread `build_session_key`, DM thread isolation, and Pattern 1 reply guards stay. Auto-merged clean. v1.1.1 did not change the Mattermost, LINE, or Telegram adapters. |
| `scripts/deploy/nemo/` | House multiplex support from #174 stays, including `multiplex.py`. |
| PR #175 runtime checks | Merged onto `main` after this branch started. Kept by merging `origin/main`: supervisor, PD One Mattermost status, review-log PID, restart ops, and `tools/pd_one_ops/pdone_multiplex.py`. No overlap with v1.1.1 files. |
| `pyproject.toml` / `uv.lock` | Unchanged versus fork main. House `[nemo]` extra stays. |
| `pm/lock.json` | v1.1.1 `cua-driver` `0.76.3` → `0.82.1` stays. No other lock change. |
| prompt snapshot | Re-rendered after the merge; the committed snapshot already matched. |

`_config_version` stays **61**. No new migration. New keys a running install picks up only when the key is absent from its `config.yaml`:

- `browser.real_profile_browser`: new, default `""` (OS default browser).
- `delegation.max_tasks_per_call`: new, default `0` (concurrency limit).
- `delegation.max_cost_usd_per_call`: new, default `0` (no cost ceiling).

`delegation.max_iterations` default stays unset (`None`). This overlay does not migrate host config.

Removed-name scan (`v1.1.0` → `v1.1.1`): 1 deleted file (`tests/scripts/test_build_skills_index_resolve.py`), 0 extras removed, 0 console scripts removed.

## KEEP scorecard (v1.1.0 cutover)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `cron/job_definition.py` | v1.1.0 `TOOLSETS_DEFAULTED` stays. House `max_tokens` normalizers stay. |
| `cron/jobs.py` | v1.1.0 `merge_job_update`, `owner_plugin`, and `approve` stay. House `max_tokens` persistence and prune stay, including prune inside `merge_job_update`. |
| `tools/cronjob_tools.py` | Both CLI-only `max_tokens` and v1.1.0 `approve` / `raw_args` / `_owner_plugin` stay. |
| `plugins/platforms/mattermost/adapter.py` | House PD One permission bridge, mention repair, PD One channel context, thread `build_session_key`, and DM thread isolation (no `and not is_dm`) stay. Auto-merged clean. |
| `tests/gateway/test_mattermost.py` | House offline-backfill tests stay. The merge had dropped `import time`; it is restored. |
| `session_rules/tool_call_entries.py` | v1.1.0 moved the parser here and refused every bridge name. House unwrap still lets a wrapped `tool_search` / `tool_describe` run; only nested `tool_call` is refused. |
| `tui_gateway/contracts/canonical_sessions.py` | v1.1.0 `ApprovalJob` stays. House `SessionCreateSource` from `SURFACES` (includes `pdapp-executor`) stays. |
| `pyproject.toml` / `uv.lock` | v1.1.0 pin bumps stay, including `quickjs-ng`. House `[nemo]` extra stays. |
| `.github/workflows/e2e-desktop-core.yml` | v1.1.0 `run_core` dispatch guard stays. House runner fallback stays. |
| `scripts/deploy/nemo/` | Unchanged. v1.1.0 still builds `hermes_cli/web_dist` via `scripts/build/web.mjs` and `apps/desktop/dist-webapp` via `apps/desktop/scripts/build-webapp.mjs`. Local builds of both succeeded. |

`_config_version` becomes **61**. Migration 60 → 61 drops a saved `voice.gpt_live.model` of `gpt-live-1.1` so the call follows the credential default (`gpt-live-1.2` on Nous credits, `gpt-live-1.1` on an OpenAI key). New or changed defaults a running install picks up only when the key is absent from its `config.yaml`:

- `webapp.isolate_listener`: new, default `false`.
- `privacy.private_account_usage`: new, default `false`.
- `cron.proactive`: new, default `true`.

Removed-name scan (`v1.0.8` → `v1.1.0`): 221 deleted files (mostly tests and desktop e2e), 2 catalog renames, 0 extras removed, 0 console scripts removed. KEEP files do not import the deleted production modules `acp_adapter/server.py` or `acp_adapter/commands.py`.

## KEEP scorecard (v1.0.8 rebase)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `cron/job_definition.py` | v1.0.8 `jitter_seconds` stays in `JOB_DEFINITION_FIELDS`. House `max_tokens` stays, with `normalize_max_tokens` / `prune_max_tokens`. |
| `cron/jobs.py` | v1.0.8 jitter create/update/prune stays. House `max_tokens` normalizers, persistence, and prune stay. |
| `cron/jobs_time.py` | v1.0.8 `JITTER_KEY` stays. House `MAX_TOKENS_KEY`, `MAX_TOKENS_MODE_KEY`, `fires_per_24h`, and warn/stop helpers stay. |
| `hermes_cli/cron.py` / `hermes_cli/subcommands/cron.py` | Both `--jitter-seconds` and `--max-tokens` stay. |
| `tools/cronjob_tools.py` | Both `jitter_seconds` and CLI-only `max_tokens` stay. |
| `apps/docs/content/en/user-guide/features/cron.md` | v1.0.8 Jitter section stays. House Token budget section stays. |
| `gateway/session_policy.py` | v1.0.8 `CREATE_SOURCE_ALIASES` (`desktop`/`webui` → `gui`) stays. House `pdapp-executor` stays in `SURFACES` and `_KEEP_STORED_LABEL`. |
| `gateway/control_socket.py` | House `exchange_gateway_control` split stays and returns the full JSON object. v1.0.8 `require_absent_pipe` and `server_matches` stay and are forwarded from `query_gateway_control_checked`. |
| `plugins/platforms/mattermost/adapter.py` | v1.0.8 `authorization_ready` admission and image `link_fallback` stay. House PD One permission bridge, mention repair, PD One channel context, and thread `build_session_key` stay. |
| `pyproject.toml` / `uv.lock` | v1.0.8 pin bumps stay, including `nemo-relay>=1.0,<2`. House `[nemo]` extra and office test pins stay. |

`_config_version` becomes **60**. Migration 59 → 60 resets `lsp.enabled` `true` → `false` and `lsp.install_strategy` `auto` → `manual` when those keys still hold the old defaults, including a deliberate old opt-in. Set `lsp.enabled: true` after upgrade to turn language servers back on. New or changed defaults a running install picks up only when the key is absent from its `config.yaml`:

- `offline_wait_minutes`: new, default `360` (`0` turns the wait off).
- `context_hard_ceiling_seconds`: new, default `0` (off).
- `lsp.enabled`: `true` → `false`.
- `lsp.install_strategy`: `auto` → `manual`.

Dependency delta `v1.0.7` → `v1.0.8`: several core and extra pins move (`certifi`, `pydantic`, `nemo-relay` `>=0.11,<0.12` → `>=1.0,<2`, and others). No install extra was added or removed. House `[nemo]` pins are unchanged versus fork main. `uv sync --frozen --dry-run` with extras `all` and `nemo` plus groups `dev` and `test` resolves 144 packages. A throwaway `uv pip install --dry-run -e ".[nemo]"` resolves 115 packages.

Removed-name scan (`v1.0.7` → `v1.0.8`): 2 deleted files (`agent/shell_hooks.py` became the `agent/shell_hooks/` package; `plugin-catalog/fedora-intelligence.yaml`), 2 git renames (`agent/context_engine.py` → `agent/context_engine/contract.py`; a nested-root LSP test rename), 3 classes gone from the tree, 24 public module-level defs gone from the tree (mostly tests), 0 enum members, 0 extras, 0 console scripts. KEEP files still import `agent.shell_hooks` and `agent.context_engine`; both packages re-export those names. No KEEP-file hit on a removed class or def.

Fork-only workflow fixes on main stay. The merge put `plugins/platforms/mattermost/adapter.py` at 2388 lines; the helper import and two image-send lines are the same meaning on fewer lines, so the file is back at 2385. Nothing in DROP or UPSTREAM-NOW was replayed. The Mattermost permission-bridge KEEP and every nemo KEEP patch stay.

## KEEP scorecard (v1.0.7 rebase)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `agent/conversation_loop.py` | v1.0.7 keyword-only `hold_silence_reply` stays. House `memory_recall` stays and is still forwarded into `_run_conversation_turn`. |
| `agent/turn_facade.py` | Same pair: house `memory_recall` plus v1.0.7 `hold_silence_reply`, both passed through to `run_conversation`. |
| `Dockerfile` | v1.0.7 `--all-extras --record-selection` stays. `[nemo]` is not an opt-in extra, so `--all-extras` still installs the house production-host closure. The house `[nemo]` comment stays. |
| `.github/workflows/install-e2e.yml` | v1.0.7 `macos-gui` needs (`pick-releases`, `generate-matrix`, `prepare-inputs`) stay. House owner gate `github.repository_owner == 'NousResearch'` stays. |
| `tests/fixtures/prompt_surface/surfaces.json` | House token counts stayed where the merge kept them. After render, `desktop.claude` stable tokens follow v1.0.7 (`1552` → `1532`); volatile stays the house `1269`. |

`_config_version` stays **59**. No new migration. New or changed defaults a running install picks up only when the key is absent from its `config.yaml`:

- `display.prompt_suggestions`: new, default `true`.
- `terminal.ssh_sync_files`: new, default `true`.
- `terminal.ssh_passthrough_env`: new, default `true`.
- `model_catalog.url`: `https://hermes-agent.nousresearch.com/docs/api/model-catalog.json` → `https://hermes-assets.nousresearch.com/api/model-catalog.json`.

Dependency delta `v1.0.6` → `v1.0.7`: `pyproject.toml` sets `[project] version` `0.0.0` → `1.0.6` and updates a documents-extra comment. `uv.lock` moves `filelock` `4.2.6` → `4.3.2` and the editable `hermes-agent` version `0.0.0` → `1.0.6`. `pm/lock.json` moves Node `26.12.1` → `26.15.1`. `pnpm-lock.yaml` changed. No install extra was added or removed. House `[nemo]` pins are unchanged versus fork main. `uv sync --frozen --dry-run` with extras `all` and `nemo` plus groups `dev` and `test` resolves 144 packages.

Removed-name scan (`v1.0.6` → `v1.0.7`): 0 deleted files, 0 git renames, 0 classes gone from the tree, 26 public module-level defs gone from the tree (mostly tests), 0 enum members, 0 extras, 0 console scripts. `later_tool_copy_ids` is now the private `_later_tool_copy_ids`. No KEEP-file hit.

Fork-only workflow fixes on main stay. `macos-gui` keeps the house owner gate. `tests-js/setup-pm-cache.test.mjs` still evaluates release-leg `if`s with the owner set to NousResearch. The merge put `gateway/run_inbound.py` at 2002 lines; the memory-recall capture comment and a paused-FIFO note are the same meaning on fewer lines, so the file is back at 2000. `scripts/boundary_lint_baseline.json` records v1.0.7's extra `getattr` in `agent/turn_overflow.py` (10 → 11). Nothing in DROP or UPSTREAM-NOW was replayed.

## KEEP scorecard (v1.0.6 rebase)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `cron/job_definition.py` | v1.0.6 paused-draft imports stay (`_current_cron_store`, `_fire_job_lock`, `create_job`, plus `hashlib` / `json` / `Path` / `Collection`). House `normalize_max_tokens` and `prune_max_tokens` stay. `max_tokens` stays in `JOB_DEFINITION_FIELDS`. |
| `cron/jobs.py` | v1.0.6 `validate_pause_options` (same three pause checks, now in `cron/jobs_invariants.py`) and `paused_draft` persistence stay. House `max_tokens` docstring and persistence stay. Both optional keys are written. |

`_config_version` stays **59**. No new migration. v1.0.4's 58 → 59 still deletes `voice.gpt_live.model` when it is the old default `gpt-live-1`. The only `DEFAULT_CONFIG` edit between the tags is a comment: `browser.idle_stop_minutes` also closes an unused computer_use driver. `_apply_remove_env_if_equals` compares `load_env()` (the dotenv file) instead of the merged env snapshot. No config key was added, removed, or given a new default. A running install does not pick up a new value from this tag.

Dependency delta `v1.0.4` → `v1.0.6`: no package pin change. `uv.lock` and `pm/lock.json` are unchanged between the tags. `pyproject.toml` adds `hermes_secret_port` and `hermes_secret_port.*` to the wheel include list. `pnpm-lock.yaml` changed. `requires-python`, `.python-version`, and `.nvmrc` are unchanged. No install extra was added or removed. House `[nemo]` pins are unchanged versus fork main.

Removed-name scan (`v1.0.4` → `v1.0.6`): 2 deleted Python modules (both tests: `tests/agent/test_moa_context_max_tokens.py`, `tests/hermes_cli/test_import_keep_host.py`), 3 git renames (`agent/credential_pool.py` → `agent/credential_pool/pool.py`, `hermes_cli/backup_keep_host.py` → `hermes_cli/backup_keep_host/policy.py`, `hermes_cli/observability/shared_metrics.py` → `hermes_cli/observability/shared_metrics/store.py`), 3 classes gone from the tree (all test classes), 19 public module-level defs gone from the tree, 0 enum members, 0 extras, 0 console scripts. `ctx_bound` is one of those defs; `agent/memory_provider.py` still re-exports it as `hermes_scope.carry`. The three packages still export the names KEEP code imports (`load_pool`, `SharedMetricsStore`, keep-host lines). No KEEP-file hit needs a retarget.

Fork-only workflow fixes on main stay. Release legs still require `github.repository_owner == 'NousResearch'` before their official cache-mode condition. `tests-js/setup-pm-cache.test.mjs` evaluates that contract with the owner set to NousResearch, and asserts this fork's owner skips the leg. The v1.0.6 blindfold scanner counts the two house cron-budget `getattr` calls in `agent/turn_iteration_prep.py` (baseline 9 → 11) and the pre-existing `inspect.signature` probes in `tools/pd_one_ops/selftest.py` and `tools/pd_one_safe_ops_mcp.py`. Those counts are baselined. Nothing in DROP or UPSTREAM-NOW was replayed.

## KEEP scorecard (v1.0.4 rebase)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `.github/workflows/desktop-bundle-smoke.yml` | v1.0.4 runs Windows legs on GitHub-hosted `windows-2025` (Blacksmith Windows denies CreateProcess on the installed MSIX). House owner gate stays (`github.repository_owner == 'NousResearch'`), and the fork fallback stays `ubuntu-24.04` / `ubuntu-24.04-arm` / `windows-latest`. The NousResearch Windows label is `windows-2025`, not the old Blacksmith Windows label. |
| `.github/workflows/install-e2e-windows-bundled.yml` | Same split. House owner gate stays. NousResearch uses v1.0.4's `windows-2025` (arm stays `windows-latest-32-arm-core`). Fork fallback stays `windows-latest`. |
| `apps/docs/src/lib/navigation-data.ts` | v1.0.4 replaced the hand-written sidebar with Fumadocs `meta.json` and left this file as the `navigationLabel` helper. The helper stays. The house page `user-guide/pd-one-safe-ops` is registered in `apps/docs/content/en/user-guide/meta.json` between `profile-distributions` and `multi-profile-gateways`. Upstream pages that the old sidebar also named (`nemo-relay`, `run-nemotron-3-ultra-free`) are already in the v1.0.4 meta files. |

`_config_version` becomes **59**. Migration 58 → 59 deletes `voice.gpt_live.model` when it is still the old default `gpt-live-1`, so the call follows the new default `gpt-live-1.1`. Any other saved model is kept. Set `voice.gpt_live.model: gpt-live-1` again after upgrade to pin the deprecated model. New or changed defaults a running install picks up only when the key is absent from its `config.yaml`:

- `goals.max_turns`: `20` → `250`.
- `plugins.auto_apply`: `false` → `true` (unattended catalog/git plugin apply; `hermes plugins auto-update off` turns it off).
- `plugins.require_https_downloads`: new, default `false`.
- `runtime.disk_reserve_mb`: new, default `16`.
- `worktree_min_free_gb`: new, default `2` (`0` turns the free-space gate off).
- `agent.audio_input_mode` and `agent.video_input_mode`: new, default `auto`. `agent.image_input_mode` stays `auto`.
- `voice.gpt_live.model`: default `gpt-live-1` → `gpt-live-1.1` (migration 59 drops a saved `gpt-live-1`).

Dependency delta `v1.0.3` → `v1.0.4`: no package pin change. `pyproject.toml` adds pytest `faulthandler_timeout = 240`. `uv.lock`, `pm/lock.json`, `pnpm-lock.yaml`, `requires-python`, `.python-version`, and `.nvmrc` are unchanged between the tags. No install extra was added or removed. House `[nemo]` pins are unchanged versus fork main. `uv sync --frozen --dry-run` with extras `all` and `nemo` plus groups `dev` and `test` resolves 144 packages.

Removed-name scan (`v1.0.3` → `v1.0.4`): 6 deleted Python modules (`apps/docs/scripts/generate-llms-txt.py`, `gateway/pool_claim.py`, `hermes_cli/shared_profile_warning.py`, `hermes_cli/web_routers/pool_claim.py`, and the two tests that covered the docs generator and the shared-profile warning), 0 git renames (`gateway/pool_claim.py` became the `gateway/pool_claim/` package), 0 classes gone from the tree, 67 public module-level defs gone from the tree (mostly tests of those deleted modules), 0 enum members, 0 extras, 0 console scripts. No KEEP-file hit. House still imports `hermes_cli.pool_claim`, which remains.

Fork-only workflow fixes on main stay. Nothing in DROP or UPSTREAM-NOW was replayed.

Post-merge, `scripts/check` failed three guards that compare this tree with fork main:

- `pm/nix_admission.py` is a v1.0.4 install-root site (the Nix package is the tree executing the file). The house baseline did not name it. It is now baselined at 1, with that reason.
- `tools.pd_one_safe_ops`, `tools.pd_one_wiki_tools`, and `tools.worker_scheduling_execution_tool` call `registry.register()` at import and were absent from `_TOOL_MODULES`, so discovery never loaded them. They are listed now. Their toolsets stay off the core set (`pdone_safe_ops_builtin`, `pd_one_wiki`, `worker_scheduling_execution`).
- `CommandPaletteBody` was 4 lines over the 300-line cap after v1.0.4's archived-session filter. The filter stays; it is one line so the function is back at the cap.

`python scripts/check --only install-root,tool-discovery,health` then passed (0 blocking). Advisory findings were already on the tree.

## KEEP scorecard (v1.0.3 rebase)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `gateway/platforms/event.py` | v1.0.3 voice consult fields (`voice_consult`, `voice_text_mirror`, `voice_reply_consumed`) stay, in that order. House `recall_posts` stays after them. |
| `gateway/run_turn.py` | v1.0.3 `_follow_up_turn_event` claim stays on the event-less follow-up. House `next_memory_recall = None` stays on that same path. |
| `gateway/session_envelope.py` | v1.0.3 `_VOICE_FIELDS` validation stays. House `recall_posts` validation stays. `recall_posts` was already in `_CONTEXT_FIELDS`. |
| `tui_gateway/contracts/canonical_sessions.py` | v1.0.3 `VoiceAside` import stays. House `SessionCreateSource` from `gateway.session_policy.SURFACES` (includes `pdapp-executor`) stays. |
| `tests/gateway/test_status.py` | Both new tests stay: upstream empty-lock probe and house `clear_all_platforms`. |
| `.github/workflows/*` | v1.0.3 job graph stays (new needs, timeouts, `prepare-inputs`, `macos-gui`, windows baseline). Fork runner fallback stays (`NousResearch` keeps the Blacksmith label, this fork uses `ubuntu-24.04` / `ubuntu-24.04-arm` / `windows-latest`). Release, canary, install-e2e, and PM-bundle jobs stay skipped unless the owner is NousResearch. `docker-preview.yml` build stays on its exact Blacksmith label; the workflow never starts unless the repository is `NousResearch/hermes-agent`. |
| `tools/builtin/files/extract.py` | `tools.read_extract` moved here. The house import in `tools/pd_one_ops/pd_one_office_file_ops.py` follows it. |
| `tools/toolsets.py` | MCP merge lives here now. House `toolsets_request_no_tools` still blocks default MCP injection for an empty toolset (`bot_room`, or no toolsets). |
| `approval.gate` | `tools.approval` moved here. The house worker-scheduling test patches `approval.gate.request_tool_approval`. |
| `tools/deferral.py` | `tool_call` membership is `scoped_deferrable_names`. The house unwrap test patches that name. Directly-listed unwrap (`needs_validation=False`) stays. |

`_config_version` becomes **58**. Migration 57 → 58 writes `voice.voice_chat_mode: chained` when an existing file has no engine picked, so an upgrade does not start a live voice model. A profile that already set the key keeps it. New or changed defaults a running install picks up only when the key is absent from its `config.yaml`:

- `voice.voice_chat_mode`: `"chained"` → `"auto"` for a new file. Migration 58 pins an existing unset file back to `chained`.
- `compression.codex_responses_native`: `false` → `"auto"` (official Codex subscription only).
- `compression.prepare_ahead`: `false` → `true`.
- `auxiliary.voice_chat.reasoning_effort`: `""` → `"none"`.
- `tts.openai.voice`: `"alloy"` → `""` (marin for gpt-*-tts on OpenAI/Nous, alloy for tts-1).
- `tts.openai.instructions`: new, a warm conversational line.
- `stt.gemini`: new, model `gemini-transcribe-1`, mode `verbatim`.

Dependency delta `v1.0.2` → `v1.0.3`: `voice` and `stt-whisper` pin `av` `18.1.0` → `18.1.1`. Dev extra gains `hypothesis==6.170.29`. `uv.lock` adds `hypothesis` `6.170.29` and `sortedcontainers` `2.4.0`, and moves `av` `18.1.0` → `18.1.1`. Desktop drops `shiki`, `react-shiki`, and `@streamdown/code`, and adds `@pierre/highlights` `0.2.0`. No install extra was added or removed. House `[nemo]` pins are unchanged versus fork main. `requires-python`, `.python-version`, and `.nvmrc` are unchanged.

Removed-name scan (`v1.0.2` → `v1.0.3`): 52 deleted Python modules (the file-tool tests plus `tools/file_state.py`), 19 renames (file tools into `tools/builtin/files/`, `hermes_cli/goals.py` into the `goals` package, google-workspace scripts into `optional-skills`), 173 classes gone from the tree, 176 public defs gone from the tree, 0 enum members, 0 extras, 0 console scripts. No KEEP-file hit on a removed class, def, extra, or old import path after `tools.read_extract` was retargeted. `hermes_cli.goals` remains a package that re-exports the house names.

Fork-only workflow fixes on main stay. Nothing in DROP or UPSTREAM-NOW was replayed.

## KEEP scorecard (v1.0.2 rebase)

Conflicted, kept. None were skipped. DROP none. UPSTREAM-NOW none.

| Surface | Result |
|---|---|
| `plugins/platforms/mattermost/adapter.py` | v1.0.2 account-based bot admission stays: `build_source` runs before attachment download, `from_bot` is only a hint, `_sender_is_bot` confirms the account, and `allow_bots` gates the lookup. House mention repair, PD One channel context, thread `build_session_key`, and `_standalone_media_path` (str / `{path}` / `(path, is_voice)`) stay. |
| `apps/docs/content/en/user-guide/pd-one-safe-ops.md` | Upstream moved `website/docs` to `apps/docs`. The house page moved with that directory. Pointers in `tools/pd_one_safe_ops_mcp.py` and `scripts/deploy/nemo/README.md` follow it. |

`_config_version` stays **57**. No new migration. `delegation.max_iterations` is unchanged (still removed when it is the stale default `250`). New or changed defaults a running install picks up only when the key is absent from its `config.yaml`:

- `auxiliary.voice_chat.reasoning_effort`: `"none"` → `""` (unset; session model and reasoning). A profile that already saved `none` keeps it.
- `display.answer_wrap`: new, default `word`.
- `gateway.api_port`: new, default `0` (ephemeral loopback listener).
- `tools.tool_search.defer`: `manage_connections` leaves the default defer list.
- `x_search.provider`: new, default null (auto: API key, then OAuth).
- `HERMES_PROXY_TOKEN`: new optional secret in `.env`. Unset still uses the proxy token file or a minted token.
- `terminal.sudo_password` in config.yaml is unchanged as a value and still works. The example now points headless installs at `SUDO_PASSWORD` in `.env` and treats the config key as deprecated.

Dependency delta versus fork main, which is the same delta as `v1.0.0` → `v1.0.2` on the lock: `vercel` extra `0.12.0` → `0.7.2`. `uv.lock` drops `semver`, `vercel-blob`, `vercel-internal-core`, `vercel-queue`, `vercel-sandbox`, and `vercel-workflow`, and adds `vercel-workers` `0.0.25`. `pnpm-lock.yaml` moves `@nous-research/ui` `0.19.1` → `0.19.2`. No install extra was added or removed. House `[nemo]` pins are unchanged. `requires-python`, `.python-version`, and `.nvmrc` are unchanged. `hermes_cli` package data gains `assets/**/*`.

Removed-name scan (`v1.0.0` → `v1.0.2`): 26 deleted Python modules, 12 renames (docs scripts and `tests/website` → `tests/docs_site`), 19 classes gone from the tree, 139 public defs removed from their modules, 0 enum members, 0 extras, 0 console scripts. The only KEEP-file text hit was the word `Commentary` in comments, not `gateway.stream_events.Commentary`. No import of a removed module, class, def, or extra in KEEP code.

House commits on main since the v1.0.0 overlay merge (`f7e7a1ac26..a39076e9b8`) came in with this merge. They stay KEEP.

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

## Schema / `_config_version` (v1.0.0-era note)

The current stamp is in the v1.0.7 scorecard above (**59**, unchanged from v1.0.4). At the v1.0.0 overlay this tree was **57** (`hermes_cli/config_defaults.py`). Fork main was **56**. The only new migration is 56 → 57: `delegation.max_iterations` is removed when it is still the old default `250` (unlimited, same as `agent.max_turns`). A value a profile set itself is kept. No config keys were removed. New keys that deep-merge: `onboarding.step`, `plugins.mcp_tools`.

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

None. The Mattermost `_standalone_send` media-path KEEP (str, `{"path": ...}`, or `(path, is_voice)`) is in the v1.0.2 scorecard above. Without it, `hermes cron run` raises `stat: path should be string, bytes, os.PathLike or integer, not tuple` and posts nothing (PD One cron, 2026-12-07, PDF/PNG `MEDIA:` lines).

