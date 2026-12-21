### 1. The Atomic Commit Principle ("One Intent")

Every commit must represent a single, cohesive, logical unit of change:
- **Single Concern**: Never bundle unrelated modifications into one commit.
- **Single-File Commit Invariant**:
  - Always stage individual files explicitly: `git add <exact_file_path>`.
  - **Strictly Prohibited**: `git add .`, `git add -A`, `git add <directory>/`.
  - Each file modification is an isolated architectural decision:
    - Algorithm adjustments are separate from new class definitions.
    - Package/module exports (`__init__.py`, `mod.rs`, `index.ts`) are separate from implementations.
    - Test fixture updates are separate from test suites.
    - Configuration files are separate from source code.
- **Bisectability**: Each commit must leave the repository in a coherent, functional state; for test-first work, bisectability holds per green slice: a red test commit is followed by the commits that turn it green, and each slice ends green.
- **Commit and push per green slice** (template ADR 0067): commit each file once its red-green cycle passes, not in one batch at the end, and push the ticket branch after each green slice (`git push origin HEAD:refs/heads/<branch>`, `agent-delivery` Section 8). A session stopped at its turn cap then leaves its work on the remote, not only in its worktree.
- **Pre-Staging Audit Protocol**:
  1. Run `git status -s` to inspect all modified and untracked files.
  2. Construct a deterministic plan listing each file and its conventional commit title.
  3. Execute `git add <file> && git commit -m "<type>(<scope>): <summary>"` sequentially, slice by slice as each turns green.
- **Lifecycle & Memory Boundary**: Never stage files from `.agents/memory/`, `docs/tasks/`, `docs/drafts/`, or `docs/research/`.
