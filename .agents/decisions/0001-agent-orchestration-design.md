# 0001: Agent Orchestration Design

**Date**: 2026-09-20
**Status**: Accepted (decision 2, Two-Tier Permission Enforcement, superseded by [0004](./0004-runtime-adapter-layering.md))

## Context

A reusable agent orchestration template is needed to govern how AI agents (Antigravity/Gemini, Claude, local open-weight LLMs) operate across multiple software projects. Without a shared operating contract, each project accumulates its own ad-hoc agent instructions — leading to inconsistent behavior, context waste, security gaps, and unrecoverable session failures.

The template must:

- Work across different tech stacks (Python, C++, and others).
- Support multiple agent runtimes without requiring per-project reimplementation.
- Minimize token consumption as a first-class concern.
- Provide safety rails that prevent destructive autonomous actions.
- Be easy to install into any project via a copy-install script.

## Decision

We adopt the following architectural patterns for this template:

**1. Lazy Skill Loading over Eager Loading** Skills are loaded on-demand only when their domain is directly relevant. Reading all skills at session start wastes context tokens on irrelevant instructions.

**2. Two-Tier Permission Enforcement** A global CLI allowlist (Tier 1) combined with a workspace-level tool-guard hook (Tier 2) deterministically blocks destructive operations while allowing legitimate work without user confirmation prompts for routine commands.

**3. Single-File Atomic Commits** Each commit represents exactly one logical change. Directory-level staging (`git add .`) is prohibited to maintain bisectability and audit clarity.

**4. Token Efficiency as a First-Class Engineering Concern** Context management techniques (checkpoint files, progressive disclosure, Chain of Draft, model routing) are encoded as a dedicated skill rather than left to agent judgment.

**5. Declarative Project Configuration** All project-specific values (test commands, VRAM limits, namespace prefixes) live in `.agents/config.json` — never hard-coded in skill files. This makes the template portable without requiring skill file edits per project.

**6. Shared Domain Language (CONTEXT.md)** A committed `docs/CONTEXT.md` file establishes the project's ubiquitous language, reducing agent verbosity and hallucination drift from session 2 onward.

**7. ADR Discipline for Architectural Decisions** Architectural decisions that are hard-to-reverse, surprising without context, and result from genuine trade-offs are captured in committed ADRs. This prevents re-litigating the same decisions across agent sessions.

**8. Copy-Install Distribution (No Submodule)** The template is distributed via a copy-install script rather than a Git submodule to give projects full ownership of their agent infrastructure without coupling project history to the template repository.

## Alternatives Considered

| Alternative                                       | Reason Not Chosen                                                                |
| ------------------------------------------------- | -------------------------------------------------------------------------------- |
| Eager skill loading (load all skills at start)    | Wastes context tokens on irrelevant instructions every session                   |
| Single global rules file (no skill decomposition) | Creates a monolithic, hard-to-maintain system prompt; harder to adapt per domain |
| Git submodule distribution                        | Couples project history to template; reduces ownership and adaptability          |
| Hard-coded project values in skill files          | Makes skills non-portable; every project needs modified copies                   |
| Single permission tier (CLI allowlist only)       | Cannot enforce project-specific patterns; no circuit breaker                     |
| No explicit token efficiency policy               | Token cost is the primary failure driver for agentic projects in 2026            |

## Consequences

**Positive**:

- Template works across Python, C++, TypeScript, and other stacks without modification.
- Safety invariants are enforced programmatically, not by agent judgment alone.
- Agent sessions are recoverable via checkpoint files even after context compaction.
- Token costs are minimized structurally, not just through prompt engineering.
- Projects own their copy and can customize without affecting the template source.

**Negative / Trade-offs**:

- Copy-install means updates to the template must be manually propagated to projects.
- The two-tier permission system requires initial configuration of the Tier 1 allowlist.
- Skill decomposition requires agents to correctly classify tasks to the right skill.

## Validation

This design is validated when:

- The template installs cleanly into a new project via `scripts/install.sh`.
- All new skill YAML frontmatter is valid (name, description present).
- `tool-guard.py` blocks all defined destructive patterns and allows all defined safe commands.
- A project configured with the template produces correct `.agents/config.json` values.
- An agent session uses only the skills relevant to its active task.
