# 0048: Project Rules Can Match a Command's Leading Assignments

**Date**: 2026-11-01
**Status**: Accepted — Amends [0034](./0034-option-rules-and-literal-review-assignments.md)

## Context

The shared command policy strips a simple command's leading `NAME=value` assignments and its wrappers (`env`, `sudo`, `nice`, `timeout`, `xargs`, `systemd-run`, ...) into its prefix before the rules run, and every rule, a project's `RULES` in `.agents/policy/project_policy.py` included (template ADR 0009), matches only the normalized segment after them. A project could therefore not write a rule about an assignment that changes how its program behaves: `GOFLAGS=-toolexec=/tmp/x go test` hides go flags from every option rule of template ADR 0034. Template ADR 0034's refused names (`GOFLAGS`, `GOENV`, `GOTOOLCHAIN`, ...) bound only the `review_commands` entries of read-only agents, so the implementer and the main session were not covered (#467, found in ntsrigaud/paddock, paddock#178, PR #400).

Paddock closed the gap with a raw-line `forbidden_patterns` regex in `.agents/config.json`, which bypasses the policy's own parsing. Its reviewers then found the forms such a regex cannot reasonably close: ANSI-C escapes in the name (`env G$'\x4f'FLAGS=x go test`), brace expansion (`env {G,}OFLAGS=x go test`), and names built from an expansion or a substitution (`env G${x}OFLAGS=x`, `env "$v=x"`, `env $(printf G)OFLAGS=x`, `xargs -I{} env {}=x`).

