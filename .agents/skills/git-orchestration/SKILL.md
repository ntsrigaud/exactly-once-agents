---
name: git-orchestration
description: >-
  Version control and pull request procedure. Use for any git operation: staging,
  committing, branching, rebasing, pushing, opening or describing a pull request, or
  preparing release notes. Enforces single-file atomic commits, Conventional Commits, and
  PR-only integration.
---

## Git Orchestration & Version Control Guidelines

This skill governs all version control operations to ensure Git history remains clean, traceable, and auditable. It is an index of its sections, as `AGENTS.md` Section 2 describes: "`git-orchestration` Section N" is the file under `references/` (relative to this skill's directory) whose name starts with `N-`.

## Sections

- Section 1, The Atomic Commit Principle ("One Intent"): `references/1-atomic-commit-principle.md`. Read before staging or committing, and when reviewing a PR's commits. Skip it otherwise. 2 KB.
- Section 2, Strict Separation of Moves/Renames from Content Edits: `references/2-moves-separate-from-edits.md`. Read before moving or renaming a file. Skip it otherwise. 1 KB.
- Section 3, Conventional Commit Naming Standard: `references/3-conventional-commit-naming.md`. Read before writing or reviewing a commit subject or PR title: types, scopes, body format, signing, no AI attribution. Skip it otherwise. 6 KB.
- Section 4, Hierarchical Sprint & Ticket Sub-Branching Model: `references/4-sprint-and-ticket-branches.md`. Read before creating, rebasing, or cleaning up a branch. The Reviewer never needs it. 11 KB.
- Section 5, Pull Request Submission Standards: `references/5-pull-request-standards.md`. Read before pushing or opening a PR: the pre-push check, `gh pr create` flags, labels, the body template. The Reviewer reads only Outside Owns, to judge each reason, and skips the rest. 19 KB.
- Section 6, Release Lifecycle & Release Notes Orchestration: `references/6-release-lifecycle.md`. Read when writing a changelog entry or release notes. The Implementer reads only the entry style and rule 1 for its `## Changelog` section; the Reviewer never needs it. 9 KB.
- Section 7, Issue Drafting: `references/7-issue-drafting.md`. Read before creating an issue. Skip it otherwise. 2 KB.
- Section 8, Documentation Location Rules: `references/8-documentation-location-rules.md`. Read before saving a document. Skip it otherwise. 1 KB.
- Section 9, Hotfix Lane: `references/9-hotfix-lane.md`. Read before planning, branching, opening, reviewing, or back-merging a hotfix. Skip it in a sprint. 12 KB.
- Section 10, Post-Merge Release Publishing: `references/10-release-publishing.md`. Read when publishing a release. Skip it otherwise: agents never tag or publish. 14 KB.
