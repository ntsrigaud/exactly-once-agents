---
name: docker-operations
description: >-
  Container and service orchestration rules. Use when a task touches Dockerfiles, compose
  files, container images/networks/volumes, or Makefile service targets, or when you need to
  inspect running containers. Destructive container operations are user-only.
---

## Docker Operations & Orchestration

### Permitted vs. Forbidden Commands

**CRITICAL CONSTRAINT**: Never execute commands that stop, start, restart, recreate, or rebuild containers. These must be suggested to the user for manual execution.

| Command | Permitted? |
|---|---|
| `make up`, `make build`, `make down`, `make restart`, `make clean` | FORBIDDEN — suggest only |
| `make up-<service>`, `make restart-<service>` | FORBIDDEN — suggest only |
| `docker compose up/down/stop/restart/build/kill/rm/create/start/pause/unpause/scale/watch`, `docker compose run` without `--no-deps`, including `up --force-recreate` | FORBIDDEN — suggest only |
| `docker stop/kill/rm/restart/start/pause/unpause/update`, the same verbs after `docker container`, `docker rmi`, `docker image rm`, `docker system prune` | FORBIDDEN |
| `docker service create/update/scale/rm/rollback`, `docker stack deploy/up/rm` (Swarm) | FORBIDDEN |
| `make logs`, `docker compose logs` | Permitted — but terminate when done |
| `docker compose ps`, `docker compose config`, `docker compose images`, `docker compose run --no-deps`, `docker service ls/ps/logs/inspect` | Permitted |
| `docker exec ...`, `docker cp ...` | Permitted |

### Live Evidence on a Shared Engine

Live smoke and live acceptance runs use the engine that is already running. When new code reaches it only through a reload (custom nodes, mounted packs, a rebuilt image), stop and ask the Lead or the maintainer to refresh it: never run `docker compose up --force-recreate`, `make <target>-recreate`, or any other restart, recreate, or rebuild yourself. A ticket that asks for live evidence never authorizes an infrastructure change: the host is shared, and a recreate races every other session on it. Unit evidence alone is acceptable when the engine cannot be refreshed without a human; the PR body then says that the live run waits for that refresh.

The template policy cannot judge a project's own Makefile targets: it denies only `make up/down/build/restart/clean` (and the same targets of `gmake`). A project denies its recreate and reload targets in `.agents/policy/project_policy.py` (template ADR 0009), tested in `.agents/policy/tests/test_project_policy.py`:

```python
from policy import Rule

RULES = [
    # `make recreate`, `make engine-recreate`, `make -C infra engine-recreate`.
    Rule("deny", r"^make\b.*\brecreate\b",
         "Recreating a shared container is user-only (docker-operations).", "make-recreate"),
]
```

### Make Command Reference

Standard Makefile targets across the template and container infrastructure:

- `make build` — Build or rebuild container images defined in Docker Compose (suggest only).
- `make up` — Start container services in the background (suggest only).
- `make down` — Stop and tear down container services, networks, and volumes (suggest only).
- `make restart` — Restart running container services (suggest only).
- `make logs` — Tail container logs for debugging and health inspection (permitted read-only; terminate when done).
- `make ps` — List running containers and service statuses (permitted read-only).
- `make lint` — Run static analysis, code formatting checks, and linter gates (`{{LINT_COMMAND}}`).
- `make test` — Run unit and integration test suites (`{{TEST_COMMAND}}`).
- `make coverage` — Validate test coverage against configured threshold (`{{COVERAGE_COMMAND}}`, `{{COVERAGE_THRESHOLD}}%`).
- `make clean` — Prune dangling containers, build cache, and ephemeral test artifacts (suggest only).

### Background Task Lifecycle Management

When launching continuous/non-terminating background tasks (log tailing, interactive commands):
- Use your runtime's background-task facility and track what you started.
- Terminate the task immediately once the needed information has been retrieved.
- Never leave orphaned background processes.

### Permission Enforcement

Destructive container orchestration (every `docker compose` and `docker` verb in the table above, with or without `container`, and `make up/down/build/restart/clean`, through `make` or `gmake`) is denied deterministically by the shared command policy (`.agents/policy/policy.py`), which each runtime invokes through its native hook (see template ADR 0004). Read-only commands (`docker compose ps/logs/config`, `docker exec`, `docker cp`) are not blocked; whether they run without a prompt is governed by your runtime's own permission settings (see `GEMINI.md` or `CLAUDE.md`).

Project-specific blocks belong in `.agents/config.json → "forbidden_patterns"`.

### Orchestration Validation

When modifying the Docker stack:
1. Run `docker compose config` to validate configuration structure.
2. Ensure all new services, images, networks, and volumes respect the project namespace (defined in `.agents/config.json → "project_prefix"`, e.g., `{{PROJECT_PREFIX}}-*`) and `HOST_UID` mapping.
3. Notify the user for manual container reload — never trigger it autonomously.

### Layer Depth Management

Docker's `overlay2` enforces a 128 lower-layer kernel limit. For downstream Dockerfiles:
- Consolidate file copies: `COPY patches/ /app/patches/` instead of individual copies.
- Chain related `RUN` commands with `&& \` to avoid single-purpose layer accumulation.
