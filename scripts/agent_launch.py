#!/usr/bin/env python3
"""Launch a role as its own headless session, bound and isolated, and wait for it in bounded steps.

As template ADR 0063 decides (decisions 3 and 4), the Lead starts a role (the Reviewer, at
first) as its own headless session (`grok` or `agy`, per `--runtime`) in its own worktree,
with its role in the process environment, and waits for it the way it waits for CI with
`scripts/pr_wait.py`:

    python3 scripts/agent_launch.py start --role reviewer --pr <n> --brief-file <f>
        [--runtime grok|agy] [--model <id>] [--effort <level>] [--max-turns <n>]
    python3 scripts/agent_launch.py wait <id> --timeout <s>   # 0 done, 1 failed, 2 TIMEOUT:
    python3 scripts/agent_launch.py status <id>               # the record and status, as JSON
    python3 scripts/agent_launch.py stop <id>                 # ends the launch's own processes

`start` refuses when its own environment carries a role (a role cannot launch another), a role
not in ROLES, and a start from any checkout other than the main checkout (an agent's worktree,
judged by real paths) or with GIT_DIR, GIT_WORK_TREE, or GIT_COMMON_DIR set, so state carried
between commands, which the command policy cannot see, cannot start a role (#943). The hidden
`supervise` command applies the same refusals before it reads anything, judged from its own
working directory (`start` runs it from the main checkout it verified), and refuses a `--common`
other than that checkout's git common directory. `start` reads the PR's base and head
(`gh pr view`), fetches the base, reads the role's definition from the base
(`git show origin/<base>:.claude/agents/<role>.md`, never from the brief or the working tree),
creates the worktree `.agents/worktrees/<id>` of the main checkout detached at `origin/<base>`
(so the session loads the base's hook configuration), and starts a detached supervisor
(`supervise`, its own session), then returns once the supervisor has written the launch record
and started the role.

The supervisor appends the launch record with its own pid as `launcher_pid`, then starts the
runtime's headless command in the worktree, in a process group of its own, with AGENT_ROLE,
AGENT_LAUNCH_ID, and AGENTS_HOOK_ROOT (the main checkout) set and BASH_ENV and ENV removed. It
stays the role's parent until the role ends, then runs the process guard
(`.agents/policy/session_guard.py`) on the worktree and, for a dirty worktree, the configured
gates (`gate_on_stop.gates`, with the main checkout's config), since neither runtime fires a stop
hook in print mode, and writes the outcome to the launch's status file. For `agy`, a
`print_timeout` in the CLI output ends the launch as failed even when the process exits 0
(template ADR 0065).

The Grok Build command (#1389), `grok` (the default runtime), as the user guide installed with
the CLI documents it (`~/.grok/docs/user-guide/`, `grok 2.0.15`; cited as G/<chapter>:<line>):

    grok --trust --always-approve --output-format stream-json --no-wait-for-background
         --prompt-file <state>/prompt.md -s <uuid> [-m <id>] [--reasoning-effort <level>]
         [--max-turns <n>]

- `--prompt-file` (G/14-headless-mode.md:68), the launch's `prompt.md`, starts the headless run
  by itself: "`--prompt-json` and `--prompt-file` also trigger it" (:9), "(or use
  `--prompt-json` / `--prompt-file`)" (:48). The launcher never sends `-p` (`--single`): grok
  2.0.15 refuses the two together and exits 2 ("the argument '--single [<PROMPT>]' cannot be
  used with '--prompt-file <PATH>'", the Lead's live run of 2026-12-14), and the same command
  without `-p` exits 0 with a `result`/`success` line. The prompt is never an argument either:
  a word after a flag can be read as a grok command (:33).
- `--trust` trusts the worktree's folder, which loads its project hooks, instructions, and
  skills in a headless run (G/22-permissions-and-safety.md:604, G/10-hooks.md:86 and :88). It
  is not in `grok --help` (2.0.15); the Lead's live runs of 2026-12-13 and 2026-12-14 ran with
  it, and a test pins it.
- `--always-approve` runs tool calls without prompts while deny rules and hooks still apply
  (G/14-headless-mode.md:769); without it a call that needs approval is refused and the run
  still exits 0 (:771).
- `--output-format stream-json` (G/14-headless-mode.md:56): one JSON event per line.
- `--no-wait-for-background` ends the run when its turn ends, instead of waiting up to 10
  minutes for background work it started (G/14-headless-mode.md:814, :816).
- `-s <uuid>` creates the session with an id chosen up front (G/14-headless-mode.md:50), so a
  run that ends without a result can still be resumed (:830); it is kept in status.json as
  `session_id`.
- `-m` (G/14-headless-mode.md:49) when `start` was given `--model`; `--reasoning-effort`
  (:63) when given `--effort` other than `default` (the router's word for the CLI's own
  default); `--max-turns` (:62) when given `--max-turns`. A model without effort levels
  ignores the flag and the run goes on: with `-m grok-4.7 --reasoning-effort high` the live
  run of 2026-12-14 exited 0 with a `result`/`success` line and the stderr warning "Grok 4.7
  has no effort levels; ignoring --effort/--reasoning-effort high". The launcher still sends
  it, so a model that has levels gets the route's effort.
- The auto-updater is off through the environment, `GROK_DISABLE_AUTOUPDATER=1`, process scope
  (G/14-headless-mode.md:937). The guide also lists a `--no-auto-update` flag (:70, :936), but
  `grok --help` (2.0.15) does not, so the launcher sends the variable, never the flag; the
  role's output is a file, which the guide counts as non-TTY suppression too (:938).

The agent identity (#1088): when the main checkout's `.agents/config.json` sets
`agent_identity_env` to the path of an env file (relative to the main checkout, or absolute),
the role runs with that file's variables (for example GH_CONFIG_DIR and the GIT_AUTHOR_* and
GIT_COMMITTER_* names), and without the caller's GH_TOKEN, GITHUB_TOKEN, GH_ENTERPRISE_TOKEN,
and GITHUB_ENTERPRISE_TOKEN unless the file sets them. The file holds `NAME=value` lines
(`export` allowed, `#` comments), read without a shell: a value a shell would expand, and a
name the launcher sets or refuses itself (the role variables, BASH_ENV, ENV, and the git
location variables), refuse the launch. `start` reads it before it creates anything and
`supervise` reads it again before the record, and either refuses, naming the file, when it is
missing, unreadable, sets nothing, or is invalid: a launch never falls back to the caller's
identity. A file that sets neither GH_CONFIG_DIR nor GH_TOKEN to a value is refused too, naming
both: with the git author alone, `gh` would keep the caller's login (#1188). With the key unset
(absent or null), the role keeps the caller's environment.

The required model (#1175): when the main checkout's `.agents/config.json` sets
`model_routing.enabled` to true and `model_routing.models` has an entry for the runtime (its
agent-records name: `grok`, and `antigravity` for `agy`), `start`
refuses without `--model`
before it creates anything, naming the missing model and the config key, so a routed role
never runs on the session's model by omission. With routing off, a runtime without an entry,
or a missing or malformed `models`, `--model` stays optional and a launch behaves as before.

The launch record (the contract `.agents/policy/role_binding.py` reads for the adapters): one
JSON object per line, appended to `<git common dir>/<LAUNCH_RECORD>` (`policy.LAUNCH_RECORD`,
`agents/launches.jsonl`), written before the role process starts:

    {"id": "<16 lowercase hex>", "role": "reviewer", "pr": <int>, "base": "<base branch>",
     "head_at_start": "<PR head sha at start>", "worktree": "<absolute worktree path>",
     "launcher_pid": <supervisor pid>, "time": "<UTC ISO 8601, seconds, Z>",
     "model": "<the --model given to start>" or null, "runtime": "<agent-records name>"}

`model` is the requested model and `runtime` the runtime by its agent-records name (`grok`,
and `antigravity` for `agy`), the key of its map in `model_routing.models` (#1173). A record
written before #1173 has neither, and one written before #1389 may name a runtime the launcher
no longer starts: the launcher never reads a record's `runtime` back, and the readers
(role_binding.py, scripts/agent_records.py) take the field as written; the keys are unchanged.

The rest of a launch's state lives in `<git common dir>/agents/launches/<id>/`: `launch.json`
(what `start` hands the supervisor), `prompt.md`, `output.jsonl` (the role's stream-json output),
`stderr.log`, `supervisor.log`, and `status.json` (`state` "running", "done", or "failed", the
pids with their process start times, `session_id` (the grok session, else null), and after the
role ends `exit_code`, `finished`, `guard`, `gate`, `result`, `stopped`, `model_requested`,
`model_reported`). Nothing is kept outside the git common directory and the worktree.

A grok run finished only when its stream holds a `result` line of subtype `success`: a run
that fails, is cancelled (exit 130 or 143 on SIGINT or SIGTERM), hits its turn limit, or is
stopped by a hook writes none, whatever its exit code (G/14-headless-mode.md:521, :529, :978).
Without one, `finished` is false and the launch is failed, with its exit code, even at exit 0;
`wait` prints it as not finished, never as done.

The model a role ran on (#1173): the launch record is written before the role starts, so the
model the role's output reports is kept in `status.json` as `model_reported`, next to
`model_requested`; `scripts/agent_records.py` reads both. `reported_model` takes it from the
`model` of the grok stream's `system`/`init` line (G/14-headless-mode.md:513), non-empty text
other than the literal `unknown`, which the guide writes when no model is known. `agy` prints
plain text, which is never read for a model, so `model_reported` is null (unknown) for `agy`
and for any output that names none; the launcher reads no other form, and never guesses the
model from the request.

`stop` signals only processes the launcher started for that launch, never a pid it takes from a
file alone: it asks the supervisor the launch record names (SIGTERM, then again after a grace
period, STOP_GRACE, longer than the 10 s Grok may take to stop its background work before it
exits, G/14-headless-mode.md:979), only while status.json names the same pid and start time and `/proc/<pid>/cmdline` shows
this script running `supervise <id>` for this repository (without /proc, as on macOS, the start
time is ps `lstart` and the command line ps `args`, #1123); the supervisor passes the signal to the
role's process group while it is still the role's unreaped parent and escalates to SIGKILL on the
second. After the role ended, it ends the lingering processes the guard recorded in the role's
process group, only while each still runs inside the launch's own worktree. The launch's own
worktree is `<main checkout>/.agents/worktrees/<id>` exactly as `start` creates it: the record (and
for `supervise`, launch.json) must name that path literally, no component under the main checkout
may be a symlink, and git must list it as a worktree; otherwise nothing is signalled and
`supervise` refuses. A stop that arrives before the role starts prevents the start. It never
matches processes by name or pattern (template ADR 0040).

The launched role is a background process the Lead owns (`AGENTS.md` Section 4): `stop` ends it.
Its worktree is removed by `python3 scripts/agents_clean.py --apply` once its information is
retrieved (with the Claude Code sandbox on, the maintainer runs it outside Claude Code:
agent-delivery Section 9, One cleanup path): the janitor removes a launcher worktree whose launch
is done or failed and whose head is merged, keeps one whose launch still runs, and names one it cannot judge (#937 item 4).

Exit codes: `wait` 0 done, 1 failed, 2 timeout (the line starts with `TIMEOUT:`); `stop` 0 when no
recorded process still runs, 1 otherwise; every command 3 on an error or a refusal.
"""
import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parents[1] / ".agents" / "policy"
sys.path.insert(0, str(POLICY_DIR))
import gate_on_stop  # noqa: E402
import process_liveness  # noqa: E402
import session_guard  # noqa: E402
from policy import LAUNCH_RECORD  # noqa: E402
from process_liveness import as_pid  # noqa: E402

