# 0040: The Lead Owns Every Session, and a Session Ends With No Running Children

**Date**: 2026-10-31
**Status**: Accepted — Amends [0008](./0008-delivery-modes.md), [0013](./0013-read-only-agents-and-hidden-subcommands.md)
**Amended**: 2026-11-27 (issue #945): the Lead runs `git worktree unlock <path>` for a stale lock once the agent is confirmed stopped; the stale-lock line names the evidence (see the amendment below). 2026-11-28 (issues #953, #1022): an ended agent's worktree with no unique work is removed, and `--check` fails closed (see the second amendment below). 2026-12-22 (issues #1614, #1456): each suite runs as one `scripts/run_tests.py` command in place of the parts, which only the Reviewer keeps until #1641 (see the third amendment below). 2026-12-24 (issue #1666): since #1641 the Reviewer runs the runner too, and the parts are its fallback (see the fourth amendment below).

## Context

Template ADR 0008 defines the Lead, Implementer, Reviewer, and Integrator roles; it says who dispatches and merges, but not who ends a session. Template ADR 0013 lets the command policy take the calling agent, and uses it only to make the Reviewer read-only. In Sprints 24 and 25 of the template repository (#444), the maintainer saw finished `implementer` and `reviewer` sessions listed as idle for many minutes after the Lead had their reports:

- **Gates left the foreground.** The Claude Code shell tool moves a command that runs past about 180 s to the background, even with its timeout at the 600000 ms maximum. `python3 -m unittest discover -s tests` took about 200 to 240 s, so every agent's run of it went to the background. A raised timeout does not keep a gate in the foreground.
- **Hand-backs while children ran.** A subagent cannot wait on background work it did not start in the foreground: agents handed back "waiting on background work", and the runtime delivered the same report again, two to four times per round, when the child exited.
- **A kill by pattern.** One agent ended its own wait loop with `pkill -f`. A pattern matches any process on the machine with that command line: another project's test run was live at the time.
- **No registry.** The Lead kept no list of the sessions it started; after a context compaction it could not tell which were alive, and no step stopped finished ones. Locked worktrees were the only liveness signal, and a finished agent's worktree stayed locked.

Structured concurrency (Trio nurseries, `asyncio.TaskGroup`, JEP 453) ends a scope only when its children have ended; supervision trees (Erlang/OTP) make the parent own each child's lifecycle; orchestrator-worker systems keep subagent state outside the model's context.

## Decision

1. **The Lead owns every session it starts.** It keeps a `## Sessions` table in its sprint task file (`agent-task-state`): agent id, role, ticket or PR, worktree, started, and state (`running`, `handed back`, `stopped`). It adds a row at every dispatch and updates it at every hand-back and stop. At each phase boundary it lists the sessions the runtime still runs, stops every one recorded as handed back, and removes its worktree once its PR is merged (`agent-delivery` Section 9). This amends the Lead's role in template ADR 0008.
2. **A session ends with no running children.** A subagent never starts background work; before its report it checks that nothing it started still runs and says so; a report that waits on background work is a failed hand-back. Where the runtime has a hook for a subagent's stop, a runtime-neutral core (`.agents/policy/session_guard.py`) lists the processes whose working directory is inside the agent's linked worktree (`/proc/<pid>/cwd`, skipped where `/proc` is missing, the hook and its parents excluded), and the adapter (`gate_on_stop.py` on `SubagentStop` in Claude Code) blocks the stop once with their command lines; `stop_hook_active` bounds it. The guard is a lifecycle check, not a lint or test gate, so it runs independently of `stop_gate`: turning that key off disables the lint and test gate only. The main session and a subagent in the main checkout are not guarded: the Lead may keep a watcher running, and the main checkout is shared.
3. **Gates are split to fit the shell's foreground limit.** Every gate and wait runs as its own foreground command with the shell timeout at its maximum. A suite longer than the limit is split into named parts, each its own command, that together run every test exactly once, with each part's measured duration stated beside it; a test fails when a module is in no part or in two. The template's `tests/` runs as three module patterns (`README.md`, `tests/test_gate_parts.py`), and `tests/test_install.py` is split into `install_support.py` and five modules; earlier records name it as it was. A wait inside a subagent uses a `--timeout` under the limit (170 s in Claude Code). CI still runs whole suites.
4. **Agents never kill by pattern.** The command policy denies `kill`, `pkill`, and `killall` to every subagent, through wrappers, shells, and runners as for any command. The main session keeps its decision: it may stop a stuck process. This is the first rule that template ADR 0013's calling agent adds for agents other than the read-only ones; it still only adds a denial, and `.claude/settings.json` gains no rule for it, since a permission rule there would also bind the main session.
5. **Stale locks are reported, never removed.** `scripts/agents_clean.py` keeps a locked worktree, but reports its lock as stale when its work is merged (not merely without commits past its base, as a new agent's is) or when the Lead's table records its session as handed back or stopped, with the `git worktree unlock` command for the Lead to run after checking.

## Alternatives Considered

- **Raise the shell timeout and keep one long gate.** Rejected by the maintainer on 2026-10-31: the timeout was already at its maximum when the gates went to the background.
- **Run long gates in the background and poll.** Rejected: the subagent hands back while the child runs, which is the failure observed.
- **Let the stop hook kill what it finds.** Rejected: the hook cannot tell a stuck child from a gate about to finish, and a kill from a hook is the pattern kill this record forbids. It names the processes; the agent waits, or reports them.
- **Unlock stale worktrees automatically.** Rejected: a lock is the only signal the runtime gives that an agent still runs, and the registry can be out of date. The Lead checks, then unlocks.

## Consequences

- Each agent definition and `agent-delivery` state the lifecycle; the Reviewer waits for CI with `--timeout 170`, so a CI run longer than that ends in "pending" more often, and the Lead starts the Reviewer after CI has finished.
- The Lead's task file grows a table it must keep current; `agents_clean.py` reads it, so its header is fixed.
- The process guard reads `/proc` on every subagent stop: one directory scan, skipped on systems without it.
- A subagent that needs a process stopped asks the Lead.

## Validation

`.agents/policy/tests/test_policy.py` (`SubagentProcessKillTest`): every kill form, wrapped, chained, in `bash -c`, and in `find -exec`, is denied to subagents and allowed to the main session; text that only names a kill passes. `.agents/policy/tests/test_adapters.py` (`SubagentProcessGuardTest`): a child in the worktree blocks the stop once and names its pid and command line; none, a process outside the worktree, the main session's `Stop`, the main checkout, and the hook's own shell pass; without `/proc` the guard is skipped. `.agents/policy/tests/test_agents_clean.py`: a locked worktree of merged work, or of a session recorded as handed back or stopped, is reported stale and stays locked; a running session's and a new agent's are not. `tests/test_gate_parts.py`: every test module is in exactly one part, and `README.md` lists each part with its duration. `.agents/policy/tests/test_agent_definitions.py`: the definitions, the skills, and `CLAUDE.md` state the rules.

## References

- Issue #444 and the maintainer decision of 2026-10-31 on it.
- Template ADR 0004 (runtime-neutral core, native adapters), template ADR 0008 (roles), template ADR 0013 (the calling agent).
- Anthropic, "How we built our multi-agent research system" (2025).

## Amendment: The Lead Unlocks a Stale Lock (2026-11-27, issue #945)

Decision 5 says the Lead runs the `git worktree unlock` command after checking, but the `agents_clean.py --check` leftover line, its docstring's `--check` paragraph, and `agent-delivery` Section 9 said the maintainer does, and the sprint preflight printed that variant (#937 item 2). A stopped agent's lock then waited for the maintainer at every sprint close. The maintainer decided on 2026-11-27 that the Lead owns the unlock:

1. **The Lead unlocks.** Once the agent is confirmed stopped, the Lead runs `git worktree unlock <path>` with the path the stale-lock line names, then runs `python3 scripts/agents_clean.py --apply` again. Every place that states who unlocks names the Lead in that wording; `agent-delivery` Section 9 (Locks) is its home.
2. **The line names the evidence.** The stale-lock line of `--check` names what to check first: a final SubagentStop record for the agent id in `.agents/state/agent_records.jsonl` (#584), or the Sessions table's `stopped` after a `TaskStop`. Without either, the lock stays.
3. **Nothing unlocks automatically.** The alternative rejected above still holds: `agents_clean.py` keeps reporting and never unlocks. An `--unlock-stopped` option that unlocks only on a final stop record is deferred to backlog issue #968.

Validation: `.agents/policy/tests/test_agents_clean.py` (`test_check_names_a_stale_lock_with_the_lead_unlock_and_its_evidence`, `StaleLockOwnerWordingTest`): the `--check` line names the Lead, the command, and both kinds of evidence, and never the maintainer; this record, the `agents_clean.py` docstring, `agent-delivery` Section 9, and `agile-workflow` Section 3 each name the Lead in one wording.

## Amendment: Owner and Unique Work Decide Cleanup, and the Check Fails Closed (2026-11-28, issues #953, #1022)

After Sprint 60, the main checkout held 7 clean agent worktrees (2 from Sprint 56) and 12 local branches whose agents had long ended and whose work was in `dev` by content, while `agents_clean.py --check` and the sprint preflight passed and `--apply` removed none (#1022). Decision 5 and `agents_clean.py` judged a worktree by its commits only: by ancestry, or by exact blobs, which a rebase onto a sprint branch where another PR edited the same file defeats; the owner's lifecycle (the Sessions table, the SubagentStop records) was read only for locks; a worktree kept as "not merged" was no `--check` leftover; and local changelog and release branches were out of scope. The maintainer decided on 2026-11-28 that ticket 62.2 (#953) carries this fix:

1. **Owner and unique work.** Work that is not merged is judged by its owner and its unique work. An agent has ended when a final SubagentStop record names its agent id, the Sessions table records it as `handed back` or `stopped`, or no running session holds it (unlocked, no process inside it, unchanged for an hour); a process inside the worktree keeps it whatever the records say. Its clean worktree holds no unique work when its head is on a remote-tracking ref or a fetched `refs/pull/*` head, or every commit past its merge base with a base has the verbatim patch id of a commit of that base; it is then removed with its branches, with `git worktree remove` (never `--force`) and `git update-ref -d` at the checked tip.
2. **Patch ids for ended work only.** The merge test keeps refusing patch ids (they ignore line numbers). Here they answer another question, whether a commit of an agent that will add nothing more exists only in its worktree, and they are verbatim (`git patch-id --verbatim`, with the diff options of `scripts/lib/patch_identity.py`), so whitespace counts. A merge commit, a commit without a diff, too many base commits, or a git error leaves the work unjudged.
3. **The check fails closed.** An ended agent's worktree with changes or unique commits, anything the script cannot judge, and any agent worktree or branch that no running agent holds and that predates the current sprint branch is a `--check` leftover with its age, its evidence, and the command that clears it, so the sprint preflight fails. A lock whose recorded process no longer runs, or whose agent has a final SubagentStop record, is a stale lock; nothing unlocks automatically, as the first amendment says.
4. **More branches in scope.** Local `docs/sprint-<N>-changelog` and `chore/release-<version>` branches merged into the integration branch or a sprint branch are deleted like ticket branches.

`agent-delivery` Section 9 (One cleanup path) and the `agents_clean.py` docstring state the rule and the check in one wording.

Validation: `.agents/policy/tests/test_agents_clean.py`: a rebase onto a base that edited the same file, a detached Reviewer at a PR head (remote-tracking and `refs/pull/*`), a superseded head, and an idle unlocked worktree whose head is on origin are removed with their branches; an ended worktree with local-only commits, a whitespace-only replay, changes, and work too large to compare are kept and are `--check` leftovers; a worktree with a process inside, or changed within the hour, is no leftover; a lock whose process ended, a locked worktree, and a branch older than the current sprint branch are leftovers; merged changelog and release branches are deleted; `OwnerRuleWordingTest` checks the one wording.

## Amendment: One Runner Command per Suite Replaces the Parts (2026-12-22, issues #1614, #1456)

Decision 3 split each suite longer than the shell's limit into named parts with measured durations. By Sprint 80 the policy suite ran as eight parts and `tests/` as six (#1354), and every new module could break the split, its test, or a README duration. `scripts/run_tests.py` (#1610) runs each module of a directory in its own process, as many at once as its default `-j` allows (the smallest of the CPU affinity, the cgroup CPU quota, and the CPU count). Sprint 92 (#1623, M31), whose scope the maintainer approved, decided:

1. **One runner command per suite** (amends decision 3). The local gate of a `unittest` suite is one foreground command: `python3 scripts/run_tests.py -s .agents/policy/tests --timeout 170`, and in the template repository `python3 scripts/run_tests.py -s tests --timeout 170`; `--timeout` kills a module that runs past it, under the shell's limit. A new module needs no edit. `README.md` lists each command's measured wall time instead of the parts' durations; on a host with few CPUs, where a run nears the limit, the agent splits it with the runner's `--pattern` and `--exclude`. `agent-delivery` Section 7 (Local gates in parts) states the rule.
2. **The Reviewer keeps the parts until #1641.** Its read-only allowlist (template ADR 0016) does not run `scripts/run_tests.py`, so a Reviewer runs the `python3 -m unittest discover` parts that Section 7 lists, each under 150 s.
3. **Decision 3's layout is history.** Its "three module patterns" and `tests/test_install.py` describe the tree of 2026-10-31; Section 7 names the current parts.

Validation: `.agents/policy/tests/test_suite_parts.py` and `tests/test_gate_parts.py`: Section 7 and `README.md` name the runner command with a `--timeout` under the limit, `README.md` lists no part, and the Reviewer's parts Section 7 lists cover every module once. `.agents/policy/tests/test_agent_definitions.py` (`test_the_implementer_and_integrator_run_each_suite_through_the_runner`): the Implementer's and Integrator's Session Lifecycle and `CLAUDE.md` name both runner commands.

## Amendment: The Reviewer Runs the Runner Too (2026-12-24, issue #1666)

Point 2 of the third amendment kept the parts for the Reviewer until #1641. Sprint 100 (#1727, M32), whose scope the maintainer approved, delivered #1641 (template ADR 0016, amendment of 2026-12-24), so point 2 now reads: **the Reviewer runs the runner too**, the same foreground command per suite as every other role, and the `python3 -m unittest discover` parts that `agent-delivery` Section 7 lists, each under 150 s, stay its fallback on a head without the runner. `CLAUDE.md`'s Session lifecycle bullet no longer sends a Reviewer to its parts.

Validation: `.agents/policy/tests/test_reviewer_check_forms.py` (`RunnerLineTest`); `.agents/policy/tests/test_suite_parts.py` and `tests/test_gate_parts.py` still check that each parts list runs every module once.
