# 0020: The Policy Judges Dynamic Assignments, Shell Aliases, and Callbacks

**Date**: 2026-10-22
**Status**: Accepted — Amends [0013](./0013-read-only-agents-and-hidden-subcommands.md)

## Context

The decisions in template ADR 0013 say which listed git configuration keys and environment variables the policy judges when a line sets them, and template ADR 0016 makes a read-only agent run only allowlisted plain commands. Both judge a variable by its literal name: `declare GIT_PAGER=...` is judged, and `X=docker; $X rm -f x` is not, as plain `$X rm -f x` is not.

Ticket 14.4 (#264) found forms that reach a listed variable, or run a command, without the policy reading either, although the plain form asks or is denied. PR #272 closed them over three review rounds:

- A variable named by an expansion (`R=GIT_PAGER; declare "$R=docker rm -f x"; git log`) was allowed while the literal form is denied.
- A shell alias set on one line and used on a later one (`alias p='docker rm -f x'`, then `p`) was allowed. Bash expands an alias on a later line when `expand_aliases` is set, and the Claude Code shell sets it.
- Review round 1 reproduced in bash that an alias value with an open quote takes in the words that follow it: `alias p='echo "'`, then `p x" ; echo SPLICED ; p "` runs `echo SPLICED`. The policy, which rebuilt the expansion as the value plus the words, never saw that command.
- `eval --`, option groups (`wait -np "$R"`), and `--` (`getopts -- ab "$R"`) skipped the new checks, and `mapfile -C <callback>` ran a command the policy did not judge.
- Round 2 found that lexing every command twice pushed the 100 KB brace test past its one second limit on CI; the extra lexing is now limited to the builtins that need it.

None of these rules is listed in template ADR 0013 or 0016, so a reader had to read `policy.py` to learn what is judged and what is not.

## Decision

The policy judges these forms for every agent. Each decision moves toward ask or deny from the allow of the plain form; none moves toward allow.

1. **Dynamic assignment names.** A word whose variable name the shell expands (`"$R=..."`, `$R=...`, `"${R}=..."`, `"$(cmd)=..."`) can name any listed variable, so it asks. This covers the declaration builtins (`declare`, `export`, `typeset`, `readonly`, `local`, also after `builtin`), `printf -v`, `read`, `mapfile`/`readarray`, `getopts`, `let`, `wait -p`, and a leading assignment in the script `eval` runs. When the form carries a value (`declare "$R=..."`, `eval "$R=..."`), the value is also judged as a command line, as the literal form's value is.
2. **Option groups and `--`.** For these builtins the policy reads arguments as bash does: redirections and their targets (here-strings included) are removed first; short options are read in groups (`-np var`, `-rp x`, `-ra var`); an option that takes a value consumes the next word; reading stops at `--` or the first operand. `eval` drops one leading `--` before its text is judged, so `eval -- "..."` decides like `eval "..."`. `printf` keeps the stricter scan for any word that starts with `-v`.
3. **Shell aliases.** An alias set on the line has its value judged as a command line wherever it is set, and a later use is expanded as bash does: the value replaces the command word, aliases of aliases are followed, a value ending in a space expands the next word, and a name is not expanded twice in one chain (`alias ls='ls --color'` stays allowed). An alias value that is not a complete command line (an open quote, a trailing backslash, a comment, a here-document, unbalanced parentheses, or an open compound command) asks, where it is set and where it is used, because bash puts the value into its input before it parses it.
4. **Mapfile callbacks.** The callback of `mapfile -C` or `readarray -C` (`-C cb`, `-Ccb`, `-tC cb`) is judged as a command line, as an `eval` value is; one the shell expands asks.

**The deliberate gap.** An unlisted variable used as the command word (`X=docker; $X rm -f x`) stays allowed, as plain `$X rm -f x` is: the policy judges only the listed variables and the command words it can read, as template ADR 0013 states. A read-only agent is denied both under template ADR 0016. The same holds for `a=alias; $a p=...`.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Leave the forms to `policy.py` and its tests | A reader of the decisions cannot tell what is judged or why `$X rm -f x` is allowed. |
| Ask for every alias, or for every expanded variable name | Aliases such as `alias ll='ls -l'` and names such as `read -r line < "$f"` are common and harmless; the policy would ask on ordinary lines. |
| Judge an alias by rebuilding the expansion from its value and words | Bash expands the alias text before parsing, so an open quote splices later words in; the rebuilt line misses the spliced command. |
| Also judge an unlisted variable as the command word | Plain `$X rm -f x` is allowed for the main session, so the policy would judge the indirect form more strictly than the direct one, and would need to track values through the shell. |
| Fold these rules into template ADR 0013 | An accepted ADR changes only in its status and link lines; the change has its own context and trade-offs. |

## Consequences

**Positive**:
- A reader finds the rules and the gap in the decisions, not only in `policy.py`.
- A listed variable and a command cannot be reached through an expanded name, an alias, or a callback with a decision weaker than the plain form's.
- Ordinary lines stay allowed: `read -r line < "$f"`, `mapfile -t arr < "$f"`, `IFS=, read -r a b <<< "$line"`, `alias ll='ls -l'`.

**Negative / Trade-offs**:
- An alias value with a multi-line compound command asks, though it is safe, because the policy cannot tell it from a splice.
- `printf -v "x_${i}"` asks, because its name is expanded; the review accepted this as rare.
- The gap stays: `X=docker; $X rm -f x` is allowed for the main session and the implementer.
- Each new builtin or option that assigns a variable or runs a command needs its own rule; the list in Decision item 1 is not closed by construction.

## Validation

`.agents/policy/tests` hold a test for each form: the gap tests fail on the sprint 14 base and pass at the PR #272 head, and the stay-allowed tests pass on both. PR #272 replayed the policy suite's unique calls against the base and the head and found none that moved toward allow. `python3 -m unittest discover -s .agents/policy/tests` keeps them passing.