# The roles each runtime starts, with the definition each reads from the base (template ADR
# 0063: the Reviewer first; Implementers and the Integrator stay as they are until a later
# decision).
DEFAULT_RUNTIME = "grok"
RUNTIMES = {
    "grok": {"roles": {"reviewer": ".claude/agents/reviewer.md"}, "program": "grok"},
    "agy": {"roles": {"reviewer": ".claude/agents/reviewer.md"}, "program": "agy"},
}
ROLES = RUNTIMES[DEFAULT_RUNTIME]["roles"]  # the default runtime's table (backward compatible)
ROLE_VARIABLES = ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")
# Files bash and sh read before a command: a hook's `bash -c` would run them (the research report).
REMOVED_VARIABLES = ("BASH_ENV", "ENV")
# Variables that point git at another repository or work tree than the current directory's: `start`
# refuses while one is set (template ADR 0063, #943).
GIT_LOCATION_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")
# The agent identity (#1088): `agent_identity_env` in the main checkout's .agents/config.json
# names an env file whose variables the role runs with. Unset (absent or null), nothing changes.
# A runtime's key in `model_routing.models` of .agents/config.json is the agent records' name
# for it (#1175): the launcher's own name, except `agy`, which the records call `antigravity`.
MODEL_MAP_KEYS = {"agy": "antigravity"}
IDENTITY_KEY = "agent_identity_env"
IDENTITY_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
IDENTITY_ASSIGNMENT = re.compile(r"(?:export[ \t]+)?([^=\s]*)=(.*)")
# A value a shell would read as written: no expansion, quote, escape, or word break.
IDENTITY_PLAIN = re.compile(r"[A-Za-z0-9_./:@%+,=-]*")
IDENTITY_DOUBLE_QUOTED_FORBIDDEN = re.compile(r'["$`\\]')
# What an identity file may not set: the role binding, the shell start files, git location.
IDENTITY_FORBIDDEN = ROLE_VARIABLES + REMOVED_VARIABLES + GIT_LOCATION_VARIABLES
# The caller's GitHub tokens: gh prefers them over GH_CONFIG_DIR, so with an identity file they
# are dropped unless the file sets them itself.
CALLER_TOKENS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
# What selects the agent's `gh` login: a file that sets neither to a value, the git author
# alone for example, would leave `gh` on the caller's default login, so it is refused (#1188).
IDENTITY_GH_LOGIN = ("GH_CONFIG_DIR", "GH_TOKEN")
# The Grok Build headless command (#1389); the module docstring cites where each flag is
# documented. The prompt file, the session id, and the optional flags follow it.
RUNTIME_COMMAND = ("grok", "--trust", "--always-approve", "--output-format", "stream-json",
                   "--no-wait-for-background")
