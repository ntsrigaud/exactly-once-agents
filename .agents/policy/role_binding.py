"""Bind a launched role for a runtime hook process (template ADR 0063, 0065)."""
import json
import os
import subprocess
from pathlib import Path

import policy  # noqa: E402
import session_guard  # noqa: E402
from session_guard import ancestors  # noqa: E402

ROLE_VARIABLES = ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")
_AGY_TEMPLATE_SHELL = ('root="$(git rev-parse --show-toplevel)" && '
                       'python3 "$root/.agents/policy/adapter_agy.py"')
_AGY_ANCHORED_SHELL = ('python3 "${AGENTS_HOOK_ROOT:-$(git rev-parse --show-toplevel)}/'
                       '.agents/policy/adapter_agy.py"')


def adapter_under_hook_root(adapter_path):
    """True when `adapter_path` lies under the hook root named in the environment."""
    root = os.environ.get("AGENTS_HOOK_ROOT")
    if not root:
        return True
    try:
        return Path(adapter_path).resolve().is_relative_to(Path(root).resolve())
    except (OSError, ValueError):
        return False


def _git_common_dir(checkout):
    if not checkout:
        return None
    common = subprocess.run(
        ["git", "-C", checkout, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, check=False, timeout=5)
    if common.returncode != 0:
        return None
    return Path(common.stdout.strip())


def _launch_record(common, launch_id, role):
    path = common / policy.LAUNCH_RECORD
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if entry.get("id") == launch_id and entry.get("role") == role:
            return entry
    return None


def _pid_alive(pid):
    """Whether the launcher `pid` runs, read through the shared reader with or without /proc
    (process_liveness.py, #1217): True, False, or None when the host cannot tell, which binds
    nothing. The reader is imported only for a launch to bind, so a policy copy that lacks it
    still loads this module, and a launch there fails closed."""
    import process_liveness
    return process_liveness.running(pid, session_guard.PROC)


def launch_markers():
    """True when the environment names a launched role: AGENT_ROLE or AGENT_LAUNCH_ID is set
    (scripts/agent_launch.py sets both). AGENTS_HOOK_ROOT alone claims no role."""
    return bool(os.environ.get("AGENT_ROLE") or os.environ.get("AGENT_LAUNCH_ID"))


def bind_role(checkout, adapter_path):
    """(role, failure) for the hook process: (role, None) when every binding check passes,
    (None, None) when no launch marker is set, and (None, reason) when a marker is set but the
    checks fail (#1385). adapter_grok.py denies on that reason; bound_role drops it."""
    role = os.environ.get("AGENT_ROLE")
    launch_id = os.environ.get("AGENT_LAUNCH_ID")
    if not role and not launch_id:
        return None, None
    if not role or not launch_id:
        return None, "AGENT_ROLE and AGENT_LAUNCH_ID must both be set"
    if not adapter_under_hook_root(adapter_path):
        return None, (f"the adapter {adapter_path} does not lie under AGENTS_HOOK_ROOT "
                      f"{os.environ.get('AGENTS_HOOK_ROOT')}")
    common = _git_common_dir(checkout)
    if common is None:
        return None, f"{checkout} is not in a git checkout that can hold a launch record"
    record = _launch_record(common, launch_id, role)
    if not isinstance(record, dict):
        return None, f"no launch record binds launch {launch_id} to role {role}"
    launcher = record.get("launcher_pid")
    answer = _pid_alive(launcher) if isinstance(launcher, int) else False
    if answer is None:
        return None, (f"whether the launcher pid {launcher} of launch {launch_id} runs cannot "
                      f"be told on this host (ps could not answer)")
    if not answer:
        return None, f"the launcher pid {launcher!r} of launch {launch_id} is not alive"
    if launcher not in ancestors(os.getpid()):
        return None, (f"the launcher pid {launcher} of launch {launch_id} is not an ancestor "
                      f"of the hook process (another process tree or a shared daemon)")
    return role, None


def bound_role(checkout, adapter_path):
    """The launched role when binding checks pass, else None for the main session."""
    return bind_role(checkout, adapter_path)[0]


def migrate_agy_hooks(project_hooks, template_hooks):
    """Rewrite only the template's own hook commands in `project_hooks`; idempotent."""
    if not isinstance(project_hooks, dict) or not isinstance(template_hooks, dict):
        raise TypeError("hook files must be JSON objects")
    project_hooks = json.loads(json.dumps(project_hooks))
    changed = False
    template_policy = template_hooks.get("command-policy") or {}
    project_policy = project_hooks.setdefault("command-policy", {})
    if not isinstance(project_policy, dict):
        raise TypeError("command-policy must be a JSON object")
    for key in ("enabled",):
        if key in template_policy:
            project_policy.setdefault(key, template_policy[key])
    template_entries = template_policy.get("PreToolUse") or []
    project_entries = project_policy.setdefault("PreToolUse", [])
    if not isinstance(project_entries, list):
        raise TypeError("PreToolUse must be a list")
    for template_entry in template_entries:
        if not isinstance(template_entry, dict):
            continue
        template_cmd = (template_entry.get("hooks") or [{}])[0].get("command")
        if template_cmd != _AGY_ANCHORED_SHELL:
            continue
        for entry in project_entries:
            if not isinstance(entry, dict):
                continue
            for hook in entry.get("hooks") or []:
                if not isinstance(hook, dict):
                    continue
                command = hook.get("command")
                if command in (_AGY_TEMPLATE_SHELL, _AGY_ANCHORED_SHELL):
                    if command != _AGY_ANCHORED_SHELL:
                        hook["command"] = _AGY_ANCHORED_SHELL
                        changed = True
        template_present = any(
            isinstance(entry, dict) and isinstance(hook, dict)
            and hook.get("command") == _AGY_ANCHORED_SHELL
            for entry in project_entries for hook in (entry.get("hooks") or []))
        if not template_present:
            project_entries.append(json.loads(json.dumps(template_entry)))
            changed = True
    return project_hooks, changed