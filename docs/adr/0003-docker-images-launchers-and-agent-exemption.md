# 0003: Docker Images, Launchers and the Agent Exemption for eoa- Projects

**Date**: 2026-12-21
**Status**: Proposed

## Context

The development plan (Sections 5.3, 5.4 and 6.5) gives ADR 0003 two parts: the image and its launchers (one image, two launchers; Compose as the reference topology; all-in-one mode in Paddock jobs, with the outcome of the `buildah run` spike), and the command-policy exemption that lets agents run this project's own Docker commands. Ticket 0.3 (#4) writes the exemption part, recorded here. Ticket 1.1 adds the image and launcher decisions to this ADR later, while it is still `Proposed`, or as an amending ADR once it is accepted.

The template's command policy (`.agents/policy/policy.py`) treats container lifecycle as shared infrastructure and denies it to every agent: `docker compose` `up`, `down`, `stop`, `restart`, `build`, `kill`, `rm`, `create`, `start`, `pause`, `unpause`, `scale` and `watch`, and `run` without `--no-deps` (rule `compose-lifecycle`); `docker stop`, `kill`, `rm`, `start`, `restart` and `docker image rm` (rule `container-termination`); and the `make` targets that wrap these (rule `make-infrastructure`). `.claude/settings.json` mirrors those rules as `permissions.deny`, a fallback for when the hook cannot run. The template allows `docker build`, `docker run`, `docker exec`, `docker compose config`, `ps` and `logs`, and `docker compose run --no-deps`.

Every Docker ticket of the MVP starts and stops Compose stacks many times a session (integration tests per session, the matrix per shard). With those denies, each such command waits on the maintainer. On 2026-12-18 the maintainer decided that agents run this project's Docker commands themselves, for `eoa-` names only (plan Section 5.4). Template ADR 0009 provides the means: `.agents/policy/project_policy.py` may exempt commands on the project's own services from exactly the three rules above (`policy.EXEMPTABLE`), never from a human gate, and `.agents/config.json → permission_exemptions` lists the template settings rules a project removed on purpose, so template updates do not restore them.

Every Compose project of this repository is named `eoa-<purpose>-<id>` (`eoa-dev`, `eoa-it-<session>`, `eoa-mx-<shard>`), its containers inherit the prefix, its Compose files live under `deploy/`, and its one image is `eoa-app` (plan Section 5.3). That naming is what makes "this project's own" checkable from the command line alone.

## Decision

We exempt this project's own Docker commands from the template's infrastructure denies, and nothing else.

