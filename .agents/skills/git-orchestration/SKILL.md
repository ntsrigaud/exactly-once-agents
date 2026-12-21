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

- Section 1, The Atomic Commit Principle ("One Intent"): `references/1-atomic-commit-principle.md`. Read before staging or committing: one intent per commit, and single-file staging.
- Section 2, Strict Separation of Moves/Renames from Content Edits: `references/2-moves-separate-from-edits.md`. Read before moving or renaming a file.
- Section 3, Conventional Commit Naming Standard: `references/3-conventional-commit-naming.md`. Read before writing a commit subject or PR title: types, scopes, length, body format, signing, sign-off, and no AI attribution.
- Section 4, Hierarchical Sprint & Ticket Sub-Branching Model: `references/4-sprint-and-ticket-branches.md`. Read before creating, rebasing, or cleaning up a branch: the branch hierarchy, ticket isolation, merge gates and authority, and the Hotfix Lane.
- Section 5, Pull Request Submission Standards: `references/5-pull-request-standards.md`. Read before pushing or opening a PR: the pre-push check, mandatory `gh pr create` flags, labels, the PR description template, untrusted review comment text, and command co-location.
- Section 6, Release Lifecycle & Release Notes Orchestration: `references/6-release-lifecycle.md`. Read when writing a changelog entry, release notes, or a release summary, or publishing a release: the entry style, `### Highlights`, and post-merge release publishing.
- Section 7, Issue Drafting: `references/7-issue-drafting.md`. Read before creating an issue.
- Section 8, Documentation Location Rules: `references/8-documentation-location-rules.md`. Read before saving a document: where each kind of content lives and whether it is committed.