# The auto-updater off for the role's process (G/14-headless-mode.md:937).
GROK_ENVIRONMENT = {"GROK_DISABLE_AUTOUPDATER": "1"}
# `--effort`: `default` sends no flag; the rest are the CLI's canonical levels
# (G/14-headless-mode.md:63).
EFFORTS = ("default", "none", "minimal", "low", "medium", "high", "xhigh", "max")
AGY_PRINT_TIMEOUT_MARKERS = ("AGY_ERROR", "print_timeout")
WORKTREES = Path(".agents") / "worktrees"
LAUNCH_STATE = "agents/launches"
ID_PATTERN = re.compile(r"[0-9a-f]{16}")
DEFAULT_TIMEOUT = 170
MAX_TIMEOUT = 570
POLL_INTERVAL = 1.0
START_TIMEOUT = 60
# Longer than the 10 s a signalled grok run may take to stop its background work
# (G/14-headless-mode.md:979).
STOP_GRACE = 15
GH_TIMEOUT = 60
RESULT_CHARS = 2000
MODEL_CHARS = 200
FINAL_STATES = ("done", "failed")


class LaunchError(Exception):
    """The launcher cannot or will not go on (exit 3)."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise LaunchError(message)


# ---- Building a launch -------------------------------------------------------------------------

def role_environment(base, role, launch_id, hook_root, identity=None):
    """The role's environment: `base` with the three role variables set and BASH_ENV, ENV gone.
    With an `identity` (the variables of the agent identity file), the caller's GitHub tokens are
    dropped and the identity's variables set, so the role never keeps the caller's identity."""
    removed = REMOVED_VARIABLES + (CALLER_TOKENS if identity is not None else ())
    env = {key: value for key, value in base.items() if key not in removed}
    env.update(identity or {})
    env.update(AGENT_ROLE=role, AGENT_LAUNCH_ID=launch_id, AGENTS_HOOK_ROOT=str(hook_root))
    return env


def identity_value(text):
    """The value a shell assigns for `text`, or None when a shell would expand, escape, or split
    it (single quotes, double quotes without `$`, backquote, or backslash, or a plain word)."""
    if len(text) >= 2 and text[0] == text[-1] == "'" and "'" not in text[1:-1]:
        return text[1:-1]
    if len(text) >= 2 and text[0] == text[-1] == '"' and not \
            IDENTITY_DOUBLE_QUOTED_FORBIDDEN.search(text[1:-1]):
        return text[1:-1]
    return text if IDENTITY_PLAIN.fullmatch(text) else None


def read_identity(path):
    """The variables the agent identity file at `path` sets, read without running a shell: one
    `NAME=value` per line (optionally `export NAME=value`), blank lines and `#` comments. A file
    that cannot be read, sets nothing, has a line a shell would expand or run, sets a variable
    of IDENTITY_FORBIDDEN, or sets none of IDENTITY_GH_LOGIN to a value refuses the launch, naming
    the file (#1088, #1188)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        reason = getattr(error, "strerror", None) or str(error)
        raise LaunchError(f"refused: cannot read the agent identity file {path} ({IDENTITY_KEY} "
                          f"in .agents/config.json): {reason}; a launch never falls back to the "
                          "caller's identity") from None
    variables = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = IDENTITY_ASSIGNMENT.fullmatch(line)
        value = identity_value(match.group(2)) if match else None
        if match is None or not IDENTITY_NAME.fullmatch(match.group(1)) or value is None:
            raise LaunchError(f"refused: the agent identity file {path} ({IDENTITY_KEY}), line "
                              f"{number}, is not a plain `NAME=value` assignment (no "
                              "expansion, `~`, command, or unquoted space)")
        if match.group(1) in IDENTITY_FORBIDDEN:
            raise LaunchError(f"refused: the agent identity file {path} ({IDENTITY_KEY}), line "
                              f"{number}, sets {match.group(1)}, which a launch sets or refuses "
                              "itself")
        variables[match.group(1)] = value
    if not variables:
        raise LaunchError(f"refused: the agent identity file {path} ({IDENTITY_KEY}) sets no "
                          "variable; a launch never falls back to the caller's identity")
    if not any(variables.get(name) for name in IDENTITY_GH_LOGIN):
        if variables.get("GITHUB_TOKEN"):
            raise LaunchError(f"refused: the agent identity file {path} ({IDENTITY_KEY}) sets "
                              "GITHUB_TOKEN but neither GH_CONFIG_DIR nor GH_TOKEN to a value; "
                              "GITHUB_TOKEN alone is not accepted, because the launcher selects "
                              "the agent's `gh` login by those two settings only (`setup` Section "
                              "7, item 4): set GH_TOKEN (which `gh` reads first) or GH_CONFIG_DIR")
        raise LaunchError(f"refused: the agent identity file {path} ({IDENTITY_KEY}) sets "
                          f"neither {' nor '.join(IDENTITY_GH_LOGIN)} to a value, so `gh` would "
                          "keep the caller's login; set one of them to the agent's")
    return variables


def launch_identity(main):
    """The agent identity variables for a launch from `main`, or None when the main checkout's
    .agents/config.json leaves `agent_identity_env` unset (absent or null). A relative path is
    read from the main checkout. A config that exists but is not a JSON object refuses, since it
    cannot tell whether an identity is required."""
    path = Path(main) / ".agents" / "config.json"
    if not path.exists():
        return None
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = None
    if not isinstance(config, dict):
        raise LaunchError(f"refused: {path} is not a readable JSON object, so `{IDENTITY_KEY}` "
                          "cannot be read")
    value = config.get(IDENTITY_KEY)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise LaunchError(f"refused: {IDENTITY_KEY} in {path} must be the path of an env file, "
                          f"not {value!r}")
    named = Path(os.path.expanduser(value))
    return read_identity(named if named.is_absolute() else Path(main) / named)


def required_model_key(config, runtime):
    """The `model_routing.models` key of `runtime` when `start` must be given `--model`: the
    config enables model routing and its map has an entry (a non-empty object) for the runtime.
    None otherwise, also for a missing or malformed block, which maps no runtime (#1175)."""
    routing = config.get("model_routing") if isinstance(config, dict) else None
    if not isinstance(routing, dict) or routing.get("enabled") is not True:
        return None
    models = routing.get("models")
    key = records_name(runtime)
    entry = models.get(key) if isinstance(models, dict) else None
    return key if isinstance(entry, dict) and entry else None


def refuse_without_a_routed_model(main, runtime, model):
    """Refuse a `start` without `--model` while the main checkout's config routes models and
    maps this runtime's tiers: the role would run on the session's model whatever the router
    printed (#1175). With routing off, or no entry for the runtime, nothing is required."""
    if model and model.strip():
        return
    try:
        config = read_json(Path(main) / ".agents" / "config.json")
    except OSError:
        config = None
    key = required_model_key(config, runtime)
    if key is not None:
        raise LaunchError(f"refused: --model is missing: model_routing is enabled and "
                          f"model_routing.models.{key} in .agents/config.json maps this "
                          f"runtime's tiers; pass the model that `python3 "
                          f"scripts/model_route.py --runtime {key} ...` prints as --model")


def records_name(runtime):
    """The agent-records name of `runtime`, the key of its map in `model_routing.models`."""
    return MODEL_MAP_KEYS.get(runtime, runtime)


def roles_for(runtime):
    """The launchable roles and definition paths for `runtime`."""
    try:
        return RUNTIMES[runtime]["roles"]
    except (KeyError, TypeError) as error:
        raise LaunchError(f"refused: no launchable runtime {runtime!r} "
                          f"(runtimes: {', '.join(sorted(RUNTIMES))})") from error


def runtime_program(runtime):
    return RUNTIMES[runtime]["program"]


def runtime_environment(runtime):
    """The variables the runtime's role process gets on top of the role environment."""
    return dict(GROK_ENVIRONMENT) if runtime == "grok" else {}


def role_command(runtime, model, prompt, prompt_file=None, session_id=None, effort=None,
                 max_turns=None):
    """The runtime's headless command; `--sandbox` stays at the user's setting (template ADR
    0063). For grok, the documented command of the module docstring: the prompt goes by
    `prompt_file`, never as an argument, and `session_id` is required; `effort` (other than
    `default`) and `max_turns` are sent when given. `agy` takes the prompt text."""
    if runtime == "agy":
        command = ["agy"]
        if model:
            command += ["--model", model]
        command += ["--print", prompt, "--dangerously-skip-permissions"]
        return command
    if not prompt_file or not session_id:
        raise LaunchError("the grok command needs the prompt file and the session id")
    command = [*RUNTIME_COMMAND, "--prompt-file", str(prompt_file), "-s", str(session_id)]
    if model:
        command += ["-m", model]
    if effort and effort != "default":
        command += ["--reasoning-effort", effort]
    if max_turns:
        command += ["--max-turns", str(max_turns)]
    return command


def definition_body(text):
    """A role definition without its YAML frontmatter."""
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            return text[end + len("\n---\n"):]
    return text


def build_prompt(definition, brief, worktree, pr):
    """The role definition's body, then where the role works, then the Lead's brief."""
    return (f"{definition_body(definition).strip()}\n\n"
            f"## Launch\n\n"
            f"- **Worktree**: `{worktree}`, your own worktree, checked out detached at the base. "
            f"Run every command in it.\n"
            f"- **Pull request**: #{pr}\n\n"
            f"## Brief\n\n{brief.strip()}\n")


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- git, gh, and the launch's files ------------------------------------------------------------

def run(command, cwd, timeout=GH_TIMEOUT, env=None):
    try:
        result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False,
                                timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise LaunchError(f"`{' '.join(command[:3])}` timed out after {timeout} s") from None
    except OSError as error:
        raise LaunchError(f"`{command[0]}` could not run: {error.strerror}") from None
    if result.returncode != 0:
        raise LaunchError(f"`{' '.join(command[:3])}` failed: {result.stderr.strip()}")
    return result.stdout


def repository(cwd="."):
    """(git common directory, main checkout), both absolute."""
    common = Path(run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                      cwd).strip())
    if common.name != ".git":
        raise LaunchError(f"{common} is not the .git directory of a main checkout")
    return common, common.parent


