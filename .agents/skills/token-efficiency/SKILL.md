---
name: token-efficiency
description: >-
  Keep context lean during investigation and long tasks. Use before investigations spanning
  more than 3 files, when a command may produce large output (test suites, builds, logs,
  recursive listings), or when the context window is filling up.
---

## Why This Matters

Context is a budget. Every irrelevant file, log line, and repeated read displaces the information the task needs, and output quality degrades well before the hard limit. Compaction and context management are handled by your runtime; this skill covers what the agent itself controls: what it reads, what it runs, and what it writes down.

---

## 1. Context Hygiene

- **Task file before source**: When resuming, read `docs/tasks/<slug>.md` before re-reading any source file. Key discoveries are recorded there (see `agent-task-state`).
- **No duplicate reads**: Do not re-read a file already inspected in this session unless it has changed. Refer back to the path and line range.
- **Write findings down**: Record facts you will need later in the task file, as 1–3 line notes with `path:line` references, so they survive compaction.

## 2. Progressive Disclosure

- **Search, then read**: Locate the exact file and line with a search (`grep`, `git grep`, your runtime's search tool) before opening anything.
- **Narrow reads**: Read the relevant line range of a large file, not the whole file.
- **Skills on demand**: Load a skill's full instructions only when its trigger applies.

## 3. Bound Command Output

Shape output at the source instead of reading it all:
- Use quiet or summary flags (`pytest -q`, `--stat`, `--short`, `--oneline`).
- Filter to the relevant part (`| tail -n 40`, `| grep -E 'FAIL|Error'`, `head`).
- Limit recursion (`git ls-files <dir>`, `find <dir> -maxdepth 2`).
- For very noisy but necessary output, delegate the run to a subagent (if your runtime supports it) and ask for a short summary.

## 4. Reasoning Economy

- Put full explanations in the final output for the user, not in running narration.
- Do not describe what you are about to do at length; do it and report the result.
- Do not cap reasoning depth on hard problems: architecture, debugging, and security review deserve full reasoning. Economy applies to narration and repetition, not to thinking.

## 5. Model Routing (When You Control It)

If the runtime lets you choose models for subtasks or subagents:

| Complexity | Task Examples | Routing Target |
|---|---|---|
| Simple | File lookup, grep, format check | Small/fast model or local model |
| Moderate | Refactoring, test writing, bug fix | Standard model |
| Complex | Architecture, security review, novel algorithms | Frontier model |

## 6. Prompt Caching (When You Author Prompts)

When writing prompts or system instructions for an API-driven agent, put the most stable content first (rules, skill descriptions), then task context, then ephemeral data, so the provider's prompt cache can reuse the stable prefix.

## 7. Budget Heuristic

- Investigation should fit in roughly the first third of the context window.
- If investigation is spilling past that, stop, write discoveries to the task file, and split the work into phases (see `agent-task-state`).
