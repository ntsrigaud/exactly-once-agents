### 3. Conventional Commit Naming Standard

```text
<type>(<scope>): <short summary in imperative mood>

[optional body explaining rationale and context]
```

**Constraints**: Aim for a title of 70 characters or fewer (`commit_subject_target`); CI warns from 71 and fails over 75 (`commit_subject_max`). Lowercase type/scope. No trailing period. No emojis.

**Commit body format** (only for commits that have a body; `AGENTS.md` Section 8):
- Separate the body from the title with one blank line.
- Hard-wrap every body line at 72 characters, so `git log` and `git show`, which indent the body by 4 columns, render correctly in an 80-column terminal. Commit bodies are the exception to the Markdown rule of `AGENTS.md` Section 8: Markdown files, PR bodies, issues, and comments must not be hard-wrapped (Section 5).
- A line that cannot wrap is exempt: a bare URL, a single long token such as a path, a code line indented by four spaces or a tab, and a fence line or a line inside a closed ``` or `~~~` fence. A fence that never closes exempts nothing. Prose that merely contains a URL still wraps.
- PR Hygiene (`scripts/pr_checks.py`) warns on each body line wider than `commit_body_max` (default 72) terminal columns, naming the commit and the line (an East Asian wide or fullwidth character counts 2 columns, a combining character 0), and fails only when `commit_body_enforce` is `true` (default `false`). A PR into `dev` or `main` whose commits include a merge commit skips the rule, as for subject length.
- Put code identifiers, paths, commands, and signals in backticks (`parse_config`, `.agents/config.json`, `SIGKILL`).
- Write the body to a file and commit with `git commit -F <file>`, which avoids shell-quoting damage; check widths first with `awk 'length > 72' <file>`.

**Signing** (template ADR 0005): when `.agents/config.json → "require_signed_commits"` is `true`, every commit is signed: rely on the configured key (`commit.gpgsign=true`) or pass `-S`, and never pass `--no-gpg-sign`. Before pushing, `git log --format='%h %G?' <base>..HEAD` must show `G` for every commit. GitHub's `required_signatures` branch ruleset on `main` and `dev` is the enforcement that counts. If signing fails (no key, locked agent), stop and ask the maintainer; never commit unsigned to get past it. On a signing error:

- Stop, leave the commits unmade or unpushed, and tell the maintainer to unlock the key in their own terminal (`echo test | gpg --clearsign > /dev/null`) and say continue.
- Never kill, restart, or reconfigure gpg-agent or pinentry.
- Never ask for, accept, or type a passphrase, not even with `--pinentry-mode loopback`.
- Never read `~/.gnupg`.
- Never pass `--no-gpg-sign` or `-c commit.gpgsign=false`.
- Never rewrite unsigned commits with another key.

**Sign-off**: Agents never add a `Signed-off-by` trailer (never `git commit -s`). That trailer is a human attestation, reserved for the maintainer, who adds it only to commits they have personally reviewed.

**No AI attribution** (`AGENTS.md` Section 8): never add an AI co-author trailer (`Co-Authored-By` naming a model, assistant, or AI vendor address) to a commit, and never add a "Generated with <tool>" line to a commit, PR, issue, comment, or release note. This holds even when the runtime suggests such a line. Human `Co-Authored-By` trailers are allowed. Before pushing, this must print nothing:
```bash
git log --format=%B <base>..HEAD | grep -Ei '^co-authored-by:.*(claude|anthropic|openai|chatgpt|gpt-[0-9]|copilot|gemini|codex|cursor|devin|aider)|generated (with|by) \[?(claude|chatgpt|copilot|gemini|codex|cursor|aider)'
```
CI runs the same check (`AI_ATTRIBUTION_REGEX` in `.github/workflows/ci.yml`) on every PR's commits and body.

**Standard Types**:
- `feat`: New feature or user-facing capability.
- `fix`: Bug fix or runtime error correction.
- `refactor`: Structural reorganization — no bug fix, no new feature.
- `chore`: Maintenance, dependency updates, file relocations, toolchain.
- `docs`: Documentation, research reports, proposals.
- `ci`: CI/CD pipeline changes.
- `test`: Adding or modifying test suites or fixtures.
- `build`: Container build configurations, Dockerfiles, packaging manifests.

**Standard Scopes**: use only the scopes listed in `.agents/config.json → "git_scopes"`. Add a scope there before using it; never use two names for one area. CI fails a PR whose title or non-merge commit subject has a scope outside the list (`scripts/pr_checks.py`); a subject without a scope passes, and an empty or missing list turns the check off.

**Reuse a covering scope; add one only with a reason** (#458). A scope names the area a change concerns, not the file. Reuse first: pick the listed scope whose meaning covers the area, and check how earlier commits to the same files were scoped (`git log --format=%s -- <file>`). Never add a redundant scope: no synonym and no narrower duplicate of a listed scope. Add a scope only when no listed scope covers the area, with the reason stated in the PR that adds it. Never substitute a scope with a different meaning just to pass the check: the Implementer stops and reports the scope it needs and why. The Lead checks that reason against `git_scopes` and the history, then adds the scope, with its matching label, in a PR the maintainer merges (`git_scopes` is protected). The Reviewer treats a scope that does not name the changed area, and a PR that adds a duplicate scope, as findings.

**A scope names the area changed, never the type.** `docs(docs)`, `ci(ci)`, and `test(test)` say nothing: write `docs(governance)` for an ADR or plan, `ci(infra)` for a runner workflow, `test(discovery)` for discovery tests, or omit the scope (`docs: fix a typo`). CI rejects PR titles and commit subjects whose scope repeats the type. The same rule applies to ticket and issue titles.

**Length.** Aim for commit subjects and PR titles of 70 characters or fewer (`commit_subject_target`). PR Hygiene and the merge helper warn from 71, naming the commit, and fail over 75 (`commit_subject_max`). A PR into `dev` or `main` (a sprint or release PR) whose commits include a merge commit skips the subject length, body width, and commit identity rules in PR Hygiene: each commit was checked on its ticket PR. A PR into any other base (a sprint branch, `proto/*`) keeps every rule, even with a merge commit. Its title is always checked.