def state_dir(common, launch_id):
    if not ID_PATTERN.fullmatch(launch_id or ""):
        raise LaunchError(f"{launch_id!r} is not a launch id (16 lowercase hex characters)")
    return common / LAUNCH_STATE / launch_id


def read_records(common):
    path = common / LAUNCH_RECORD
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    records = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            records.append(entry)
    return records


def find_record(common, launch_id):
    state_dir(common, launch_id)
    for entry in read_records(common):
        if entry.get("id") == launch_id:
            return entry
    raise LaunchError(f"no launch {launch_id} in {common / LAUNCH_RECORD}")


def append_record(common, record):
    path = common / LAUNCH_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def write_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


# ---- Processes -----------------------------------------------------------------------------------

# The process readers live in .agents/policy/process_liveness.py (#1217); these read the /proc
# root session_guard.PROC names, and answer None for both "not listed" and "cannot tell".

def _stat_fields(pid):
    """The fields of /proc/<pid>/stat after the command name, or None."""
    return process_liveness.stat_fields(pid, session_guard.PROC)


def has_proc():
    """Whether this host has /proc to read processes from (Linux); without it, ps (#1123)."""
    return process_liveness.has_proc(session_guard.PROC)


def _ps_fields(pid):
    """(state, process group, start time) of `pid` from ps, or None."""
    return process_liveness.ps_fields(pid) or None


def process_start(pid):
    """The process's start identity, or None: with /proc its start time in clock ticks since boot
    (stat field 22), without /proc (macOS) its start time to the second from ps (`lstart`)."""
    if not has_proc():
        found = _ps_fields(pid)
        return found[2] if found else None
    fields = _stat_fields(pid)
    return fields[19] if fields and len(fields) > 19 else None


def process_group(pid):
    if not has_proc():
        found = _ps_fields(pid)
        return found[1] if found else None
    fields = _stat_fields(pid)
    return int(fields[2]) if fields and len(fields) > 2 else None


