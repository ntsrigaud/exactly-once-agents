## 10. Rules and Their Enforcers

Each rule an agent must follow has one home: the file and section that state it in full. Every other file points to that home instead of restating the rule, so two copies cannot drift apart (#586). This table pairs each rule with its home and its enforcer: the command policy (`.agents/policy/policy.py`, through the runtime adapter's hook), a CI check, a stop hook, the merge helper (`scripts/agent_merge.py`), or none. The table's last part, Hook Notices and Records, is Section 12.

**How to use it.** Before you add or change a rule, find its row: change the rule at its home, and point to it from elsewhere. A rule with a mechanical enforcer keeps one line of prose at its home, saying what it is and what refuses it; its detail lives in the enforcer and its template ADR. A rule whose mistake can no longer happen can be dropped from prose, except a human-in-the-loop gate, which stays in `AGENTS.md` Section 5 even when enforced: an agent must stop and ask. A rule with no enforcer is a candidate for one. Template Integrity CI fails when a sentence of 20 or more words appears in two of the rules files (`AGENTS.md`, the runtime adapters, `.agents/skills/`, and the role definitions): `python3 scripts/rule_repeats.py` names both places, and `scripts/rule_repeats_allow.json` lists the deliberate repeats, each with its reason.

### Commits and Pull Requests

| Rule | Home | Enforced by |
|---|---|---|
| One file per commit; never stage a directory (`git add .`, `-A`) | `git-orchestration` Section 1 | Policy denies directory staging; one file per commit: Reviewer |
| A move or rename in its own commit, apart from edits | `git-orchestration` Section 2 | Reviewer |
| Conventional Commit title and subjects, within `commit_subject_max`, scope from `git_scopes`, never the type as scope | `git-orchestration` Section 3 | CI: PR Hygiene (`scripts/pr_checks.py`, also `--local`); merge helper checks subject length |
| A scope names the changed area; no synonym of a listed scope | `git-orchestration` Section 3 | Reviewer |
| No AI attribution or AI commit identity | `AGENTS.md` Section 8 | CI: PR Hygiene; merge helper |
| A PR names its issue (`Closes #N` or `Refs #N`) | `git-orchestration` Section 5 | CI: PR Hygiene |
| A ticket issue names its branch on a `**Ticket branch**:` line | `agile-workflow` Section 3 | Board sync check; `scripts/rebase_ticket.py` finds the ticket by it; `scripts/sprint_issues.py` and `scripts/sprint_preflight.py` name a ticket without it |
| A ticket PR stays within `max_pr_lines` | `agile-workflow` Section 2, PR size cap | Merge helper |
| A ticket PR changes a path outside `**Owns**:` only as its home allows, in `## Outside Owns` | `.claude/agents/implementer.md`, step 4 | CI: PR Hygiene warns, never fails (Ticket Ownership); reasons: Reviewer |
| The Lead, not the maintainer, widens `**Owns**:` or narrows a criterion; retrospectives count it | `agile-workflow` Section 2, Edits outside Owns | None |
| No local merge into a persistent branch; integrate through a PR | `AGENTS.md` Section 8 | Policy denies `git merge` into them |
| Task, research, and draft files are never committed | `AGENTS.md` Section 8 | CI: Quality Gate leak detection |
| The sprint changelog PR changes only `## [Unreleased]` of `CHANGELOG.md` | `agent-delivery` Section 14, The sprint changelog | CI: PR Hygiene (`scripts/pr_checks.py` checks the section); merge helper refuses a changelog PR that changes another file |
| The follow-ups check requires a real disposition on each sprint PR follow-up, and a new follow-up issue uses the labels, assignee and project of `git-orchestration` Section 7 | `agent-delivery` Section 14, The sprint retrospective | None automatic: `scripts/sprint_integrate.py --preflight` and `--verify` check follow-up dispositions when the Integrator runs them |
| A new ADR stays `Proposed`; `Amended by` and `Superseded by` lines land with the accepting PR | `adr-management` Section 3 | CI: PR Hygiene (ADR links) |
| Edit `.agents/skills/`, never the generated `.claude/skills/` mirror | the runtime adapter, Skills | CI: Quality Gate mirror check |
| A skill's `requires:` key matches its `Load first:` line and covers each "`<skill>` Section N" it cites: a bare `<skill>` entry covers all its sections, and template skills are exempt from the citations | `AGENTS.md` Section 2 | CI: Quality Gate (`.agents/policy/tests/test_skill_requires.py`) |
| `AGENTS.md` and the skills name no runtime-specific tool | `AGENTS.md` Section 6 | Template Integrity CI |
| Cite a template decision as "template ADR NNNN" | `AGENTS.md` Section 8 | Template Integrity CI |
| Each rule has one home | this section | Template Integrity CI (`scripts/rule_repeats.py`) |

### Sprint Planning

| Rule | Home | Enforced by |
|---|---|---|
| In `delegated` mode, no sprint branch or dispatch while the sprint issue or a ticket is `proposed` | `agent-delivery` Section 1 | None automatic: `scripts/sprint_preflight.py` checks it when the Lead runs it, before cutting the sprint branch and through `scripts/sprint_sync.py --issue` before each dispatch |
| A ticket has `## User Story`, `## Acceptance Criteria` and `## Definition of Done` sections, and its user story is the three lines `As a ...,` / `I want ...,` / `so that ....` outside a code fence | `agile-workflow` Section 1 | None automatic: `scripts/sprint_preflight.py` checks the headings and the story's shape when the Lead runs it |
| Every ticket is a sub-issue of its sprint issue, including one added to a running sprint | `agile-workflow` Section 3, step 5 and A ticket added to a running sprint | None automatic: `scripts/sprint_issues.py --apply` links it; `scripts/sprint_preflight.py` fails on an open ticket the `## Tickets` table lists that is not linked and warns on an unlisted parentless one whose branch fits the sprint, when the Lead runs it and through `scripts/sprint_sync.py --issue` before each dispatch; the board sync links a parentless ticket under the open sprint its branch fits |
| A sprint totals at most 9 phases, and no wave holds more tickets than `max_parallel_implementers` | `agile-workflow` Section 3, capacity rule | None automatic: `scripts/sprint_preflight.py` checks it from the sprint issue's `## Tickets` table when the Lead runs it |
| Every ticket has a well-formed `**Owns**:` line in `## Plan note` | `agile-workflow` Section 2, Ticket ownership | None automatic: `scripts/sprint_preflight.py` and `scripts/sprint_issues.py` check it when the Lead runs them |
| Before dispatch, the Lead traces a ticket's owned files and changed values, and widens `**Owns**:` or adds a `**Trace**:` line per candidate | `agile-workflow` Section 2, Ticket ownership | None automatic: `scripts/sprint_preflight.py` warns on each class 1 to 3 candidate of `scripts/owns_trace.py` left open |
| Tickets in the same wave declare disjoint ownership | `agile-workflow` Section 2, Ticket ownership (template ADR 0064) | None automatic at planning and dispatch: `scripts/sprint_preflight.py` and `scripts/sprint_sync.py --ticket` check it when the Lead runs them. At PR time, CI: PR Hygiene's Ticket Ownership warning names a ticket PR's changed paths outside its own line (Commits and Pull Requests, above) |
| Cut parallel tickets by owned files; consumers in a later wave | `agile-workflow` Section 2, Ticket ownership | None |

### Human-in-the-Loop Gates

Each stays in prose in `AGENTS.md` Section 5, its home, whatever enforces it.

| Rule | Enforced by |
|---|---|
| Merge only what the mode delegates, only through `scripts/agent_merge.py` | Policy asks on `gh pr merge` and API merges; merge helper checks route, pause, protected paths, checks on the head, current base, verdict, review rounds, and, last, gate `integrity`: checks (a) to (d) of `.agents/policy/integrity.py` on the main checkout, on the PR's sprint branch at E, refusing on any finding or a failed `git ls-remote` (template ADR 0070, decision 3; #1720) |
| Never change `protected_paths` through an agent merge | Merge helper |
| Every project protects the required entries, each runtime's hook files among them: `.github/`, `.agents/`, `.claude/`, `.cursor/`, `.grok/`, `.neo/`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `CODEOWNERS`, `scripts/agent_merge.py`, `scripts/lib/` (#229, #769) | `scripts/install.sh` adds each `REQUIRED_PROTECTED_PATHS` entry a project's `protected_paths` lacks, on install and update; the merge helper refuses a PR that changes one |
| Stop while an open issue is labelled `agents-paused` | Merge helper |
| No tags, tag pushes, or release edits | Policy asks; with `release_publishing: ci`, the release workflow tags after the maintainer's merge |
| No deletion of a remote ref | Policy asks |
| No push to `dev` or `main` | Policy asks |
| Never close or deprioritize a sprint ticket without confirmation | Policy asks on `gh issue close`; deprioritizing: none |
| No infrastructure change outside local development; no repository settings, rulesets, or secrets | Policy denies destructive container operations and asks on API writes to branch refs and PR fields; `scripts/governance_check.py` reports ruleset drift |

### Review

| Rule | Home | Enforced by |
|---|---|---|
| Only a Reviewer agent posts `REVIEW-VERDICT`; a `MAINTAINER-VERDICT` line no longer counts and no agent posts it | `agent-delivery` Section 3 | Policy denies `REVIEW-VERDICT` to others and `MAINTAINER-VERDICT` to every agent; merge helper accepts only a recorded `REVIEW-VERDICT` |
| A verdict's criterion table keeps its format, an `APPROVE` marks every row `MET`, and no plain answer line | `agent-delivery` Section 3, step 2 | Policy denies a reviewer's post that breaks it, naming the stated form (#1850); merge helper gate `criteria`, and `scripts/agent_merge.py <n> --criteria` in any mode |
| Grok Build roles start from `.grok/agents/`, spawned or (Reviewer) launched | the runtime adapter | CI (`sync-claude-skills.sh --check`); launch record |
| A subagent or launched role never starts a role through `scripts/agent_launch.py`; a no-code command's quoted argument is text, not a start (#1425) | `.agents/policy/policy.py` (template ADR 0063) | Policy (`_launch_start_kind`) |
| A Grok Build Reviewer: `read_only_agents` and a recorded `REVIEW-VERDICT` | the runtime adapter (`.grok/rules/grok-adapter.md`) | Policy (`adapter_grok.py`, by `subagentType` or launch record) |
| The Reviewer never edits, commits, pushes, or merges | the Reviewer's role definition, `agent-delivery` Section 2 | Policy (`read_only_agents` allowlist) |
| Review the exact head; a verdict covers one head | `agent-delivery` Section 3 | Merge helper (`REVIEWED-HEAD` must match the head or an identical patch) |
| Never approve while a check is pending or failing | `agent-delivery` Section 3 | Merge helper refuses a head without passing checks |
| When to skip a local gate (`reviewer_local_gates`) | `agent-delivery` Section 3, step 1 | None |
| At most `max_review_iterations` rounds of changes, then escalate | `agent-delivery` Section 6 | Merge helper |
| An Implementer may answer a finding with a disproof; the Reviewer re-runs the command on the head; security, data-loss and protected-path findings stay fix-or-escalate | `agent-delivery` Section 3 | None |

The table's Sessions part is Section 13, Session Rules and Their Enforcers.
