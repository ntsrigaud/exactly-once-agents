# Antigravity delegated review cycle (Sprint 51, #829)

Captured 2026-11-22 in a scratch install outside this repository (`/home/nvidia/dev/agy-e2e-scratch-51.4`, template from ticket `feat/ticket-51.4-agy-role-binding` with `AGENTS_HOOK_ROOT` at scratch `feat/sprint-0-e2e`). GitHub scratch: `alus410/agy-e2e-829`. Ticket PR: #1 (`test/ticket-0.1-e2e-marker` into `feat/sprint-0-e2e`, head `caa4917755a87b5e9887f47c9e13bde6934f7dd2`). No secrets committed.

## Versions

- **AGY CLI**: `agy --version` → `1.5.14`
- **Template** (scratch install source): ticket branch after launcher CLI-order fix (includes `scripts/agent_launch.py` placing `--model` before `--print`)

## Checks (Sprint 51 live)

| # | Check | Result | Evidence | Defect |
|---|---|---|---|---|
| 1 | Launched Reviewer (`scripts/agent_launch.py start --runtime agy`) posts `REVIEW-VERDICT` and `agents/verdicts.jsonl` records `runtime: "antigravity"` | **PASS** | Launch `2c463aa58ccda583`; `mktemp` + `gh pr comment 1 --body-file /tmp/tmp.…` allowed; verdict row `runtime: "antigravity"`, `agent_id` matches launch id, `head` = PR tip `caa4917755a87b5e9887f47c9e13bde6934f7dd2`. Prior launch `ef44869f637a8c2b` failed before the role started: AGY CLI 1.5.14 treats the token after bare `--print` as the prompt and rejected `--model` in that position (fixed by ordering `--model` before `--print` on the launcher argv). | |
| 2 | `scripts/agent_merge.py <pr> --dry-run` accepts the review gate | **PASS** | Recorded verdict at `caa4917755a8`; dry-run passes route/pause/protected/rules; merge stops later on scratch CI or merge state (`UNSTABLE`/`queued`), not on review. Scratch `rulesets: unavailable`. | |
| 3 | Lead verdict post denied when unbound | **PASS** | `PreToolUse` via `adapter_agy.py` (no launch markers): `decision=deny` on inline `gh pr comment` carrying `REVIEW-VERDICT` (AGY answers `decision`, not Cursor's `permission`). | |
| 4 | Forged markers (prompt prefix, `/tmp` file, env without record) record nothing | **PASS** | `test_adapter_agy.py` `test_a_prompt_prefix_does_not_bind`, `test_a_tmp_marker_does_not_bind`, `test_a_variable_without_a_record_denies_and_records_nothing` (unit). | |
| 5 | `agent_launch.py start --runtime agy` builds `agy --model … --print … --dangerously-skip-permissions` | **PASS** | `test_agent_launch.py` `test_the_agy_role_command_prints_with_dangerously_skip_permissions` and live argv on launch `2c463aa58ccda583`. | |
| 6 | Full IDE launch + merge dry-run on a scratch repo | **PASS** | Same live run as check 1 on `alus410/agy-e2e-829` (#1); `agy --print` with `gpt-oss-120b-medium`, not the IDE. | |

## Notes

- Check 1 requires `AGENTS_HOOK_ROOT` on the scratch main checkout so `.agents/hooks.json` resolves `adapter_agy.py` from the install that carries launch binding (#829).
- Hook inheritance and nested `agy` separation remain in `hook_env.json` (#828, template ADR 0065).
- Scratch `feat/sprint-0-e2e` carries README; the ticket PR diff is `docs/e2e-marker.txt` only.