def alive(pid, start):
    """True while `pid` is the same running process that was recorded with `start`: not a zombie,
    and its start identity unchanged, so a pid reused by a later process is not alive (False).
    None (unknown) when the host cannot tell, as when ps fails or times out (#1217): every caller
    reads None as "cannot tell", never as ended. The answer is process_liveness.same_process."""
    return process_liveness.same_process(pid, start, session_guard.PROC)


def signal_process(pid, start, signum):
    """Signal `pid` only while it is the process recorded with `start`: True when signalled,
    False when it no longer runs, None when that cannot be told (nothing is signalled)."""
    answer = alive(pid, start)
    if answer is not True:
        return answer
    try:
        os.kill(pid, signum)
        return True
    except ProcessLookupError:
        return False


# ---- The launch's own worktree -------------------------------------------------------------------

def expected_worktree(main, launch_id):
    """`<main checkout>/.agents/worktrees/<id>`, with only the main checkout's path resolved."""
    return Path(os.path.realpath(main)) / WORKTREES / launch_id


def is_real_directory(main, path):
    """True when `path`, under the resolved main checkout, is a directory reached through no
    symlink: none of `.agents`, `worktrees`, or `<id>` is one, and it resolves to itself."""
    base = Path(os.path.realpath(main))
    parts = [base / ".agents", base / WORKTREES, Path(path)]
    return (not any(os.path.islink(part) for part in parts) and os.path.isdir(path)
            and os.path.realpath(path) == str(path))


def registered_worktrees(main):
    """The paths `git worktree list --porcelain` lists for the main checkout (empty on error)."""
    try:
        listing = run(["git", "worktree", "list", "--porcelain"], main)
    except LaunchError:
        return set()
    return {line[len("worktree "):] for line in listing.splitlines()
            if line.startswith("worktree ")}


def own_worktree(main, launch_id, named):
    """The launch's worktree, resolved as `start` creates it, when `named` (from the record or
    launch.json) names it, it is a real directory, and git lists it; else None.

    Only the main checkout's part of `named` is resolved, so a checkout reached through a
    symlink (on macOS `/var` is `/private/var`) still matches (#1349). The rest must read
    `.agents/worktrees/<id>` literally, with no `..`, and none of those three may be a symlink,
    so a symlink cannot widen it."""
    expected = expected_worktree(main, launch_id)
    if (not isinstance(named, str) or not os.path.isabs(named)
            or os.path.normpath(named) != named
            or len(Path(named).parents) <= len(WORKTREES.parts)):
        return None
    checkout = Path(named).parents[len(WORKTREES.parts)]
    if (checkout / WORKTREES / launch_id != Path(named)
            or os.path.realpath(checkout) != os.path.realpath(main)):
        return None
    registered = {os.path.realpath(path) for path in registered_worktrees(main)}
    if not is_real_directory(main, expected) or str(expected) not in registered:
        return None
    return str(expected)


# ---- start ---------------------------------------------------------------------------------------

def refuse_inside_a_role(env):
    """Refuse when the environment carries a role: a role cannot launch another."""
    carried = [name for name in ("AGENT_ROLE", "AGENT_LAUNCH_ID") if env.get(name)]
    if carried:
        raise LaunchError(f"refused: this session runs as a role ({', '.join(carried)} is set), "
                          "and a role cannot launch another (template ADR 0063)")


def refuse_unless_launchable(env, role, runtime=DEFAULT_RUNTIME):
    """Refuse inside a role's environment, and for a role not in the runtime table (`start` and
    `supervise` both check, so the guarantee does not rest on the command policy alone)."""
    refuse_inside_a_role(env)
    roles = roles_for(runtime)
    if role not in roles:
        raise LaunchError(f"refused: no launchable role {role!r} (roles: "
                          f"{', '.join(sorted(roles))})")


def launch_checkout(env, cwd=".", command="start"):
    """(git common directory, main checkout) when `command` runs from the main checkout itself.

    Refuses from any other checkout, so a session in an agent's worktree (`.claude/worktrees/*`,
    `.agents/worktrees/*`) cannot start a role through state the command policy cannot see in one
    command, such as a launcher path set in an earlier command (template ADR 0063, #943). A linked
    worktree's git directory differs from the common directory; both, and the top level, are
    compared as real paths, so a symlink to a worktree is judged as the worktree. GIT_DIR,
    GIT_WORK_TREE, and GIT_COMMON_DIR are refused, never ignored: with one set, git would describe
    another checkout than the current directory's."""
    overrides = [name for name in GIT_LOCATION_VARIABLES if name in env]
    if overrides:
        raise LaunchError(f"refused: {', '.join(overrides)} is set; `{command}` judges its "
                          "checkout from the current directory alone and runs only without git "
                          "location overrides (template ADR 0063)")
    here = os.path.realpath(cwd)
    try:
        toplevel, git_dir, common = run(
            ["git", "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir",
             "--git-common-dir"], cwd, env=env).splitlines()
    except (LaunchError, ValueError):
        raise LaunchError(f"refused: {here} is not inside the main checkout of a repository; "
                          f"`{command}` runs only from the main checkout (template ADR 0063)"
                          ) from None
    real_top, real_git, real_common = (os.path.realpath(path)
                                       for path in (toplevel, git_dir, common))
    if (real_git != real_common or os.path.basename(real_common) != ".git"
            or os.path.dirname(real_common) != real_top):
        main = os.path.dirname(real_common)
        raise LaunchError(f"refused: {real_top} is not the main checkout ({main}); `{command}` "
                          "runs only from the main checkout, never from an agent's worktree "
                          "(template ADR 0063)")
    return Path(common), Path(common).parent


