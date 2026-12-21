---
description: Write or refresh the task state file in docs/tasks/ from the current session
argument-hint: "[task-slug]"
---

# /checkpoint

Persist the current task's state to disk so it survives `/compact` and new sessions.

1. Determine the task slug: use `$ARGUMENTS` if given. Otherwise reuse the slug of the task file already in use this session. Otherwise derive a short kebab-case slug from the goal.
2. Read `.agents/skills/agent-task-state/SKILL.md` §1 for the file format.
3. Run `git status --short`, `git branch --show-current`, and `git log --oneline -10` so the file reflects the repository as it is, not as remembered.
4. Create or update `docs/tasks/<slug>.md`:
   - Update `status`, `updated`, and `## Next Steps`.
   - Tick completed plan phases, and record their verification commands and results under `## Evidence`. Only record commands actually run in this session.
   - Add new decisions (with who approved them), key discoveries (`path:line`), modified files, and open questions.
   - Keep entries terse. Do not paste raw logs.
5. Do not commit the file (`docs/tasks/` is gitignored). Reply with the path and a 3-line summary: phase, next step, blockers.
