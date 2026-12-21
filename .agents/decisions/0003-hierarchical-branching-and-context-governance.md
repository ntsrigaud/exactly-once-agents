# 0003: Hierarchical Branching, Context Governance, and Subagent Observability

**Date**: 2026-09-22
**Status**: Accepted (§2–§5 harness-level context-governance, subagent-telemetry, and inspection-depth decisions superseded by [0004](./0004-runtime-adapter-layering.md); §1 ticket branch naming amended 2026-09-28 to `<type>/ticket-<N>.<M>-<slug>`)
**Amended by**: [0043](./0043-hotfix-lane-into-main.md)

## Context

Operational evaluation of template v1.0.0 during the real-world development of complex systems (such as the Neo appliance) revealed four critical agentic failure modes:

1. **Local Merge Drift**: Autonomous agents frequently executed local `git merge` commands directly into persistent branches (`main`, `dev`, sprint branches), bypassing pull request reviews, automated CI triggers, and issue tracking links.
2. **Context Window Blowout**: In multi-step or audit tasks, models generated uncompacted tool payloads (up to 96 KB in a single turn). Because turns were previously assumed to follow human prompt boundaries (`role == "user"`), agents executing 10+ consecutive tool loops accumulated massive raw logs until hitting physical token limits and crashing with HTTP 400 Bad Request or truncation errors (`finish_reason: "length"`).
3. **Opaque Subagent Execution**: Subagent execution lacked real-time observability, leaving users and parent agents blind to background execution loops and progress.
4. **Epistemic Depth Blindness**: Restricting directory inspection to `max_depth = 3` blinded agents to leaf source files in modern multi-crate and monorepo architectures (which reside at depth 4–6), causing excessive blind trial-and-error searches.

## Decision

We upgrade the agent orchestration template to v1.1.0 with the following architectural invariants:

### 1. Strict Prohibition on Local Merges & Hierarchical Sprint Branching

- **No Local Merges**: Agents are strictly forbidden from executing `git merge` locally into any persistent branch (`main`, `dev`, sprint branches, or release branches).
- **Mandatory Pull Requests**: All branch integrations must occur via GitHub Pull Requests (`gh pr create`).
- **4-Tier Branch Model**:
  - `main`: Production release branch.
  - `dev`: Persistent staging and development integration branch.
  - `feat/sprint-<N>-<slug>`: Sprint integration branch (branched from `dev`).
  - `<type>/ticket-<N>.<M>-<slug>`: Dedicated ticket sub-branch (branched from parent sprint branch), where `<type>` is the ticket's Conventional Commit type.
- **Mandatory PR Metadata**: Every PR must include `--assignee "@me"`, `--project "<name>"`, and `--label "<type>,<scope>"`.

### 2. Observation-Action Cycle Demarcation & Transcript Virtualization

- Context compaction turns are demarcated by internal Agent Observation-Action Cycles (`assistant_with_tools` $\rightarrow$ `tool` responses), not by human user messages.
- Completed tool outputs in prior cycles ($K-1$ and older) are virtualized into compact observation receipts (`[Tool output pruned: <tool> (<bytes> bytes) - observations captured in assistant reasoning]`), reducing prompt bloat by 98–99% while preserving the full raw history on disk.
- Tool calls per turn are deduplicated and clamped to a maximum of 5 to eliminate hallucinatory loops.
- File viewing defaults are bounded to 250 lines / 16 KB with continuation metadata.

### 3. Active Context Compaction & Hard Pre-Flight Boundary Guard

- Sessions automatically execute rolling compaction into a structured `<context_checkpoint>` block when prompt usage reaches 65% capacity.
- A mathematical assertion is enforced before dispatching prompt payloads:
  $$\text{Estimated Prompt Tokens} \le N_{\text{ctx}} - N_{\text{reserved}} \quad (N_{\text{reserved}} = 4096)$$
  Preventing mid-stream generation truncation and HTTP 400 Bad Request inference crashes.

### 4. Isolated Subagent Execution & Real-Time Event Telemetry

- Multi-phase, exploratory, or diagnostic tasks run in private child execution contexts, absorbing high-entropy compiler and test output, returning only a distilled summary (~150–300 tokens) to the parent orchestrator.
- Runtimes emit structured telemetry events (`TurnStarted`, `ToolStarted`, `ToolCompleted`, `Completed`, `Failed`) powering live watchdog status rendering.

### 5. Adaptive Workspace Inspection Depth

- Inspection traversal supports depth 6 by default (depth 10 max) with per-directory child capping (`MAX_CHILDREN_PER_DIR = 25`) and targeted subtree zooming to maintain leaf visibility without context exhaustion.

## Consequences

### Positive

- Complete auditability and CI validation for every change via GitHub PRs.
- Eliminates context window exhaustion crashes during multi-step tool workflows.
- Significant reduction in LLM inference costs and token consumption via transcript virtualization.
- High visibility into subagent lifecycles without polluting parent contexts.
- Full leaf-file visibility in nested workspaces.

### Negative / Trade-offs

- Creating PRs for ticket sub-branches requires active GitHub CLI authentication and connectivity.
- Agents must paginate large files explicitly when inspecting more than 250 lines.