def command_start(args, env):
    if args.runtime != "grok" and ((args.effort or "default") != "default" or args.max_turns):
        raise LaunchError(f"refused: --effort and --max-turns are sent to grok only, not to "
                          f"{args.runtime}")
    refuse_unless_launchable(env, args.role, args.runtime)
    common, main = launch_checkout(env)
    # Checked before anything is created; `supervise` reads the file again for the role (#1088).
    launch_identity(main)
    refuse_without_a_routed_model(main, args.runtime, args.model)
    try:
        brief = Path(args.brief_file).read_text(encoding="utf-8")
    except OSError as error:
        raise LaunchError(f"cannot read the brief {args.brief_file}: {error.strerror}") from None
    if not brief.strip():
        raise LaunchError(f"the brief {args.brief_file} is empty")
    pr = json.loads(run(["gh", "pr", "view", str(args.pr), "--json", "baseRefName,headRefOid"],
                        main))
    base, head = pr["baseRefName"], pr["headRefOid"]
    run(["git", "fetch", "-q", "origin", base], main, timeout=300)
    definition = run(["git", "show", f"origin/{base}:{roles_for(args.runtime)[args.role]}"], main)
    launch_id = secrets.token_hex(8)
    worktree = expected_worktree(main, launch_id)
    run(["git", "worktree", "add", "-q", "--detach", str(worktree), f"origin/{base}"], main,
        timeout=300)
    state = state_dir(common, launch_id)
    state.mkdir(parents=True)
    (state / "prompt.md").write_text(build_prompt(definition, brief, worktree, args.pr),
                                     encoding="utf-8")
    write_json(state / "launch.json", {
        "id": launch_id, "role": args.role, "pr": int(args.pr), "base": base,
        "head_at_start": head, "worktree": str(worktree), "model": args.model,
        "hook_root": os.path.realpath(main), "runtime": args.runtime, "effort": args.effort,
        "max_turns": args.max_turns})
    with open(state / "supervisor.log", "w", encoding="utf-8") as log:
        supervisor = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "supervise", launch_id,
             "--common", str(common)],
            cwd=main, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True)

    def role_started():
        status = read_json(state / "status.json")
        return status is not None and bool(status.get("role_pid")
                                           or status.get("state") in FINAL_STATES)

    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if role_started():
            break
        if supervisor.poll() is not None:
            # The supervisor can write its final status and exit between the read above and the
            # poll, so the status is read once more before the launch is called failed (#1775).
            if role_started():
                break
            raise LaunchError(f"the supervisor of {launch_id} ended before the role started: "
                              f"{(state / 'supervisor.log').read_text(encoding='utf-8').strip()}")
        time.sleep(0.05)
    else:
        raise LaunchError(f"the supervisor of {launch_id} did not start the role within "
                          f"{START_TIMEOUT} s; end it with `stop {launch_id}`")
    print(f"LAUNCHED: {launch_id}: {args.role} for PR #{args.pr} (base {base}) in {worktree}")
    print(f"Wait: python3 scripts/agent_launch.py wait {launch_id} --timeout 540")
    return 0


# ---- supervise (the detached launcher process) ---------------------------------------------------

def stream_events(path):
    """The JSON objects of a stream-json output, one per line, in order; [] when it cannot be
    read. A line that is no JSON object is skipped."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def last_result(path, runtime=DEFAULT_RUNTIME):
    """The role's last output text: stream-json `result` for grok, plain stdout for AGY."""
    if runtime == "agy":
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        return text[-RESULT_CHARS:] if text else None
    found = None
    for event in stream_events(path):
        if event.get("type") == "result":
            found = event.get("result")
    return found[:RESULT_CHARS] if isinstance(found, str) else found


def run_finished(path):
    """True when the grok stream at `path` holds a `result` line of subtype `success`: only a
    run that finished writes one (G/14-headless-mode.md:521, :529)."""
    return any(event.get("type") == "result" and event.get("subtype") == "success"
               for event in stream_events(path))


def reported_model(path, runtime=DEFAULT_RUNTIME):
    """The model the role's output reports, cut to MODEL_CHARS, or None when it names none
    (#1173, #1389): the `model` of the grok stream's `system`/`init` line
    (G/14-headless-mode.md:513), non-empty text other than the literal `unknown`, which the CLI
    writes when no model is known. AGY prints plain text, which is never read for a model, and
    an output that cannot be read names none."""
    if runtime == "agy":
        return None
    for event in stream_events(path):
        if event.get("type") != "system" or event.get("subtype") != "init":
            continue
        model = event.get("model")
        if isinstance(model, str) and model.strip() and model.strip().lower() != "unknown":
            return model.strip()[:MODEL_CHARS]
        return None
    return None


def agy_print_timed_out(*paths):
    """True when AGY output names a print timeout (the CLI can still exit 0; template ADR 0065)."""
    parts = []
    for path in paths:
        try:
            parts.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    combined = "\n".join(parts)
    return all(marker in combined for marker in AGY_PRINT_TIMEOUT_MARKERS)


def post_run_checks(worktree, main, role_group):
    """(guard, gate): the processes still running in the worktree, then the gates' outcome.
    Neither runs once the worktree is no longer a real directory (a symlink put in its place)."""
    if not is_real_directory(main, worktree):
        return [], {"code": 2, "message": f"Checks not run: {worktree} is no longer the "
                                          "launch's own worktree (a symlink or missing)."}
    lingering = session_guard.lingering_processes(worktree)
    guard = None if lingering is None else [
        {"pid": pid, "start": process_start(pid), "group": process_group(pid),
         "command": command, "role_group": process_group(pid) == role_group}
        for pid, command in lingering]
    try:
        config = read_json(Path(main) / ".agents" / "config.json") or {}
        code, message = gate_on_stop.gates(worktree, config)
    except Exception as error:  # noqa: BLE001 - recorded as a failed gate, never a pass
        code, message = 2, f"Stop gate could not run: {error}"
    return guard, {"code": code, "message": message}


