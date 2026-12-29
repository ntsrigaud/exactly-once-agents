# 0057: The Lead Waits for CI Before a Review, and Local Gates Run in Parts

**Date**: 2026-11-07
**Status**: Accepted — Amends [0050](./0050-reviewer-local-gates-switch.md)
**Amended**: 2026-12-22 (issues #1614, #1456): a `unittest` suite's local gate is one `scripts/run_tests.py` command; the Reviewer keeps the parts until #1641 (see the amendment below). 2026-12-24 (issue #1666): since #1641 the Reviewer runs the runner too, and the parts are its fallback (see the amendment of that date below).

## Context

The Reviewer checked CI on the head it reviewed and, when a check was still pending, waited once with `python3 scripts/pr_wait.py <n> --timeout 170`; on exit 2 it posted nothing and the Lead had to start a new Reviewer. Downstream, in a project on template v0.24.0 (about 142 subagent sessions over two sprints, 66 of them Reviewers), CI took a median of about 7 minutes per PR and up to 24 minutes with runner queueing, so Reviewers routinely ended with nothing posted and were started again (#578).

The local gates had a second gap. Template ADR 0050 lets a Reviewer cite CI for a gate only when the PR changes neither that gate's command nor any file under `.github/`; otherwise it runs the gate. A gate that runs past the shell's foreground limit (about 180 s, template ADR 0040) cannot run as one command, and the read-only allowlist runs a configured gate only as the whole line. Reviewers then either cited CI where the rule forbids it, or moved the gate to the background and kept running commands to pass time. The rule for running a gate in parts was written in several files, each slightly differently.

CI is already enforced at the merge: `scripts/agent_merge.py` refuses a merge unless every check passed on the PR's current head, whatever a Reviewer saw.

Maintainer decision (triage of 2026-11-07, decision 3, recorded on #578): the Lead starts a Reviewer only once CI has finished on the head (`pr_wait.py` exit 0 or 1) and names that head in the brief. The Reviewer reads `gh pr checks` and never approves over a red check, but no longer waits; `agent_merge.py` stays the CI gate. Local gates run in parts under 180 s, stated once in `agent-delivery`. Supporting research: "Green CI is an input to a verdict, not a verdict" (pstack, `orchestrate.md`), and Claude Code's best practices, which keep tests, hooks, and CI as the deterministic checks apart from the model's judgement.

## Decision

1. **The Lead waits, not the Reviewer.** Before it starts a Reviewer for a head, the Lead runs `python3 scripts/pr_wait.py <n>` with a timeout under its shell's foreground limit. On exit 0 or 1 CI has finished: it starts the Reviewer and names that head (the SHA on the helper's last line) in the brief. On exit 2 with checks still pending it repeats the call, at most `ci_timeout_minutes` / 3 calls in all, then reports the stuck checks; on `HEAD MOVED:` it waits for the new head instead. Exit 3 is a usage or `gh` error, which it reports.
2. **The verdict judges the code.** The Reviewer reads `gh pr checks <n>` once for the head it tested. It never approves while a check is failing or pending. A failed check makes the verdict `CHANGES`, naming that check, beside the code findings. A pending check, which the Lead's wait makes rare (a re-run, a check added later), means the Reviewer posts nothing and reports "pending" to the Lead at once, with no wait and no retry loop.
3. **The merge helper stays the CI gate.** `scripts/agent_merge.py` is unchanged: it refuses a merge unless every check passed on the current head.
4. **Local gates in parts, stated once.** `agent-delivery` Section 7 states the one rule: a gate that runs past the foreground limit runs as the parts the project names, which together run every test exactly once, each its own foreground command; a `python3 -m unittest` part needs nothing more, and any other part is listed in `review_commands` so the read-only Reviewer may run it. All the parts passing is that gate's local run, also on a PR that changes `.github/` or a gate command, where CI cannot be cited (template ADR 0050). An agent never cites CI there and never moves a gate to the background; a gate with no parts that cover it is reported as not run, never as passed. The role definitions and the runtime adapter point to that paragraph instead of restating it.
5. **What stays of template ADR 0050.** The switch, its default, where it is read from, and its three conditions are unchanged. This record changes only who waits for CI, and how a gate that must run locally fits the command limit.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| A longer wait for the Reviewer | The shell moves a call past about 180 s to the background, and a Reviewer that waits spends its turns idling; CI took up to 24 minutes downstream. |
| Let the Reviewer approve on code alone and leave CI to the merge helper | An approval over a red check reads as a pass to the maintainer, and the failed check is a finding the Implementer should get in the same round. |
| Let the Reviewer cite CI on a PR that changes `.github/` | That PR can change what CI ran, which is why template ADR 0050 forbids it. |
| Run long gates in the background | A subagent must end with no running children (template ADR 0040). |

## Consequences

**Positive**:
- A Reviewer starts on a head whose CI has finished, so it reviews and posts in one session instead of ending with nothing posted.
- A failed check reaches the Implementer in the same verdict as the code findings.
- One paragraph says how a long gate runs locally, so the role files cannot drift apart on it.

**Negative / Trade-offs**:
- The Lead spends wall time waiting on CI before each review, instead of overlapping it with the Reviewer's reading.
- A project whose long gate is not a `python3 -m unittest` suite must list its parts in `review_commands` before a Reviewer can run it on a PR that changes `.github/` or a gate command.

## Validation

- `.agents/policy/tests/test_agent_definitions.py`: the Lead's wait and its exits in `agent-delivery` Sections 3, 4, and 7 and in `CLAUDE.md`; the Reviewer reads the checks and never waits in `reviewer.md` and Section 3; the parts rule appears once, in Section 7, and Section 9 and the other files point to it; this record amends 0050 and is indexed.

## References

- Issue #578; template ADRs 0040 and 0050; `.agents/skills/agent-delivery/SKILL.md` Sections 3, 4, 7, and 9 (a pointer); `.claude/agents/reviewer.md`; `CLAUDE.md`; `scripts/pr_wait.py`; `scripts/agent_merge.py`.

## Amendment: The Runner Is the Local Gate, and the Reviewer Keeps the Parts (2026-12-22, issues #1614, #1456)

Decision 4 runs a gate past the foreground limit as the parts the project names. `scripts/run_tests.py` (#1610) now runs a whole `unittest` suite in one foreground command, each module in its own process, within the limit on the maintainer's host (template ADR 0040, third amendment). Sprint 92 (#1623, M31), whose scope the maintainer approved, decided:

1. **The runner first** (amends decision 4). A `unittest` suite runs as `python3 scripts/run_tests.py -s <dir> --timeout 170`: in the template repository `python3 scripts/run_tests.py -s .agents/policy/tests --timeout 170` and `python3 scripts/run_tests.py -s tests --timeout 170`. Any other long gate still runs as the parts the project names. The runner passing on the head is that gate's local run, with the same limits on citing CI as before.
2. **The Reviewer keeps the parts until #1641.** The read-only allowlist (template ADR 0016) runs a configured gate only as its whole line and does not run `scripts/run_tests.py`, so the Reviewer runs the `python3 -m unittest discover` parts that `agent-delivery` Section 7 lists, as decision 4 says.
3. **Still stated once.** `agent-delivery` Section 7, Local gates in parts, stays the one statement; Section 9, the role definitions, and the runtime adapter point to it and name the runner commands.

Validation: `.agents/policy/tests/test_suite_parts.py`, `tests/test_gate_parts.py`, and `.agents/policy/tests/test_agent_definitions.py` (`test_the_implementer_and_integrator_run_each_suite_through_the_runner`, `test_the_rule_for_local_gates_in_parts_is_stated_once`).

## Amendment: The Reviewer Runs the Runner, and the Parts Are Its Fallback (2026-12-24, issue #1666)

Point 2 of the amendment above kept the parts for the Reviewer until #1641. Sprint 100 (#1727, M32), whose scope the maintainer approved, delivered #1641: template ADR 0016's amendment of 2026-12-24 lets the read-only allowlist run `python3 scripts/run_tests.py -s <dir>` with `-j`, `--timeout`, `--pattern` and `--exclude` as a whole line. Point 2 now reads:

1. **The Reviewer runs the runner** (replaces point 2). Its local run of a `unittest` suite is the same runner command as the Implementer's, as `agent-delivery` Section 7 states.
2. **The parts stay as its fallback.** Section 7 keeps the Reviewer's `python3 -m unittest discover` parts for a head without the runner, and `.agents/policy/tests/test_suite_parts.py` and `tests/test_gate_parts.py` still check that each list runs every module once. A new module of `tests/` is named for its part and for CI's make check by the rules of `README.md`, Naming a Module in `tests/`.

Validation: `.agents/policy/tests/test_reviewer_check_forms.py` (`RunnerLineTest`) and `tests/test_gate_parts.py` (`NamingRuleTest`).