Maintainer decision (2026-10-31, recorded on #467): expose a segment's leading assignments to project `RULES`, a rule field matched against them, also after `env`, rather than applying template ADR 0034's refused names to every agent.

## Decision

1. **A rule field, `assignments`.** `Rule(action, pattern, reason, id="", assignments=None)` in `.agents/policy/policy.py`. With `assignments`, a regex, the rule applies to a simple command only when its `pattern` matches the normalized segment, as before, and `assignments` also finds a match (`re.search`) in one of the command's leading assignments. Without it (`None`, the default), a rule matches exactly as before. `_project_rules` refuses a value that is not a string or does not compile with `ValueError`, so a broken project file fails closed (template ADR 0009).
2. **What the assignments are.** The words of the command's prefix as the shell makes them, in order: quotes and escapes removed, braces expanded, `$'...'` decoded, a parameter expansion kept as written (`G${x}OFLAGS=x`). They are:
   - each bash assignment word before the program (`NAME=v`, `NAME+=v`, `NAME[i]=v`);
   - each word with a `=` that `env` or `sudo` takes before the program, as those programs read it, at any depth of the wrappers the policy unwraps (`timeout 5 env A=1 nice env GOFLAGS=x go`, `xargs env GOFLAGS=x go`), and the words of an `env -S` string, which the policy splices in place;
   - the bare `NAME` of `env -u NAME` (`-uNAME`, `--unset=NAME`), with no `=`, so a rule can deny unsetting a name too (`\AGOFLAGS(?:\+?=|\Z)`);
   - the values of `systemd-run -E` and `--setenv`.
   A command the policy reads from a string (`sh -c '...'`, `bash -c`, `eval '...'`, a heredoc or here-string fed to a shell) or that a runner starts (`xargs`, `find -exec`) has the assignments of the command that runs it before its own, at every depth, since its process inherits them: `GOFLAGS=x sh -c 'go test'`, `env GOFLAGS=x bash <<< 'go test'`, `GOFLAGS=x xargs sh -c 'go test'`, and `sudo GOFLAGS=x sh -c "bash -c 'go test'"` all give `go test` the assignment `GOFLAGS=x`. They do not reach a later command of the outer line (`GOFLAGS=x sh -c 'ls'; go test`). A word whose name is quoted or escaped (`"GOFLAGS"=x go test`, `GO\FLAGS=x go test`) is a command word to bash, not an assignment, and it still counts: the field over-matches, as `option_rules` do (template ADR 0034), and needs no reading of the lexer's quoting.
3. **Substitutions.** A substitution reads as empty in the words the rules see, so `env $(printf G)OFLAGS=x go test` would read as `OFLAGS=x`. When a project rule has `assignments` and the line holds `$(` or a backquote, the policy also reads the line's marked parse, which keeps a `$` in place of each substitution (template ADR 0014), and matches the rules with `assignments` against its commands as well. A match there only adds a decision.
4. **The documented pattern.** `Rule`'s docstring in `policy.py` carries the example a project copies into `project_policy.py`, and a test runs it:
   - `Rule("deny", r"\Ago(?=\s|\Z)", reason, "go-env", assignments=GO_NAMES)`, where `GO_NAMES` matches a listed name (`GOFLAGS`, `GOENV`, `GOTOOLCHAIN`, `CC`, `CXX`, `CGO_*FLAGS`) followed by `[`, `=`, `+=`, or nothing, or any assignment whose name is not written out, `\A(?![A-Za-z_][A-Za-z0-9_]*(?:\[|\+?=|\Z))`: an expansion, a substitution, or xargs's `{}`. No parser knows such a name's value, so the rule denies it for the program it names.
   - `export GOFLAGS=x; go test` is two statements: `export` is the program of the first, and `GOFLAGS=x` is its argument, not a leading assignment, while `go test` has none. A project denies it with a segment rule on the declaration builtins, `\A(?:export|declare|typeset|readonly|local)\s.*\bGOFLAGS\b`, which also denies the bare `export GOFLAGS` after `read -r GOFLAGS`, `printf -v GOFLAGS`, or `: ${GOFLAGS:=x}`.
   Applied for every caller, the pair denies `GOFLAGS=... go ...` and `env GOFLAGS=... go ...` in every form above, and leaves `GOOS=linux GOARCH=arm64 go test -c -o /dev/null ./...` allowed for the main session and the implementer, and for a reviewer whose `review_commands` entry names it.
5. **Template ADR 0034 is unchanged in force.** Its refused names still bound `review_commands` entries for read-only agents; this field is how a project applies a list of its own to every caller and program it chooses.
6. **Unchanged.** Over every string constant of `.agents/policy/tests/test_policy.py` (3,767 strings), evaluated at the base of this change (052de8c) and after it for the main session, the implementer, the integrator, and the reviewer, with an empty configuration and no project rules, no decision changes, action or reason.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Apply template ADR 0034's refused names to every agent | Not every project runs go or node; a fixed list denies other projects' legitimate settings, and misses names only one project cares about (`CC`, `CGO_LDFLAGS`). The maintainer chose the project field. |
| An `env` list of refused names in `option_rules` | Ties assignments to one helper; the field works for every project rule, with `option_rules` too (`dataclasses.replace(rule, assignments=...)`). |
| Keep the raw-line `forbidden_patterns` regex | It cannot see ANSI-C escapes, braces, or names built from expansions, and it denies text that only names the variable (`echo GOFLAGS=x`). |
| Match the field against the raw command text | Repeats the parser's work and its gaps; the parsed prefix is what the shell and `env` set. |
| A list of names instead of a regex | A regex expresses `NAME+=`, `NAME[i]=`, families (`CGO_*FLAGS`), and names that are not written out, in the same language as `pattern`. |

## Consequences

**Positive**:
- A project denies a command by one of its leading assignments without a raw-line regex, for every caller.
- Quoting, escaping, ANSI-C quoting, braces, wrappers, `env -S`, `sh -c`, `eval`, heredocs and here-strings fed to a shell, and runners do not hide an assignment from such a rule, whether it is written inside the string or on the command that runs it.

**Negative / Trade-offs**:
- A quoted or escaped name that bash runs as a command word is denied as an assignment; the command fails in bash anyway.
- The example denies `env -u GOFLAGS go test`, which only removes flags; a project that wants it writes `\AGOFLAGS\+?=` instead.

**Limits**:
- A bare assignment statement (`GOFLAGS=x; go test`) has no command, so no rule sees it. It changes go's environment only when `GOFLAGS` is already exported or under `set -a`; a project that needs it keeps a `forbidden_patterns` entry for the name.
- A word after `env` without a `=` is read as the program, as `env` reads a literal word, so `env "$v" go test` and `env $(cat f) go test`, whose value may hold a `=` at run time, name no program a rule can match; `eval $(...)` runs text the policy cannot read.
- A program that starts go itself passes the variable on where the policy cannot see it: `GOFLAGS=x make test` is allowed, since the rule names `go` and the `go` that make runs is in the Makefile. A project that needs it adds a rule for that program (`Rule("deny", r"\Amake(?=\s|\Z)", ..., assignments=GO_NAMES)`).
- A program word built by a substitution names no program a rule can match: `GOFLAGS=x $(which go) test` reads as an empty program word followed by `test`, and the substitution's own command, `which go`, does not start with `go`, so the example rule allows it for the main session, the implementer, and the integrator; a read-only agent's allowlist denies it, as it denies every substitution.
- Text piped into a shell (`echo 'go test' | GOFLAGS=x bash`) is read by no rule, with or without an assignment: the policy does not read a pipe's data.
- A script file (`bash /tmp/s.sh`) or an environment inherited from the session, `go.env`, or `GOENV` set outside the command is outside what any command policy sees (template ADR 0034, Limits).

## Validation

- `.agents/policy/tests/test_policy.py`: `AssignmentRulesTest` (the go rule for the main session, the implementer, and the reviewer: plain, `+=`, wrappers, `env -u`, `env -S`, `systemd-run`, `sh -c`; the outer assignments of a shell string, `eval`, a heredoc or here-string fed to a shell, and a runner, nested, for the integrator too; quoted, escaped, ANSI-C, and brace forms; names built from expansions and substitutions; chained lines; the allowed cross-compile check, for a reviewer entry too; `export` judged as its own statement; `option_rules` with the field; malformed fields; the docstring example).
- The differential of point 6.
