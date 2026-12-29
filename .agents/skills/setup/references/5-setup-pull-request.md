## 5. Commit the Setup Through a Pull Request

Setup follows the same integration rule as every other change: commits on a branch, merged by the maintainer through a pull request (`AGENTS.md` §8, `git-orchestration`).

```bash
git checkout -b chore/agent-orchestration-setup main
```

Commit one file per commit, staging each file by name, with scopes from `git_scopes`:
- Template files, one commit each: `docs(governance): add <name> skill`, `chore(governance): add command policy <file>`, `docs(governance): add template decision NNNN`, `chore(config): add claude code /<command> command`, `chore(scripts): add <script>`, `ci(infra): add universal quality gate workflow`, and so on.
- Project files: `chore(config): initialize agent orchestration config for <project>`, `chore(config): enable claude code policy hooks` (`.claude/settings.json`), `chore(config): ignore ephemeral agent state` (`.gitignore`), the starter `Makefile` if one was installed, `docs(governance): initialize project domain glossary`, `docs(governance): initialize adr index`, and `docs(governance): add 0001 agent orchestration design decision`.
- The generated skill mirror, the one directory that may be staged whole:
  ```bash
  ./scripts/sync-claude-skills.sh --check
  git add .claude/skills
  git commit -m "chore(config): add generated claude code skill mirror"
  ```

Run the configured gates (`{{LINT_COMMAND}}`, `{{TEST_COMMAND}}`), push the branch, and open the PR into `main` (`git-orchestration` §5). After the maintainer merges it, create the integration branch from the merged `main`:
```bash
git checkout main && git pull origin main
git checkout -b dev
git push origin dev:refs/heads/dev
```
The push names its ref and omits `-u`: the Claude Code sandbox keeps `.git/config` read-only, so `-u` cannot save the upstream (template ADR 0070); set one, if wanted, from a terminal outside Claude Code.
