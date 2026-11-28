# House runtime overlay ledger

Source of truth for the next tagged rebase. Score every custom commit
(`git log <tag>..HEAD --oneline`) against this file. Do not skip KEEP.
Do not replay DROP or UPSTREAM-NOW.

## Current base

| | |
|---|---|
| Destination tag | official `v0.23.5` (NousResearch/hermes-agent), annotated `bdd68e2233fe0c62552221558be6aab7b72f1e71`, peeled `a428f5344f777ccafe389c79d5b09384abef1437` |
| Before (previous main) | `34513ee95f4050032b903f093c5bb0250373735b` (2026-11-28; #109 v0.23.4 overlay merge `006353b54f` plus #110 neo webhook secrets, #111 typed safe-ops, #112 AppSheet session bus). |
| After (rebase merge) | see overlay merge commit on `overlay/v0.23.5` — first parent the peeled tag, second parent the before SHA, plus this ledger stamp. |
| Previous overlay | `v0.23.4` peeled `8fc0374447313e276f6b9a2764bfc750190c966a` (PR #109, merge `006353b54f`). |
| Method | checkout the peeled tag, branch `overlay/v0.23.5`, then `git merge --no-ff origin/main`. A linear `rebase --onto` would replay fork-only history or drop the overlay. Do not squash: the tag must stay an ancestor. |
| Recorded before state | HEAD `34513ee95f`; dirty list empty on this run. |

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

`_config_version` on this tree is **54** (`hermes_cli/config_defaults.py`). Session DB `SCHEMA_VERSION` stays **33**, in `persistence/sqlite/_schema_ddl.py`.

A host whose config stamp is 53 runs `_migrate_to_54` on next startup (`hermes_cli/config_migrations.py`). That migration sets the `prompt_caching.cache_ttl` default to `auto` (1h human-paced, 5m machine-paced). A template-seeded `"5m"` (comment-byte proof on a local file) is deleted. Any other `"5m"` is treated as a user pin and kept, with a notice. Non-file backends keep `"5m"`.

This rebase does not edit host or profile configs, does not set `prompt_caching.cache_ttl`, and does not replace `jobs.json`. Neo sets `cache_ttl` to the documented default `auto` on PD Neo and pdone host configs after deploy.

Earlier tag steps a host still below 53 would also run: 51 removes `cron.bot_chat_delivery_timeout_seconds`; 52 adds `browser.backend` and extension control; 53 changes a still-default `clarify_timeout` from 3600 to 90.

## Lockfiles

`needs_manual`: no for this step relative to `34513ee95f` (current main).

- `pyproject.toml` vs main: **unchanged** (house `[nemo]` / `[test]` office pins already on main).
- `uv.lock` vs main: **unchanged**.
- `pm/lock.json` vs main: **unchanged**.
- Nous `v0.23.4` → `v0.23.5` tag step: no `pyproject.toml`, `uv.lock`, or `pm/lock.json` diff on the upstream tag; overlay inherits main's lock closure.

## CI adaptations on top of the merge

v0.23.4 merge (on top of #106's adaptations): `scripts/check` failed on ruff until `tools/pd_one_ops/pd_one_safe_ops_part1.py` sorted `validate_mattermost_member_username` before `validate_mattermost_name` in `__all__` and used `str.removeprefix('@')` for member username normalization (#108).

`python scripts/check` then reported 22 checks ok. No `boundary_lint` or `catalog_core_imports` baseline changes were required (unlike PR #106).

## Rollback

```
git reset --hard 34513ee95f
```
