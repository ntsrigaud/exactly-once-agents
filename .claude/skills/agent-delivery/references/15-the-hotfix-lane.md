## 15. The Hotfix Lane

(template ADR 0043; commands in `git-orchestration` Section 9, Hotfix Lane) A production defect that the maintainer approves as a hotfix, at most one at a time, runs outside any sprint branch.

### The Hotfix PR

The Lead creates the hotfix milestone, its patch sprint, the hotfix ticket and the back-merge issue, then starts one Implementer with the ticket. The Implementer cuts `hotfix/X.Y.Z+1-<slug>` from the release tag `vX.Y.Z` on `main`, not from a sprint branch or `dev`, whatever its worktree started from, and opens the PR into `main` with the fix, its tests, the version bump, and the `## [X.Y.Z+1]` section of `CHANGELOG.md` with its `### Highlights` block: the one PR in which an Implementer edits `CHANGELOG.md`, because it is the patch's release PR and no Integrator runs. A Reviewer reviews it as any ticket PR (Section 3), and only the maintainer merges it: `scripts/agent_merge.py` refuses the base `main`, and agents never tag or publish the Release.

### After the Release

Right after the release, the Lead opens the back-merge PR from `main` into `dev` and watches it (Section 4) until the maintainer merges it; then every open sprint branch takes the fix from `dev` through a catch-up PR (the maintainer merges the catch-up PRs, since `scripts/agent_merge.py` refuses them), and the Lead asks the running Implementers to rebase their ticket branches. The Lead adds the hotfix note to the next sprint review.
