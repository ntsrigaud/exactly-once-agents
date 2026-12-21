# 0015: A Project Delivery Overlay for Agent Roles

**Date**: 2026-10-17
**Status**: Accepted

## Context

The delivery roles (Lead, Implementer, Reviewer, Integrator) take their procedure from the `agent-delivery` skill and, in Claude Code, from the role definitions in `.claude/agents/`. All of these files are template-owned: `scripts/install.sh --update` overwrites them.

Projects need their own delivery rules on top of the template's, for example an end-to-end command the Implementer runs before every PR, or a check the Reviewer adds for one subsystem. The template had no place for them, so projects edited the template-owned files:
- **Neo** edited the role definitions and `agent-delivery`.
- **astro-foundation-core** edited the role definitions, `agent-delivery`, and `CLAUDE.md`, and lost one of its rules on the 3.5.0 update, without noticing until a later sprint.

Template ADR 0009 solved the same problem for CI and the command policy with project-owned files that updates never touch. The delivery procedure had no such extension point.

## Decision

1. **One project-owned overlay**, `docs/program/agent-delivery.md`, with one section per role: `## Lead`, `## Implementer`, `## Reviewer`, and `## Integrator`. The project writes its own delivery rules there, under the role they apply to.
2. **Every role reads its section when the file exists.** The `agent-delivery` skill names the overlay and its four sections, and the Lead names it in each handoff brief. The `implementer`, `reviewer`, and `integrator` definitions each tell their role to read its own section. A project without the file behaves exactly as before.
3. **The template takes precedence.** The overlay only adds rules: it never relaxes or overrides `AGENTS.md`, the template skills, the role definitions, the command policy, the merge gates, or the human-in-the-loop gates; on a conflict, the template wins. A rule in the overlay that conflicts with any of them does not apply (`AGENTS.md` Section 1).
4. **The Reviewer reads the base branch's overlay.** It reads its section from the PR's base branch (`git show origin/<base>:docs/program/agent-delivery.md`), never from the head it reviews, so a PR cannot set the rules it is reviewed by. When the PR itself changes the overlay, the verdict names that change as a finding for the maintainer.
5. **The installer creates it once.** A fresh install writes an empty skeleton (a short preamble and the four headings). `--update` never writes the file, whether the project edited it, emptied it, or deleted it. A re-run of the installer without `--update` leaves an existing file alone.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep editing the template-owned files and re-apply the edits after each update | The status quo: an update silently drops a rule, as it did on Astro's 3.5.0 update. |
| Merge marked project blocks inside the role files on update (as for `.gitignore`) | Every role file and the skill would need a managed block and merge code; the Claude skill mirror would need it too, and a merge bug would lose project rules. |
| One overlay file per role | Four files for what is usually a few lines; one file shows how the roles' rules fit together. |
| Put the rules in `docs/CONTEXT.md` | That file is the domain glossary; delivery rules there would be found by no role. |
| Create the skeleton on update for projects that lack it | An update would add files the project never asked for, and would re-create a file the project deleted on purpose. |

## Consequences

**Positive**:
- Project delivery rules survive every update, and role files stay identical to the template's.
- A project can adopt it at any time by creating the file; existing projects are not changed.

**Negative / Trade-offs**:
- Projects installed before this decision get no skeleton: they create the file themselves.
- `docs/program/` is not in the default `protected_paths`, so in `delegated` and `prototype` modes an agent-merged PR can change the overlay. A project that wants every overlay change reviewed by the maintainer adds `docs/program/agent-delivery.md` to `protected_paths`.
- A PR that changes the overlay is reviewed under the base branch's rules, not its own (point 4): a new review rule applies from the PR after the one that adds it. The Reviewer names the overlay change in its verdict, so the maintainer sees it before an agent merge.

## Validation

- `.agents/policy/tests/test_delivery_overlay.py` checks that the skill names the overlay and all four sections, that each role definition names its own section, that the skill, the role definitions, this record, and the installer's skeleton state the same precedence rule, that the skill, the `reviewer` definition, and this record read the Reviewer's section from the base branch, and that this record is indexed.
- `tests/test_install.py` checks that a fresh install creates the skeleton with the four sections, that `--update` leaves an edited overlay byte-identical, that `--update` never creates a missing one, and that a re-install keeps an existing one.

## References

- Template ADR 0004 (runtime adapters), 0008 (delivery modes), 0009 (project-owned extensions).
- Issue #121.
