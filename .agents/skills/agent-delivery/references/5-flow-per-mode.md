## 5. Flow per Mode

**Without the sprint changelog PR** (template ADR 0011, amended): a project that writes `CHANGELOG.md` at release time, from the `## Changelog` sections of the merged PRs, sets `.agents/config.json → "sprint_changelog_pr": false` (absent means `true`). The Integrator then skips the changelog PR in every flow below and goes from the sprint verification to the acceptance review and the sprint PR. Ticket and sprint PR bodies keep their `## Changelog` section: they are what the release step reads. The merge helper refuses a `docs/sprint-<N>-changelog` PR while the switch is off, and refuses every PR while the value is not `true` or `false`; the installer stops on such a value too.

**Supervised**
1. The maintainer writes the tickets.
2. The Implementer opens a ticket PR.
3. The Reviewer loop runs (Section 3).
4. The maintainer reviews the PR, and the agents watch it (Section 4).
5. The maintainer merges.
6. When every ticket is merged, the Integrator opens the sprint's changelog PR into the sprint branch (Section 14), and the maintainer merges it.
7. The Integrator opens the sprint PR into `dev`, and the maintainer merges it.

**Delegated**
1. The Lead drafts the sprint issue and its tickets with the label `proposed`.
2. The maintainer approves by removing the label.
3. Implementers work in parallel, and the Reviewer loop merges each ticket.
4. The Integrator runs the full sprint verification and opens the sprint's changelog PR into the sprint branch (Section 14), which the Reviewer loop merges like a ticket PR. It then opens the sprint PR into `dev` with the evidence: the tickets, their verdicts and rounds, the AC-to-evidence table (Section 14), the test and coverage results, and a demo.
5. The Integrator watches the sprint PR, and the maintainer merges it (the go for the next sprint).

**Prototype**
1. The Lead creates `proto/<name>` from `dev` and plans its sprints within the maintainer's brief.
2. Tickets and sprints merge through the helper, with sprint PRs into `proto/<name>`. Before each sprint PR, the Integrator's changelog PR merges into the sprint branch (Section 14), as in the other flows.
3. When the prototype works end to end, the Integrator opens one PR `proto/<name>` → `dev` containing the demo steps, the test evidence, and the known gaps. It adds no changelog entries: the sprint PRs already carry them. Only then contact the maintainer, and watch that PR.
