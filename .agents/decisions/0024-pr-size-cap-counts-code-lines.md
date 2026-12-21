# 0024: The PR Size Cap Counts Code Lines Outside `pr_size_exclude`

**Date**: 2026-10-24
**Status**: Accepted — Amends [0005](./0005-opt-in-delivery-controls.md), [0007](./0007-verified-agent-merges.md)
**Amended**: 2026-12-15 (issue #1330): over the cap, gate `size` counts a line git marks as moved once, set by `pr_size_moves` (see the amendment below).

## Context

Template ADR 0005 (Decision 3) made `max_pr_lines` a cap on the production lines a ticket PR changes, tests excluded, and template ADR 0007 made gate `size` of `scripts/agent_merge.py` enforce it on ticket PRs. The helper summed the additions and deletions of every changed file that is not a test, so an ADR, a README index row, and a guide counted as production lines.

Neo (ntsrigaud/Neo, template 0.17.0, Sprint 27, PR ntsrigaud/Neo#901) had about 303 lines of code and a 108-line ADR and guide. The helper refused it as "411 production lines changed; max_pr_lines is 400", and the maintainer had to merge a PR that two reviewers had approved (#300). The cap keeps review loads small, but prose is reviewed differently from code, and the ticket template asks for the ADR in the same PR as the code it explains: counting the ADR against the cap pushed tickets to split a decision from its implementation.

## Decision

Since 0.18.0 (#300), `max_pr_lines` counts **code lines**: the added and deleted lines of every changed file that is neither a test nor matched by a glob in the new `.agents/config.json` key `pr_size_exclude`.

- The default, also used when the key is absent or `null`, is `["**/*.md", "docs/**"]`. `[]` restores the old count: every file that is not a test.
- A renamed file is left out only when its old path is matched too. Deleted code lines still count.
- An invalid `pr_size_exclude` refuses every merge.
- Gate `size` prints the code lines and the excluded lines separately.
- `scripts/install.sh --update` writes the default into a project config that lacks the key and keeps a configured list (`scripts/install_migrations.json`).

The rest of template ADR 0005 (Decision 3: a ticket over the cap is split or lands behind a module that is not yet wired in) and the other gates of template ADR 0007 stand.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep counting every file that is not a test, and tell projects to raise the cap | A cap high enough for a ticket with its ADR lets a larger code change through; the cap would no longer bound the code reviewers read. |
| Keep the old count as the default, and let projects opt in to the exclusion | Every project that keeps ADRs with their code would hit the same refusal first. The maintainer chose the new default in the triage of #300, with release notes. |
| Exclude only `docs/**` | ADRs in `.agents/decisions/`, the README, and skill files are Markdown outside `docs/`. |

## Consequences

**Positive**:
- A ticket PR carries its ADR and documentation without counting them against the cap.
- A refusal names the code and excluded line counts, so a reader sees what the cap measured.

**Negative / Trade-offs**:
- A project with `max_pr_lines` set now allows more changed lines in total; one that wants the old count sets `pr_size_exclude` to `[]`.
- Code kept in Markdown files, or under `docs/`, is not counted unless the project narrows the list.

## Validation

`.agents/policy/tests/test_agent_merge.py`, with a fake `gh`: a PR with 303 code lines and 108 lines of Markdown and `docs/` merges under a cap of 400, one with 401 code lines is refused with both counts, deleted code lines count, a renamed file counts unless both paths are excluded, `[]` restores the old count, and an invalid `pr_size_exclude` refuses the merge. `tests/test_install.py` adds the default on update and keeps a configured list.

## Amendment: A Moved Line Counts Once (2026-12-15, issue #1330)

Additions plus deletions count a moved line twice, once deleted from its old file and once added to its new one. A reviewed split of a large module could never pass under the cap, whatever its shape: in ntsrigaud/NeoTDF PR #382, 2,346 of 2,509 changed lines were moves, and the maintainer merged it by hand. A pure move is the cheapest change to review, since `git diff --color-moved` shows it mechanically.

- The new `.agents/config.json` key `pr_size_moves` sets how a moved line counts: `once` (the default, also when the key is absent or `null`) counts it on its added side only, `free` not at all, and `twice` as an addition and a deletion, the count above. An invalid value refuses every merge.
- Only over the cap, and not with `twice`, gate `size` reads git's move detection: the diff from the merge base to the head with `--color-moved=blocks` (git's minimum of 20 alphanumeric characters per moved block), `--color-moved-ws=no`, and fixed colors, limited to the counted paths. A line edited inside a moved block is not a move and counts on both sides. The PR payload's count stays the source: git's moved lines are only subtracted from it (the moved deleted lines with `once`, the moved added and deleted lines with `free`), so moves only lower the count.
- A git error, a parse whose added and deleted totals differ from `--numstat`, or git totals in the counted paths that differ from the payload's refuses the merge naming the cause; the helper never passes on doubt. The last one catches a text file that local gitattributes (`.git/info/attributes`, `core.attributesFile`) make binary to git, whose lines would otherwise drop out of the count.
- The gate line names the split, such as `310 code lines (300 moved, counted once, 10 other; cap 400)`.
- `scripts/model_route.py` keeps routing on the full count: a large move still has to be read.

A large move is sized under the cap by keeping each move in its own commits and showing the `--color-moved` evidence in the PR body; the recorded exception of a ticket is left for what the helper still refuses.

Validation: `.agents/policy/tests/test_agent_merge.py` (`MovedLinesSizeTest`, real repositories): a 300-line move with 10 other lines counts 310 by default and 610 with `twice`, 50 lines edited inside the block count on both sides, `free` counts none, the clone's color settings change nothing, an invalid value refuses every merge, and a git error, a parse that disagrees with `--numstat`, git totals that differ from the payload's, or a file local gitattributes mark `-diff` refuses naming it. `tests/test_install_report.py`: a fresh install writes `once`, and an update reports the key.

## References

- [Template ADR 0005](./0005-opt-in-delivery-controls.md), Decision 3: `max_pr_lines`.
- [Template ADR 0007](./0007-verified-agent-merges.md), Decision 1: gate `size`.
- Issue #300 and its triage of 2026-10-24; issue #334.