- **Allowed** (`exempt()` in `.agents/policy/project_policy.py`):
  - Compose: `docker compose` with `up`, `down`, `build`, `stop`, `restart`, `kill`, `rm`, `create`, `start` or `run`, when its global options name at least one Compose file and every one matches `deploy/compose*.yaml`, name a project and every one starts with `eoa-`, and hold no other option than `--profile`. No `--file`, `--project-name`, `--project-directory`, or short option holding `f` or `p` may follow the verb, since Compose reads those there too (a verb's own `--force` or `--publish` is written long).
  - Containers: `docker stop`, `kill`, `rm`, `start` and `restart`, with known options only, when every named container starts with `eoa-`.
  - Images: `docker image rm` of `eoa-app` tags only (`eoa-app` or `eoa-app:<tag>`).
  - Make: `make it-up`, `make it-down`, `make it` and `make matrix-local`. The template's `make-infrastructure` rule matches none of these targets, so they need no exemption.
- **Stays denied**:
  - Every `prune` (`docker system`, `image`, `container`, `volume`, `network`, `builder prune`): no rule that covers it is exemptable.
  - The same verbs on any other project, container or image: a project or container name that only contains `eoa-`, a container ID, an image that only starts with `eoa-app`, a Compose file outside `deploy/`, a Compose command without a project name or without a file, an unknown option, and a second command on the same line that is not itself exempt.
  - Every human gate (merges, tags, pushes to `dev` or `main`, remote ref deletes) and every other template rule.
- **Added deny `docker-host-access`**: a project rule in `RULES` of `.agents/policy/project_policy.py` denies any Docker or Compose command that holds `--privileged` or names the Docker socket (`docker.sock`), including the `docker run` and `docker compose run --no-deps` forms the template allows. A privileged container or a mounted socket gives a container the host, so an exempt verb would otherwise reach other projects through it.
- **Narrow forms only**: the exemption reads one spelling of each command and leaves the others denied. The legacy `docker-compose` binary, the `docker container <verb>` forms and `docker rmi` stay denied, as do the Compose verbs `pause`, `unpause`, `scale` and `watch`. Each added spelling is another parser to keep right; this project writes the one form in its Makefile, fixtures and runner.
- **Settings rules lifted**: these 15 rules leave `.claude/settings.json → permissions.deny` and go into `.agents/config.json → permission_exemptions`: `Bash(docker compose up:*)`, `Bash(docker compose down:*)`, `Bash(docker compose build:*)`, `Bash(docker compose stop:*)`, `Bash(docker compose restart:*)`, `Bash(docker compose kill:*)`, `Bash(docker compose rm:*)`, `Bash(docker compose create:*)`, `Bash(docker compose start:*)`, `Bash(docker stop:*)`, `Bash(docker kill:*)`, `Bash(docker rm:*)`, `Bash(docker start:*)`, `Bash(docker restart:*)` and `Bash(docker image rm:*)`. A settings rule matches by prefix and cannot tell an `eoa-` project from another, so the policy hook, which can, stays the only judge of these commands. The other Docker settings rules (prunes, `docker-compose`, `docker container <verb>`, `docker image remove`, `pause`, `unpause`, `scale`, `watch`, services and stacks) stay.
- **Scope**: only this repository's files change. No user-level setting changes, so other repositories keep their protection.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep the template denies; the maintainer runs every Docker command | Every Docker ticket would wait on the maintainer for each `up` and `down`, and the integration and matrix tiers run many per session; the dates of the plan (Section 7.1) leave no room for it. |
| A test fixture or wrapper script that starts Compose for the agent | A way around a denied command, which the contract forbids (plan Section 5.4); the policy would no longer see what runs. |
| Lift the settings rules and the policy rules for every project | Other stacks on the same Docker host (the MacBook, the Paddock runners) would lose their protection. |
| Also accept `docker-compose`, `docker container <verb>` and `docker rmi` | More spellings for the parser to get right, for no gain: this project writes one spelling everywhere. They can be added later by amending this ADR. |
| Keep the template's allowance of `--privileged` and the Docker socket | An exempt `run` or a template-allowed `docker run` could then reach the host and every other project's containers, which defeats the `eoa-` limit. |
| Allow by Compose project name alone, without the `deploy/` file check | A file elsewhere can define any services and mounts; requiring `deploy/compose*.yaml` keeps the stack under review in this repository. |

## Consequences

**Positive**:
- Agents drive Compose from ticket 1.1 on, and Docker tickets no longer wait on the maintainer for each command.
- The limit is mechanical: the policy hook judges each command, with one test per allowed form and per denied case (`.agents/policy/tests/test_project_policy.py`).
- `docker-host-access` makes the project stricter than the template for the forms that reach the host.

**Negative / Trade-offs**:
- The `eoa-` limit trusts names: a container another tool named `eoa-…` is reachable. The prefix is this project's namespace (`project_prefix`), so no other project should use it.
- With the settings rules gone, these 15 forms rely on the policy hook alone. The adapters fail closed, so a hook that cannot run still denies.
- The exempt forms are narrow: a command written another way (`docker-compose`, `docker container stop`, an unknown option) is denied and has to be rewritten in the allowed form.
- `.agents/` and `.claude/` are protected paths, so changes to the exemption are merged by the maintainer.

## Validation

- `.agents/policy/tests/test_project_policy.py` passes: every allowed form is allowed and every denied case denied, for the main session and for an `implementer` subagent.
- In a session started after the change lands, `docker compose -p eoa-probe -f deploy/compose.yaml config` and then `down` run with no prompt and no deny (ticket 0.3, AC4, checked by the maintainer).
- After `scripts/install.sh --update`, `.claude/settings.json` still lacks the 15 rules.
