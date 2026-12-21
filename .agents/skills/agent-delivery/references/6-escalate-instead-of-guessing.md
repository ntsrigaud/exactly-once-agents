## 6. Escalate Instead of Guessing

Stop, record the state in `docs/tasks/<sprint>.md`, and ask the maintainer when:
- the reviewer loop posts more `CHANGES` verdicts than `max_review_iterations` (Section 3, step 4);
- a change needs a `protected_paths` file (agent rules, CI, and the project's listed manifests);
- the acceptance criteria are ambiguous or conflict with the code;
- an Implementer reports that no listed scope covers its area (`git-orchestration` Section 3, Standard Scopes): the Lead checks the reason against `git_scopes` and the history of the files (`git log --format=%s -- <file>`), and either tells the Implementer which listed scope covers the area, or adds the scope with its matching label in a ticket PR (`git_scopes` is a safe key: the helper merges a ticket PR into the sprint branch that changes only safe keys, template ADR 0051). Never add a synonym or a narrower duplicate, and the Implementer never picks a scope with another meaning to pass `scripts/pr_checks.py`;
- a PR is closed without merging, or the same failure repeats after two fixes (`AGENTS.md` Two-Strike Circuit Breaker).