def command_supervise(args, env):
    # The same refusals as `start`, before anything is read: `start` runs the supervisor from the
    # main checkout it verified, so a `supervise` from an agent's worktree, with a git location
    # override, or naming another repository's common directory refuses (template ADR 0063).
    refuse_inside_a_role(env)
    verified, _ = launch_checkout(env, command="supervise")
    if os.path.realpath(args.common) != os.path.realpath(verified):
        raise LaunchError(f"refused: --common {args.common} is not the git common directory of "
                          f"the main checkout `supervise` runs from ({verified})")
    common = Path(verified)
    state = state_dir(common, args.id)
    launch = read_json(state / "launch.json")
    if launch is None or launch.get("id") != args.id:
        raise LaunchError(f"no launch.json for {args.id}")
    refuse_unless_launchable(env, launch.get("role"), launch.get("runtime", DEFAULT_RUNTIME))
    main = common.parent
    worktree = own_worktree(main, args.id, launch.get("worktree"))
    if worktree is None:
        raise LaunchError(f"refused: launch.json names {launch.get('worktree')!r}, not the "
                          f"launch's own worktree {expected_worktree(main, args.id)}")
    hook_root = launch.get("hook_root")
    if (not isinstance(hook_root, str) or not os.path.isabs(hook_root)
            or os.path.realpath(hook_root) != os.path.realpath(main)):
        raise LaunchError(f"refused: launch.json names the hook root {hook_root!r}, not the "
                          "main checkout")
    # From here on both are the resolved paths, however launch.json spells them (#1349).
    launch.update(worktree=worktree, hook_root=os.path.realpath(main))
    if any(entry.get("id") == args.id for entry in read_records(common)):
        raise LaunchError(f"launch {args.id} is already recorded")
    # Read again here, where the role's environment is built: a file removed or changed after
    # `start` checked it still refuses, before the record, never the caller's identity (#1088).
    identity = launch_identity(main)
    me = os.getpid()
    runtime = launch.get("runtime", DEFAULT_RUNTIME)
    grok = runtime == "grok"
    status = {"id": args.id, "state": "running", "launcher_pid": me,
              "launcher_start": process_start(me), "role_pid": None, "role_start": None,
              "started": now(), "stopped": False,
              "session_id": str(uuid.uuid4()) if grok else None}
    prompt_file = state / "prompt.md"
    prompt = prompt_file.read_text(encoding="utf-8")
    role_env = role_environment(env, launch["role"], args.id, launch["hook_root"], identity)
    role_env.update(runtime_environment(runtime))
    role = None
    signals = []

    def on_signal(signum, frame):
        signals.append(signum)
        status["stopped"] = True
        if role is not None and role.returncode is None:
            # The role is our unreaped child, so its pid, and its group, are still ours.
            try:
                os.killpg(role.pid, signal.SIGTERM if len(signals) == 1 else signal.SIGKILL)
            except ProcessLookupError:
                pass

    # The handlers and the status come before the record, so `stop` reaches the supervisor from
    # the moment it is recorded, and a stop that arrives before the role starts prevents it.
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    write_json(state / "status.json", status)
    append_record(common, {
        "id": args.id, "role": launch["role"], "pr": launch["pr"], "base": launch["base"],
        "head_at_start": launch["head_at_start"], "worktree": launch["worktree"],
        "launcher_pid": me, "time": now(), "model": launch.get("model"),
        "runtime": records_name(runtime)})
    with open(state / "output.jsonl", "w", encoding="utf-8") as out, \
            open(state / "stderr.log", "w", encoding="utf-8") as err:
        if status["stopped"]:
            status.update(state="failed", exit_code=None, guard=[], ended=now(), result=None,
                          gate={"code": 0, "message": ""},
                          error="stopped before the role started")
            write_json(state / "status.json", status)
            return 1
        try:
            command = role_command(runtime, launch.get("model"), prompt, prompt_file=prompt_file,
                                   session_id=status["session_id"], effort=launch.get("effort"),
                                   max_turns=launch.get("max_turns"))
            role = subprocess.Popen(command, cwd=launch["worktree"], env=role_env,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                    process_group=0)
        except OSError as error:
            status.update(state="failed", exit_code=None, guard=[], ended=now(), result=None,
                          gate={"code": 0, "message": ""},
                          error=f"`{runtime_program(runtime)}` could not start: {error.strerror}")
            write_json(state / "status.json", status)
            return 1
        status.update(role_pid=role.pid, role_start=process_start(role.pid))
        write_json(state / "status.json", status)
        exit_code = role.wait()
    guard, gate = post_run_checks(launch["worktree"], launch["hook_root"], role.pid)
    output, error = state / "output.jsonl", state / "stderr.log"
    timed_out = runtime == "agy" and agy_print_timed_out(output, error)
    # A grok run without a `result` line did not finish, whatever its exit code (#1389).
    finished = run_finished(output) if grok else None
    clean = (exit_code == 0 and not timed_out and finished is not False and not guard
             and gate["code"] == 0 and not status["stopped"])
    ended = {"state": "done" if clean else "failed", "exit_code": exit_code,
             "finished": finished, "guard": guard, "gate": gate,
             "result": last_result(output, runtime), "ended": now(),
             "model_requested": launch.get("model"),
             "model_reported": reported_model(output, runtime)}
    if timed_out:
        ended["error"] = "agy print_timeout in output (exit code was 0)"
    if finished is False:
        ended["error"] = (f"The run is not finished: its stream-json output has no `result` "
                          f"line (exit {exit_code}); grok writes none for a run that failed, was "
                          f"cancelled, hit its turn limit, or was stopped by a hook. Its session "
                          f"is {status['session_id']} (`grok -r <id>` resumes it).")
    status.update(**ended)
    write_json(state / "status.json", status)
    return 0


# ---- wait, status, stop ------------------------------------------------------------------------

def summary(launch_id, record, status):
    word = "DONE" if status["state"] == "done" else "FAILED"
    lines = [f"{word}: launch {launch_id} ({record.get('role')}, PR #{record.get('pr')}) "
             f"ended with exit {status.get('exit_code')}"
             + (" after stop" if status.get("stopped") else "") + "."]
    if status.get("error"):
        lines.append(status["error"])
    guard = status.get("guard")
    if guard is None:
        lines.append("Process guard: skipped (no /proc).")
    elif guard:
        lines.append(f"Process guard: {len(guard)} process(es) still run in "
                     f"{record.get('worktree')}; `stop {launch_id}` ends those of the role:")
        lines.extend(f"  {entry['pid']} {entry['command']}" for entry in guard)
    else:
        lines.append("Process guard: clear.")
    gate = status.get("gate") or {}
    lines.append("Gates: passed or not needed (clean worktree)." if not gate.get("code")
                 else gate.get("message", "Gates: failed."))
    if status.get("result"):
        lines.append(f"Result: {status['result']}")
    return "\n".join(lines)


def settled(common, launch_id):
    """The launch's status once final, a failed status when its supervisor died, else None: a
    supervisor whose liveness cannot be told is not taken for dead, so the wait goes on."""
    state = state_dir(common, launch_id)
    status = read_json(state / "status.json")
    if status and status.get("state") in FINAL_STATES:
        return status
    if status and alive(status.get("launcher_pid"), status.get("launcher_start")) is False:
        status = read_json(state / "status.json")  # it may have just written its result
        if status.get("state") in FINAL_STATES:
            return status
        return {**status, "state": "failed", "exit_code": None, "guard": [], "gate": {},
                "error": f"the supervisor of {launch_id} ended without a result; see "
                         f"{state / 'supervisor.log'}"}
    return None


def command_wait(args, sleep=time.sleep, clock=time.monotonic):
    common, _ = repository()
    record = find_record(common, args.id)
    deadline = clock() + args.timeout
    while True:
        status = settled(common, args.id)
        if status is not None:
            print(summary(args.id, record, status))
            return 0 if status["state"] == "done" else 1
        remaining = deadline - clock()
        if remaining <= 0:
            print(f"TIMEOUT: launch {args.id} ({record.get('role')}, PR #{record.get('pr')}) "
                  f"still runs after {args.timeout} s; wait again, or end it with "
                  f"`stop {args.id}`.")
            return 2
        sleep(min(POLL_INTERVAL, remaining))


def command_status(args):
    common, _ = repository()
    record = find_record(common, args.id)
    status = read_json(state_dir(common, args.id) / "status.json")
    print(json.dumps({"record": record, "status": status}, indent=2, sort_keys=True))
    return 0


