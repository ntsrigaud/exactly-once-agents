### 2. Strict Separation of Moves/Renames from Content Edits

**Mandatory Two-Step Procedure**:
1. **Commit 1 (Pure Move/Rename)**: Use `git mv`. Do NOT edit file contents. Similarity index must be 100%.
2. **Commit 2 (Modifications)**: Apply edits to relocated files.
