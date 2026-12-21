# 0046: A Push That Deletes a Remote Ref Is a Human-in-the-Loop Gate

**Date**: 2026-10-31
**Status**: Accepted — Amends [0008](./0008-delivery-modes.md), [0045](./0045-policy-judges-push-residuals.md)
**Amended by**: [0072](./0072-janitor-batch-delete-is-the-main-sessions.md), [0073](./0073-sprint-merge-confirms-its-branch-deletes.md)

## Context

In every delivery mode, template ADR 0008 lists what only the maintainer does, and `AGENTS.md` Section 5 lists the actions that need the maintainer's confirmation. Neither named deleting a remote branch. The shared command policy allowed `git push <remote> --delete <branch>` and the `:<ref>` refspec for every branch but `dev`, `main`, a tag, or a bot's branch, so the only check left was the runtime's own prompt, which a project allow rule such as `Bash(git push origin:*)` turns off. A deleted branch closes its open pull request and loses any commit not reachable from another ref (#462, found in a downstream project).

The same issue found a second habit: an agent that works in another repository chains `cd <dir> && git ...`, which Claude Code's native check prompts for every time, since a `cd` before `git` can run that directory's git hooks.

The review of template ADR 0045 (#495) left three follow-ups in the same file: `git branch --sort -committerdate --merged main` asked, because the policy read the `t` inside the value of `--sort` as `--track`; `git http-push`, a push over WebDAV, was not judged as a push; and a docstring line ran past the line length.

## Decision

Maintainer decision, 2026-10-31, on #462: adopt the gate.

1. **The gate.** A push that deletes a remote ref asks, for the main session and every agent that may push (the Implementer and the Integrator). The forms are `--delete` and its abbreviations (`--de` and longer), `-d` alone or in a group of short flags (`-fd`), a refspec whose source is empty (`:<ref>`, `+:<ref>`), `--prune` (`--pru` and longer), and `--mirror` (any abbreviation), which delete the remote refs that have no local counterpart. A source from a variable or a substitution (`"$SHA":<ref>`, `"$(cat f)":<ref>`) asks too: the policy cannot see whether it is empty, and an empty one deletes the destination. The rule reads the normalized command, so `git -C <dir>`, other global options, `cd <dir> &&`, wrappers such as `env` and `sudo`, a shell's `-c` text, and the helper paths of template ADR 0045 do not hide it. A word that only looks like one of these forms, such as an option's value, asks too.
2. **Reasons and other rules.** The reason names `AGENTS.md: Human-in-the-Loop Gates`. A delete of `dev`, `main`, or a tag keeps the reason of those rules, which come first; a delete of a bot's branch stays denied (template ADR 0031); the Reviewer stays denied every push (template ADR 0013). The matching refspec `:` alone keeps the unnamed-destination ask of template ADR 0036.
3. **`git http-push`** is judged as `git push`: the dev/main, tag, bot-branch, unnamed-destination, and glob rules read its refs, its URL standing where the remote does, and its `-d` and `-D` ask as deletes.
4. **Mirror rules.** `AGENTS.md` Section 5 lists the gate and Section 9 its ask. `.claude/settings.json → permissions.ask` lists the forms its prefix matcher can express (`git push --delete`, `git push -d`, `git push --prune`, `git push --mirror`, each also after `origin`); the policy is the authority for the rest.
5. **The `git -C` convention.** The Claude adapter docs (`CLAUDE.md`) say to run git in another repository with `git -C <absolute path>`, or from a session started there, never `cd <dir> && git`. The native cd-with-git prompt is a safety check, and the template does not switch it off.
6. **Long option values.** When the policy reads the upstream a `git branch`, `git checkout`, or `git switch` sets (template ADR 0045), the separate value of a long option that takes one (`--sort`, `--format`, `--contains`, `--merged`, `--orphan`, `--conflict`, and the like) is skipped, so it is not read as a group of short flags.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Rely on the runtime's own prompt | A project allow rule turns it off, and other runtimes have none. |
| Deny remote deletes to agents | Agents delete their own merged ticket branches as routine cleanup; the maintainer approves each one instead. |
| Ask only on `--delete`, `-d`, and `:<ref>` | `--prune` and `--mirror` delete remote refs too, and an unreadable source can be empty. |
| Leave `git http-push` unjudged | It updates the same refs as `git push`; WebDAV remotes are rare, but the rule costs nothing for the others. |

## Consequences

**Positive**:
- Every remote branch delete reaches the maintainer, whatever the runtime's own permissions allow.
- `git branch --sort -committerdate` and similar listings no longer ask.

**Negative / Trade-offs**:
- Agents and the maintainer now get a confirmation prompt on each remote branch delete, including the cleanup of a merged ticket branch.
- A push whose source is a variable (`git push origin "$SHA:refs/heads/x"`) asks, although it deletes only when the variable is empty.
- The live check that `git -C <dir>` avoids Claude Code's repeated prompt cannot be run from inside an agent session; the maintainer confirms it.

## Validation

`.agents/policy/tests/test_policy.py` (`RemoteDeleteGateTest`, `HttpPushTest`, `UpstreamValueOptionTest`) and `test_adapters.py` (`ClaudeSettingsTest`): each form above and its decision for the main session, the Implementer, and the Integrator; the Reviewer denied every push; pushes without a delete keep their decision; and the prefix forms present in `permissions.ask`. A differential run of every command string in the policy tests against the base policy changes only these forms.

## References

- [template ADR 0008](./0008-delivery-modes.md), [template ADR 0013](./0013-read-only-agents-and-hidden-subcommands.md), [template ADR 0031](./0031-bot-authors-skip-the-issue-reference.md), [template ADR 0036](./0036-policy-judges-unnamed-push-destinations.md), [template ADR 0045](./0045-policy-judges-push-residuals.md).
- Issues #462, #492; PR #495.