def is_supervisor(pid, common, launch_id):
    """True while `pid` runs this script as the supervisor of `launch_id` in `common`: a pid and
    a start time read from a file are not enough, since anyone can read them from /proc.

    Without /proc, ps prints the arguments joined by spaces: the interpreter must be one word and
    the rest must read as this script's arguments, else the answer is no (#1123). When ps cannot
    tell (not found, timed out, an error exit) the answer is None, unknown, which `stop` reads
    as "cannot tell", never as "not the supervisor" (#1349)."""
    expected = [str(Path(__file__).resolve()), "supervise", launch_id, "--common", str(common)]
    if not has_proc():
        line = process_liveness.ps(pid, "args", wide=True)
        if line is None:
            return None
        interpreter, _, rest = line.partition(" ")
        return bool(interpreter) and rest == " ".join(expected)
    try:
        raw = (session_guard.PROC / str(pid) / "cmdline").read_bytes()
    except OSError:
        return False
    argv = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    return argv[1:] == expected


def worktree_pids(main, worktree):
    """The pids whose working directory is still inside the launch's own worktree, checked again
    on every call so a symlink put in its place later lists nothing."""
    if not worktree or not is_real_directory(main, worktree):
        return set()
    lingering = session_guard.lingering_processes(worktree)
    return {pid for pid, _ in lingering or []}


def command_stop(args, sleep=time.sleep, clock=time.monotonic):
    """Signal only what this launch started: the supervisor named by the launch record (with
    status.json agreeing) while it still runs this script for this launch, and the role's
    lingering processes while they still run inside the launch's own worktree."""
    common, main = repository()
    record = find_record(common, args.id)
    state = state_dir(common, args.id)
    status = read_json(state / "status.json") or {}
    worktree = own_worktree(main, args.id, record.get("worktree"))
    if worktree is None:
        print(f"The record of {args.id} names {record.get('worktree')!r}, not its own worktree "
              f"{expected_worktree(main, args.id)} (a real directory git lists); signalling no "
              "process by its working directory.")
    pid = as_pid(record.get("launcher_pid"))
    if pid is not None and status.get("launcher_pid") != pid:
        print(f"The status of {args.id} names another supervisor than its launch record; "
              "signalling neither.")
        pid = None
    launcher = (pid, status.get("launcher_start"))

    def supervising():
        """True, False, or None when whether the supervisor runs cannot be told."""
        if pid is None:
            return False
        answer = alive(*launcher)
        return answer and is_supervisor(pid, common, args.id)

    for attempt in range(2):
        if not supervising() or not signal_process(*launcher, signal.SIGTERM):
            break
        print(f"Asked the supervisor {pid} of {args.id} to end its role"
              + (" (again: SIGKILL to the role)" if attempt else "") + ".")
        deadline = clock() + STOP_GRACE
        while supervising() and clock() < deadline:
            sleep(0.1)
    status = read_json(state / "status.json") or status
    role = (as_pid(status.get("role_pid")), status.get("role_start"))
    lingering = [(as_pid(entry.get("pid")), entry.get("start"), entry.get("command"))
                 for entry in status.get("guard") or []
                 if isinstance(entry, dict) and entry.get("role_group")]
    inside = worktree_pids(main, worktree)
    for entry_pid, start, command in lingering:
        if entry_pid in inside and role[0] is not None \
                and process_group(entry_pid) == role[0] \
                and signal_process(entry_pid, start, signal.SIGTERM):
            print(f"Ended the role's lingering process {entry_pid} {command}.")
    deadline = clock() + STOP_GRACE
    while True:
        inside = worktree_pids(main, worktree)
        answers = [(pid, supervising())] + [
            (entry_pid, alive(entry_pid, start))
            for entry_pid, start in [role] + [entry[:2] for entry in lingering]
            if entry_pid in inside]
        remaining = [entry_pid for entry_pid, answer in answers if answer]
        unknown = [entry_pid for entry_pid, answer in answers if answer is None]
        if not (remaining or unknown) or clock() >= deadline:
            break
        sleep(0.1)
    if remaining:
        print(f"Still running for launch {args.id}: {', '.join(map(str, remaining))}.")
    if unknown:
        print(f"Cannot tell whether {', '.join(map(str, unknown))} of launch {args.id} still "
              f"run: ps could not answer; run `stop {args.id}` again.")
    if remaining or unknown:
        return 1
    print(f"STOPPED: no process of launch {args.id} ({record.get('role')}) runs."
          + (f" Once you are done, `python3 scripts/agents_clean.py --apply` removes its worktree "
             f"{worktree}; with the Claude Code sandbox on, ask the maintainer to run it outside "
             f"Claude Code." if worktree else ""))
    return 0


# ---- main ---------------------------------------------------------------------------------------

def bounded_timeout(text):
    if not text.isdigit() or not 1 <= int(text) <= MAX_TIMEOUT:
        raise argparse.ArgumentTypeError(f"{text!r} is not 1 to {MAX_TIMEOUT} seconds")
    return int(text)


def positive_turns(text):
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive number of turns")
    return int(text)


def pull_request(text):
    if not text.isdigit():
        raise argparse.ArgumentTypeError(f"{text!r} is not a pull request number")
    return text


def parser():
    top = Parser(prog="agent_launch.py", description=__doc__.split("\n\n")[0])
    commands = top.add_subparsers(dest="command", required=True, parser_class=Parser)
    start = commands.add_parser("start", help="launch a role for a pull request")
    start.add_argument("--role", required=True)
    start.add_argument("--pr", required=True, type=pull_request)
    start.add_argument("--brief-file", required=True)
    start.add_argument("--runtime", choices=tuple(RUNTIMES),
                       default=DEFAULT_RUNTIME)
    start.add_argument("--model")
    start.add_argument("--effort", choices=EFFORTS)
    start.add_argument("--max-turns", type=positive_turns)
    wait = commands.add_parser("wait", help="wait for a launch (0 done, 1 failed, 2 timeout)")
    wait.add_argument("id")
    wait.add_argument("--timeout", type=bounded_timeout, default=DEFAULT_TIMEOUT)
    commands.add_parser("status", help="print a launch's record and status").add_argument("id")
    commands.add_parser("stop", help="end a launch's own processes").add_argument("id")
    supervise = commands.add_parser("supervise", help=argparse.SUPPRESS)
    supervise.add_argument("id")
    supervise.add_argument("--common", required=True)
    return top


def main(argv=None, env=None):
    env = dict(os.environ if env is None else env)
    try:
        args = parser().parse_args(argv)
        if args.command == "start":
            return command_start(args, env)
        if args.command == "supervise":
            return command_supervise(args, env)
        if args.command == "wait":
            return command_wait(args)
        if args.command == "status":
            return command_status(args)
        return command_stop(args)
    except LaunchError as error:
        print(f"agent_launch: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
