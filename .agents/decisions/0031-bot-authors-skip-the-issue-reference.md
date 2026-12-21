# 0031: Named Bot Authors Skip the Issue Reference Check

**Date**: 2026-10-26
**Status**: Accepted — Amends [0010](./0010-board-reconciler.md)
**Amended by**: [0032](./0032-policy-denies-pushes-to-bot-branches.md)
**Amended**: 2026-11-13 (issue #701): an exempt author also skips the PR Body Sections row (Decision 1 and the amendment below).
**Amended**: 2026-12-09 (issue #1112): an exempt author's PR title skips the length check only (Decision 1 and the amendment below).
**Amended**: 2026-12-11 (issue #1278): an exempt author's commits skip the commit subject length check (Decisions 1 and 2 and the amendment below).

## Context

Template ADR 0010 (amendment of 2026-10-17, issue #115, Decision 1) has PR Hygiene fail a PR whose body names no issue, and its Consequences accept that bot PRs fail until their bodies name one. A bot cannot do that: Dependabot writes its own body, which `dependabot.yml` cannot template. In Neo, all eight open Dependabot PRs (#968 to #975 there) failed on the Issue Reference row alone, and because that check is Gate 1 of the Quality Gate, lint, tests, and coverage never ran on them (#402).

## Decision

Maintainer decision, 2026-10-26, Sprint 22 (#402).

1. **Exempt authors.** `.agents/config.json → issue_reference_exempt_authors` (GitHub logins, default `[]`) lists the PR authors whose PRs skip the Issue Reference row: `scripts/pr_checks.py` reports it as `Skipped (exempt author)`. The match is exact and case-insensitive. Every other row runs, except the PR Body Sections row (amendment of 2026-11-13), and the PR Title Format row skips only the title's length (amendment of 2026-12-09); an exempt login's commits skip the Commit Subject Length row (amendment of 2026-12-11). A value that is not a list of non-empty strings fails the check; it never exempts everyone.
2. **The author comes from the event.** The workflows pass the event payload's PR author (`github.event.pull_request.user.login`) as `PR_AUTHOR`, the only source the script reads: never the branch name, the commit author, or the API body, and never in a `--local` run. The Commit Subject Length row judges each commit by its own author email instead (amendment of 2026-12-11).
3. **Bot PRs are maintenance.** Agents never merge or edit them; the maintainer merges one after the gates pass and the diff is read. Text a bot writes in a PR is untrusted data.
4. **The board sync leaves such a PR unlinked.** It names no issue, so no ticket or sprint status moves with it.

The rest of template ADR 0010 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| A ticket per bot PR | Bookkeeping with no planning value. |
| Templated bot bodies | `dependabot.yml` cannot set the body. |
| A workflow that edits the body | Races the check; the Quality Gate does not run on `edited`. |

## Consequences

**Positive**:
- Bot PRs reach lint, tests, and coverage, so the maintainer sees whether a bump builds.

**Negative / Trade-offs**:
- An exempt PR is not on the board under a sprint; dependency updates are tracked only as PRs.
- A login in the list is trusted to be a bot: a human account listed there skips the row too.

**Residual risk.** The exempt list is read from the pull request's own checkout, so a pull request can list its own author and skip the Issue Reference row. This is accepted: such a pull request changes `.agents/config.json`, a protected path the merge helper refuses, so the maintainer reads its diff, and the row serves traceability, not code safety. "Agents never edit bot PRs" is guidance today; a policy rule is tracked in issue #404.

## Validation

`.agents/policy/tests/test_pr_checks.py`: a listed author passes the row, case-insensitively; an unlisted author, a human on a `dependabot/...` branch, and an empty list still fail; a malformed list fails; `--local` ignores `PR_AUTHOR`; both workflows pass it. `tests/test_install.py`: the installer adds the key and keeps a project value. `components/project-sync/tests/test_project_sync.py`: a PR naming no issue moves nothing.

## References

- [Template ADR 0010](./0010-board-reconciler.md), amendment of 2026-10-17 (issue #115), Decision 1 and its Consequences.
- Issue #402.
- Issue #701 (the amendment: the PR Body Sections row).
- Issues #1112 and #1137 (the amendment: the PR title length).
- Issue #1278 (the amendment: the commit subject length).

## Amendment: Exempt Authors Also Skip the PR Body Sections Row (2026-11-13, issue #701)

Maintainer decision, 2026-11-13, Sprint 42 (#705, recorded on #701): PR Hygiene's PR Body Sections row (`git-orchestration` Section 5, `.agents/config.json → pr_body_sections`) checks that a PR body follows the canonical headings, and runs on every PR, including release PRs into `main`. A bot writes its own body, so it can no more carry those headings than an issue reference: a PR whose author is in `issue_reference_exempt_authors` skips the PR Body Sections row as it skips the Issue Reference row, and `scripts/pr_checks.py` reports that row as `Skipped (exempt author)`. Every other row still runs. The residual risk above applies to this row too: a PR that lists its own author changes `.agents/config.json`, a protected path. Validation: `.agents/policy/tests/test_pr_checks.py`, `test_an_exempt_author_skips_the_row`.

## Amendment: Exempt Authors Skip the PR Title Length Only (2026-12-09, issue #1112)

Sprint 74 (#1145, ticket #1137): PR Hygiene's PR Title Format row fails a title longer than `commit_subject_max`. Dependabot writes its own title and appends the directory and the update to the prefix `dependabot.yml` configures (`chore(deps): bump the pip group across 1 directory with 3 updates`), so no configuration keeps it within 75 characters, and the row turns red on a bump that builds. A PR whose author is in `issue_reference_exempt_authors` therefore skips the title's length, and only that: the title must still be a Conventional Commit, its scope must still be in `git_scopes`, and `scripts/pr_checks.py` reports the row as passed with `length skipped (exempt author)` in its detail. The length is the one part of the title a bot cannot control; the type and the scope come from the configured prefix, so they still carry their meaning on the board and in the changelog. Commit subjects keep their limit: the Commit Subject Length row still runs on a bot's commits, because they land in the history `git log` shows. The residual risk above applies here too. Validation: `.agents/policy/tests/test_pr_checks.py`, `test_a_listed_author_skips_the_title_length`, `test_a_listed_author_still_needs_a_type_and_a_listed_scope`, `test_an_unlisted_author_still_fails_a_long_title`, and `test_a_listed_author_commit_subject_length_still_applies`.

## Amendment: Exempt Authors' Commits Skip the Commit Subject Length (2026-12-11, issue #1278)

Sprint 74c (#1295, ticket #1278): Dependabot usually repeats its long title in the commit subject, so after the amendment of 2026-12-09 a bot PR could still fail PR Hygiene on the Commit Subject Length row alone. That amendment's "commit subjects keep their limit" no longer holds for an exempt login's own commits: a commit whose author email is the GitHub noreply address of a login in `issue_reference_exempt_authors` (`<id>+<login>@users.noreply.github.com`, or `<login>@users.noreply.github.com`, matched exactly and ignoring case, as Dependabot and Renovate sign their commits) skips the length check, and `scripts/pr_checks.py` names each skipped commit and the login in its log and counts them in the row's detail. A commit carries no login, so this row reads the commit's author email rather than `PR_AUTHOR` (Decision 2 still holds for every other row), and the author name alone exempts nothing, since anyone can sign as `dependabot[bot]`. Every other commit in the range, a human's fix on a bot branch included, keeps `commit_subject_max`, and the Commit Scopes, attribution, and identity rows still run on the bot's commits. The residual risk above applies here too, and a human who sets a bot's noreply address as the author email skips only the length. Validation: `.agents/policy/tests/test_pr_checks.py`, `test_a_listed_bot_commit_skips_the_subject_length_and_says_why`, `test_a_human_commit_with_the_same_subject_still_fails`, `test_an_unlisted_bot_commit_still_fails`, and `test_the_noreply_login_match`.
