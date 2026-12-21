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
- **Added denies for the host**: project rules in `RULES` of `.agents/policy/project_policy.py` deny these forms in any Docker or Compose command, including the `docker run`, `docker create` and `docker compose run --no-deps` forms the template allows; `exempt()` checks the same rules, so it never exempts a command they deny. Each of them gives a container, or the agent, the host, so an exempt verb would otherwise reach other projects through it.
  - `docker-host-access`: `--privileged`, and the run options that give a container the host, in both their `--opt=value` and `--opt value` forms: `--pid`, `--ipc`, `--userns`, `--uts`, `--cgroupns` and `--network` (`--net`) set to `host`, and any `--cap-add`, `--device`, `--device-cgroup-rule` or `--security-opt` (maintainer decision of 2026-12-21). `docker build --network=host` is denied too, since the rule reads every Docker command.
  - `docker-socket`: any word naming the Docker socket (`docker.sock`).
  - `docker-mount-source`: mount sources go on an allowlist (maintainer decision of 2026-12-21, which replaced a blocklist of host directories after review of PR #35 found `/proc/1/root/run` reaching the socket directory past it). A mount's host source is allowed only when it is a relative path inside the working directory (`./data`, `results/x`, `data/`: plain characters, at least one `/`, no leading `/` or `~`, no `..` segment, no `$` or backtick expansion) or a named volume (Docker's volume-name syntax `[A-Za-z0-9][A-Za-z0-9_.-]*`, no `/`). Every other source is denied: any absolute path (`/`, `/proc/...`, `/etc`, `/home/...`, `/dev`, `/tmp/...`), `~`, a source holding `..`, an expansion, a quote or a space, and `.` alone. The rule reads the options that take a source: `-v`, `-vSRC`, `-v=`, a short-option cluster ending in `v`, `--volume`, `--volume=`, and `--mount` with `source=` or `src=` in any field order and case, the CSV-quoted `"source=..."` field included. A local volume's `device=` (`--mount volume-opt=device=`, `docker volume create --opt device=` or `-o device=`) is denied in every form, relative ones included: the daemon mounts that path itself and reads a relative one from its own directory, not the working directory. `-v /dst` (one path: an anonymous volume), `--tmpfs` and `--mount type=tmpfs` have no host source and stay allowed.
  - `docker-other-daemon`, `docker-other-daemon-export` and `docker-other-daemon-context`: a Docker command pointed at another daemon, through a leading `DOCKER_HOST`, `DOCKER_CONTEXT` or `DOCKER_CONFIG` assignment (also through `env`), an `export` or other declaration of one of them, or a `docker context use`, `create`, `update`, `import` or `rm` (maintainer decision of 2026-12-21).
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
| Allow by Compose project name alone, without the `deploy/` file check | A file elsewhere can define any services and mounts; requiring `deploy/compose*.yaml` keeps the stack under review in this repository for a command run from its root (see Known limits for a `cd`). |
| Match only the literal `docker.sock` in a mount | A bind mount of `/`, `/var`, `/run` or `/var/run` hands the container the socket all the same (review of PR #35, finding 1). |
| A blocklist of host sources (`/`, `/var`, `/run`, `/var/run`, `/proc`, ...) | Blocking path by path cannot win: `/proc/1/root/run` reached the socket directory past the blocklist of the second review round, and `/etc`, `/home/<user>` and `/dev` give the host by other routes. The maintainer chose the allowlist on 2026-12-21. |

## Consequences

**Positive**:
- Agents drive Compose from ticket 1.1 on, and Docker tickets no longer wait on the maintainer for each command.
- The limit is mechanical: the policy hook judges each command, with one test per allowed form and per denied case (`.agents/policy/tests/test_project_policy.py`).
- The host rules make the project stricter than the template for the forms that reach the host or another daemon.

**Negative / Trade-offs**:
- The `eoa-` limit trusts names: a container another tool named `eoa-…` is reachable. The prefix is this project's namespace (`project_prefix`), so no other project should use it.
- With the settings rules gone, these 15 forms rely on the policy hook alone. The adapters fail closed, so a hook that cannot run still denies.
- The exempt forms are narrow: a command written another way (`docker-compose`, `docker container stop`, an unknown option) is denied and has to be rewritten in the allowed form.
- `.agents/` and `.claude/` are protected paths, so changes to the exemption are merged by the maintainer.
- The host rules over-match by design: a word that only looks like a host mount or option (an argument such as `/run:x` given to the container's command, `--privileged=false`) is denied too, since a rule that has to know which words are option values is a bypass whenever it is wrong.
- The mount allowlist denies harmless absolute sources too (`-v /srv/eoa/data:/data`, an anonymous volume with a mode such as `-v /dst:ro`): a command mounts a relative path or a named volume instead, or asks the maintainer.

**Known limits**:
- The `deploy/` file check reads the path relative to the current directory, so `cd /other/repo && docker compose -p eoa-x -f deploy/compose.yaml up` is exempt (the test `test_compose_after_cd_and_with_a_quoted_project` pins a `cd`). The `eoa-` project name still keeps the reach to this project's stacks, and the host rules above still apply to that file's command line, though not to the services and mounts the other file defines.
- A symlink inside the working directory that points outside it (`ln -s /run data/r`, then `-v ./data/r:/x`) passes the allowlist: the daemon follows the link, and no word match can see where a path leads on disk. The same holds for a symlink anywhere on the path, one that exists on the host or one the agent creates.
- The mounts a Compose file under `deploy/` defines are not read by the policy, only the command line is: a source written in that file, or an edit to it not yet reviewed, reaches the daemon unchecked.
- Docker's global options `-H`, `--host`, `-c`, `--context` and `--config` (`docker -H tcp://other stop eoa-x`; `--config` names a configuration whose `currentContext` can name another daemon, as a `DOCKER_CONFIG` assignment does) are not denied: the template's policy drops a program's global options before a project rule or `exempt()` sees the command (`policy._strip_globals`, `_GLOBAL_VALUE_OPTIONS["docker"]`), so this project file cannot see them. Denying them needs the template to show them to project rules; until then the maintainer decision of 2026-12-21 holds for the assignments, declarations and contexts above only.

## Validation

- `.agents/policy/tests/test_project_policy.py` passes: every allowed form is allowed and every denied case denied, for the main session and for an `implementer` subagent.
- In a session started after the change lands, `docker compose -p eoa-probe -f deploy/compose.yaml config` and then `down` run with no prompt and no deny (ticket 0.3, AC4, checked by the maintainer).
- After `scripts/install.sh --update`, `.claude/settings.json` still lacks the 15 rules.
