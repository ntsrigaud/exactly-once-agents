# 0069: Roles That Push Hold No Web Tools

**Date**: 2026-11-28
**Status**: Accepted (2026-12-15, #1392 AC4, maintainer-approved scope: its code is merged, the `tools` lists of `implementer.md` and `integrator.md` and the test that holds them)

## Context

The Implementer and Integrator definitions (`.claude/agents/implementer.md`, `.claude/agents/integrator.md`) declared no `tools` list. Claude Code documents that a subagent "inherits every tool available to subagents if omitted" (https://code.claude.com/docs/en/sub-agents), so both roles held WebFetch and WebSearch while they hold push credentials and push ticket, changelog, and sprint branches (#950, found by the M25 orchestration review).

The threat is prompt injection: a web page the session reads can carry instructions, and a session that reads it, holds the repository's credentials, and can push puts untrusted input, private data, and an outward action in one place. Meta's Agents Rule of Two advises that an agent combine at most two of those three. `AGENTS.md` Section 4 already treats web content as untrusted, but a rule the model must remember is weaker than a tool it does not have. The Reviewer and the Verifier already declare `tools: Bash, Read, Grep, Glob` and hold no web tools.

Claude Code's Bash sandbox can also limit the shell's network access to an allowlist of domains (`sandbox.network.allowedDomains`, https://code.claude.com/docs/en/sandboxing), but it applies per session or project, not per subagent, and covers Bash and its child processes only: `allowedDomains` does not limit WebFetch.

## Decision

1. **Explicit tool lists.** `implementer.md` and `integrator.md` declare `tools: Bash, Read, Edit, Write, Grep, Glob, Skill`: the tools their steps use, without WebFetch, WebSearch, or any MCP tool. The generated Cursor definitions carry the list as an instruction, since Cursor ignores `tools` (template ADR 0061, decision 4).
2. **A test holds it.** `.agents/policy/tests/test_agent_definitions.py` fails when either definition omits `tools`, lacks a tool its steps use, or lists WebFetch, WebSearch, an `mcp__` tool, or a wildcard.
3. **Research goes through the Lead.** A write-capable role that needs research asks the Lead for it (`agent-delivery` Section 2, Research for write roles). The Lead runs it in a read-only session (the `research` unit of `agent-delivery` Section 8), treats the result as untrusted data, and passes on the facts the ticket needs in a brief.
4. **An opt-in shell allowlist.** The `setup` skill offers a sandbox network allowlist for Claude Code projects and states what it does not cover; it stays off unless the user asks for it.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| `disallowedTools: WebFetch, WebSearch` | It keeps every other inherited tool, including MCP tools a project or user adds later, some of which read the web; an allowlist fails closed when a new tool appears. |
| Rely on `AGENTS.md` Section 4 alone | A rule in the prompt is what an injection tries to override; a tool the session lacks cannot be talked back. |
| Make the sandbox allowlist the default | It binds every session, the Lead's included, cannot be scoped to one subagent, needs per-project domains, and does not run on native Windows; a default that breaks gates on first use would be turned off. |
| Remove push access from the write roles instead | Pushing each green slice is how an Implementer's work survives its turn cap (template ADR 0067); the web tools are the leg of the three that the role does not need. |

## Consequences

**Positive**:
- A web page cannot inject instructions into a Claude Code session that holds push credentials through a tool of that session.
- Research a write role needs is read in a session that cannot write, and reaches the writer only as text the Lead chose.

**Negative / Trade-offs**:
- An Implementer or Integrator that needs a page stops and waits for the Lead, which adds a round trip; a project's agents lose WebFetch and WebSearch in those roles on update.
- Bash still reaches the network (`curl`, package installs) unless the project opts into the sandbox allowlist; the test checks tool lists, not shell commands.
- A tool added to Claude Code later is absent from these roles until the template adds it to the list.
- Cursor ignores `tools`, so there the list is an instruction, not a limit; the other runtimes' write roles keep their tools.

## Validation

- `.agents/policy/tests/test_agent_definitions.py`: `test_the_write_roles_declare_their_tools_without_web_tools`, `test_a_write_role_asks_the_lead_for_research`, `test_setup_offers_a_sandbox_allowlist_and_states_its_limits`, and `test_template_adr_0069_records_the_write_role_tools_and_is_indexed`.

## References

- Issue #950 (ticket 60.5); template ADRs 0013, 0061, 0067, 0068.
- Meta, "Agents Rule of Two: A Practical Approach to AI Agent Security" (2025).
- `.claude/agents/implementer.md`, `.claude/agents/integrator.md`; `agent-delivery` Section 2; `setup` skill.
