# Architectural Decision Records

Template decisions: owned by the template and refreshed by `scripts/install.sh --update`. Cite them as "template ADR NNNN". A project's own ADRs live in `docs/adr/`.

| #    | Title                                                                                                  | Status   | Date       |
| ---- | ------------------------------------------------------------------------------------------------------ | -------- | ---------- |
| 0001 | [Agent Orchestration Design](./0001-agent-orchestration-design.md)                                     | Accepted | 2026-09-20 |
| 0002 | [Universal CI/CD Orchestration Architecture](./0002-universal-ci-cd-orchestration.md)                  | Accepted | 2026-09-20 |
| 0003 | [Hierarchical Branching & Context Governance](./0003-hierarchical-branching-and-context-governance.md) | Accepted (amended by 0043) | 2026-09-22 |
| 0004 | [Runtime Adapter Layering](./0004-runtime-adapter-layering.md)                                         | Accepted (agent parameter added by 0013; amended by 0058, 0059, 0061) | 2026-09-25 |
| 0005 | [Opt-in Delivery Controls and an Honest Coverage Gate](./0005-opt-in-delivery-controls.md)             | Accepted (`agent_ticket_merge` superseded by 0008; size count amended by 0024) | 2026-09-28 |
| 0006 | [Optional Project Board Sync Component](./0006-optional-project-board-sync.md)                         | Accepted (event model superseded by 0010) | 2026-09-28 |
| 0007 | [Verified Agent Merges](./0007-verified-agent-merges.md)                                               | Accepted (routes superseded by 0008; review gate amended by 0014; behind cap amended by 0022; size gate amended by 0024; merge integrity gate amended by 0070) | 2026-09-28 |
| 0008 | [Delivery Modes (Supervised, Delegated, Prototype)](./0008-delivery-modes.md)                          | Accepted (amended by 0022, 0025, 0040, 0046, 0051) | 2026-09-29 |
| 0009 | [Project-Owned Extensions](./0009-project-owned-extensions.md)                                         | Accepted (light job runners amended by 0012; `ci_runs_on` retired by 0044) | 2026-09-30 |
| 0010 | [Project Board Sync as a Reconciler](./0010-board-reconciler.md)                                       | Accepted (amended by 0017, 0018, 0019, 0031, 0033, 0043, 0060) | 2026-10-05 |
| 0011 | [The Integrator Owns Changelog Entries in Sprint PRs](./0011-sprint-changelog-ownership.md)           | Accepted | 2026-10-06 |
| 0012 | [Repository Variables Choose the Light Jobs' Runners](./0012-light-job-runner-variables.md)        | Accepted (amended by 0044) | 2026-10-09 |
| 0013 | [The Policy Sees Hidden Subcommands, and Reviewers Are Read-Only](./0013-read-only-agents-and-hidden-subcommands.md) | Accepted (command scope amended by 0016; dynamic names, aliases, and callbacks amended by 0020; amended by 0026, 0040) | 2026-10-17 |
| 0014 | [Only Reviewer Agents Post Review Verdicts](./0014-verdict-provenance.md) | Accepted (amended by 0025, 0061, 0062, 0063) | 2026-10-17 |
| 0015 | [A Project Delivery Overlay for Agent Roles](./0015-project-delivery-overlay.md) | Accepted | 2026-10-17 |
| 0016 | [Read-Only Agents Run Only Allowlisted Plain Commands](./0016-read-only-allowlist.md) | Accepted (amended by 0021, 0034) | 2026-10-18 |
| 0017 | [Unworked Tickets Return to the Backlog When a Sprint Closes](./0017-unworked-tickets-return-to-backlog.md) | Accepted (amends 0010; amended by 0018) | 2026-10-21 |
| 0018 | [An Open `Refs` PR Keeps a Ticket Integrated](./0018-refs-pr-keeps-ticket-integrated.md) | Accepted (amends 0010, 0017) | 2026-10-21 |
| 0019 | [Zero-Padded Milestone Numbers](./0019-zero-padded-milestone-numbers.md) | Accepted (amends 0010; amended by 0035) | 2026-10-21 |
| 0020 | [The Policy Judges Dynamic Assignments, Shell Aliases, and Callbacks](./0020-policy-judges-dynamic-assignments-and-aliases.md) | Accepted (amends 0013) | 2026-10-22 |
| 0021 | [A `review_commands` Entry May Name a Repository Script](./0021-review-commands-name-repository-scripts.md) | Accepted (amends 0016; amended by 0023) | 2026-10-24 |
| 0022 | [The Behind Cap Counts Merged PRs, Not Commits](./0022-behind-cap-counts-merged-prs.md) | Accepted (amends 0007, 0008) | 2026-10-24 |
| 0023 | [No `review_commands` Entry Runs a Writing Script or an Unchecked Path](./0023-review-commands-never-run-writing-scripts.md) | Accepted (amends 0021) | 2026-10-24 |
| 0024 | [The PR Size Cap Counts Code Lines Outside `pr_size_exclude`](./0024-pr-size-cap-counts-code-lines.md) | Accepted (amends 0005, 0007) | 2026-10-24 |
| 0025 | [The Installer and the PR Hygiene Script Are Protected by Default](./0025-installer-and-pr-checks-are-protected.md) | Accepted (amends 0008, 0014; amended by 0026; fallback amended by 0027; earlier defaults amended by 0028; kept-list notice amended by 0029) | 2026-10-24 |
| 0026 | [Reviewers Check a PR Against Its Base With the Base's Own Helper](./0026-reviewer-base-check.md) | Accepted (amends 0013, 0025; amended by 0028) | 2026-10-25 |
| 0027 | [The Helper's Fallback Protects the Full Default, the Installer Requires Only the Core](./0027-protected-paths-fallback-holds-full-default.md) | Accepted (amends 0025) | 2026-10-25 |
| 0028 | [The Installer Updates Every Earlier Default Protected Paths List](./0028-installer-updates-every-earlier-default.md) | Accepted (amends 0025, 0026) | 2026-10-25 |
| 0029 | [The Kept-List Notice Names Only Defaults a Newer Release Added](./0029-kept-list-notice-names-only-new-defaults.md) | Accepted (amends 0025; amended by 0030) | 2026-10-26 |
| 0030 | [The Installer Compares Any Template Version With One Parser](./0030-installer-compares-any-template-version.md) | Accepted (amends 0029) | 2026-10-26 |
| 0031 | [Named Bot Authors Skip the Issue Reference Check](./0031-bot-authors-skip-the-issue-reference.md) | Accepted (amends 0010; amended by 0032) | 2026-10-26 |
| 0032 | [The Command Policy Denies Agent Pushes to Bot Branches](./0032-policy-denies-pushes-to-bot-branches.md) | Accepted (amends 0031; amended by 0036) | 2026-10-26 |
| 0033 | [A Milestone Closes When Its Release Reaches the Default Branch](./0033-release-reaches-default-branch.md) | Accepted (amends 0010) | 2026-10-29 |
| 0034 | [Option Rules and Literal Assignments for `review_commands`](./0034-option-rules-and-literal-review-assignments.md) | Accepted (amends 0016; amended by 0048) | 2026-10-29 |
| 0035 | [A Release Tag Message Follows the Configured Pattern](./0035-release-tag-pattern-setting.md) | Accepted (amends 0019; amended by 0037, 0041) | 2026-10-29 |
| 0036 | [The Command Policy Judges Pushes That Do Not Name Their Branch](./0036-policy-judges-unnamed-push-destinations.md) | Accepted (amends 0032; amended by 0045) | 2026-10-29 |
| 0037 | [Every Release Tag Gets a GitHub Release With Its Changelog Notes](./0037-github-release-for-every-tag.md) | Accepted (amends 0035; amended by 0038, 0039, 0041, 0052) | 2026-10-29 |
| 0038 | [Backfilled Releases Take Normalised Titles and Default-Branch Notes](./0038-backfilled-release-titles-and-notes.md) | Accepted (amends 0037; amended by 0039) | 2026-10-29 |
| 0039 | [GitHub Releases Take a Project-Named Title and Short Summary Notes](./0039-release-title-and-summary-notes.md) | Accepted (amends 0037, 0038; amended by 0042) | 2026-10-31 |
| 0040 | [The Lead Owns Every Session, and a Session Ends With No Running Children](./0040-agent-session-lifecycle.md) | Accepted (amends 0008, 0013) | 2026-10-31 |
| 0041 | [One Release Standard for Every Project](./0041-one-release-standard.md) | Accepted (amends 0035, 0037) | 2026-10-31 |
| 0042 | [The Highlights Block Is a Section's First Group, and Backfilled Notes Link the Ref They Read](./0042-highlights-first-group-and-ref-link.md) | Accepted (amends 0039) | 2026-10-31 |
| 0043 | [A Hotfix Lane Into `main` With an Immediate Back-Merge](./0043-hotfix-lane-into-main.md) | Accepted (amends 0003, 0010; amended by 0052) | 2026-10-31 |
| 0044 | [CI Runners Come From Repository Variables, Never From Code](./0044-ci-runners-from-repository-variables.md) | Accepted (amends 0009, 0012) | 2026-10-31 |
| 0045 | [The Command Policy Judges Helper-Path Pushes, Upstreams, and Contents Input](./0045-policy-judges-push-residuals.md) | Accepted (amends 0036; amended by 0046) | 2026-10-31 |
| 0046 | [A Push That Deletes a Remote Ref Is a Human-in-the-Loop Gate](./0046-remote-ref-delete-gate.md) | Accepted (amends 0008, 0045; amended by 0072, 0073) | 2026-10-31 |
| 0047 | [A Reviewed History Rewrite Keeps the Tree and the Base](./0047-reviewed-history-rewrite.md) | Accepted | 2026-10-31 |
| 0048 | [Project Rules Can Match a Command's Leading Assignments](./0048-project-rules-match-leading-assignments.md) | Accepted (amends 0034) | 2026-11-01 |
| 0049 | [A Project Records the Template Version Only in `template_version`](./0049-template-version-in-config-only.md) | Accepted | 2026-11-02 |
| 0050 | [A Project Can Let the Reviewer Rely on CI for the Full Gate Runs](./0050-reviewer-local-gates-switch.md) | Accepted (amended by 0054, 0057) | 2026-11-02 |
| 0051 | [A Ticket PR Into a Sprint Branch May Change Safe Config Keys](./0051-safe-config-keys-in-sprint-merges.md) | Accepted (amends 0008; amended by 0053) | 2026-11-02 |
| 0052 | [CI Publishes the Release Tag and GitHub Release on the Release Merge](./0052-ci-publishes-the-release-on-the-merge.md) | Accepted (amends 0037, 0043) | 2026-11-02 |
| 0053 | [The Quality Gate Bounds the Project Setup and Teardown Steps](./0053-bound-project-setup-and-teardown.md) | Accepted (amends 0051) | 2026-11-05 |
| 0054 | [The Integrator Verifies the Sprint Tip From CI](./0054-integrator-verifies-the-sprint-tip-from-ci.md) | Accepted (amends 0050; amended by 0056) | 2026-11-06 |
| 0055 | [A Pull Request From a Push-Covered Branch Takes Its Gate From the Push Run](./0055-one-gate-per-commit-on-a-push-covered-pr.md) | Accepted | 2026-11-06 |
| 0056 | [The Tip Check Ignores a Run Replaced in a Queue](./0056-ignore-a-run-replaced-in-a-queue-on-the-tip.md) | Accepted (amends 0054) | 2026-11-06 |
| 0057 | [The Lead Waits for CI Before a Review, and Local Gates Run in Parts](./0057-the-lead-waits-for-ci-before-a-review.md) | Accepted (amends 0050) | 2026-11-07 |
| 0058 | [Neo Is a Supported Runtime Through a Policy-Only Adapter](./0058-neo-runtime-adapter.md) | Accepted (amends 0004) | 2026-11-09 |
| 0059 | [Cursor and Grok Build Are Supported Runtimes Through Policy-Only Adapters](./0059-cursor-and-grok-build-runtime-adapters.md) | Accepted (amends 0004; amended by 0061, 0063, 0071) | 2026-11-09 |
| 0060 | [The Board Sync Adopts Orphan PRs Behind a Switch and Names Each Ticket's PR](./0060-board-sync-adopts-orphan-prs.md) | Accepted (amends 0010) | 2026-11-09 |
| 0061 | [Cursor Parity Builds on the Payloads Cursor Really Sends](./0061-cursor-parity-from-live-payloads.md) | Accepted (amends 0004, 0014, 0059; amended by 0063, 0071) | 2026-11-19 |
| 0062 | [The Merge Helper Logs `queued` and `unknown` Outcomes](./0062-merge-helper-queued-and-unknown-outcomes.md) | Accepted (amends 0014) | 2026-11-19 |
| 0063 | [Reviewer Verdicts Come Only From Recorded Reviewer Roles](./0063-recorded-reviewer-roles.md) | Accepted (amends 0014, 0059, 0061; amended by 0070) | 2026-11-19 |
| 0064 | [Tickets Declare Structured Ownership, and Same-Wave Overlap Is Checked](./0064-structured-ticket-ownership-and-wave-overlap.md) | Accepted | 2026-11-22 |
| 0065 | [Antigravity Reviewer Parity Through Launch-Bound Roles](./0065-antigravity-launch-bound-reviewer-route.md) | Accepted (amends 0063) | 2026-11-22 |
| 0066 | [An Implementer May Answer a Finding With a Disproof](./0066-implementer-disproof-answers.md) | Accepted | 2026-11-22 |
| 0067 | [Implementers Push Each Green Slice Within a 200-Turn Budget](./0067-implementer-turn-budget.md) | Proposed | 2026-11-27 |
| 0068 | [File-Tool Writes Are Judged by the Command Policy](./0068-file-tool-policy.md) | Accepted (amended by 0070) | 2026-11-28 |
| 0069 | [Roles That Push Hold No Web Tools](./0069-write-role-tool-separation.md) | Accepted | 2026-11-28 |
| 0070 | [Role and Git-Directory Limits Rest on Sandboxes and State Checks, Not Shell Parsing](./0070-enforcement-without-shell-parsing.md) | Accepted (amends 0007, 0063, 0068; amended by 0074, 0075, 0076) | 2026-12-10 |
| 0071 | [Grok Build Is the One Interface; Cursor Support Is Removed](./0071-grok-build-one-interface.md) | Accepted (amends 0059, 0061) | 2026-12-14 |
| 0072 | [The Janitor's Batch Delete Is the Main Session's](./0072-janitor-batch-delete-is-the-main-sessions.md) | Accepted (amends 0046; amended by 0073) | 2026-12-16 |
| 0073 | [Under `remote_cleanup: ci` the Sprint PR Merge Confirms Its Branch Deletes](./0073-sprint-merge-confirms-its-branch-deletes.md) | Accepted (amends 0046, 0072) | 2026-12-19 |
| 0074 | [The Lead Runs `git fsck` After Its Pull, Before Any Merge Helper](./0074-fsck-after-the-lead-pull.md) | Accepted (amends 0070) | 2026-12-23 |
| 0075 | [An Orphaned Timestamp Cache of the Checker's Own Tag Passes Check (c)](./0075-orphaned-caches-pass-check-c.md) | Accepted (amends 0070) | 2026-12-23 |
| 0076 | [The Template Ships the Claude Code Sandbox Block Switched Off](./0076-claude-code-sandbox-ships-off.md) | Accepted (amends 0070) | 2026-12-24 |
| 0077 | [A Stated-Form Deny on a Compound Line Splits the Line](./0077-stated-form-deny-splits-a-compound-line.md) | Accepted | 2026-12-24 |
| 0078 | [Reviews and Skill Behaviour Are Measured by Opt-In Evals Built From Real Escapes](./0078-eval-methodology.md) | Accepted | 2026-12-27 |
