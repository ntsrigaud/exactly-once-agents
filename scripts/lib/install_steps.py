"""The Python steps of scripts/install.sh, run one phase per interpreter (#1616).

install.sh used to start `python3 -I -` with a heredoc for each step, 18 to 25 starts a run.
It now starts this module once per phase, and each phase runs its steps in the order install.sh
ran them:

    gather    after the options: the target's real path, the migrations table, the project's
              stored answers, its runtimes, and its new settings
    validate  after the prompts: the answers to new settings, the sync schedule and branch,
              protected_paths, local edits, retired files, project tests, the notices, and the
              skills before an update
    files     after the copies: Grok hooks, .gitignore, the sync workflow, the manifest, and
              .claude/settings.json
    finish    after scripts/sync-claude-skills.sh: retired files, the config, its check, the
              delivery mode, ignored shipped files, and the skills an update changed

    python3 -I scripts/lib/install_steps.py <phase> <name>=<value>... [-- <answer>...]

A phase prints shell assignments for install.sh to eval: `OUT_<step>` (the step's stdout, as
`$(...)` captured it: trailing newlines removed, unless the step printed straight to the
terminal) and `ERR_<step>` (its stderr) for each step it ran. A step that stops the run, by
sys.exit or an error, ends the phase: no later step runs, and `FAILED_STEP` and `FAILED_CODE`
name it. install.sh replays each step where it used to run it, so its output, its messages, the
order of the checks, and the exit status stay as they were. The steps before Step 3 write
nothing, so a check install.sh makes between them still stops the run before any write.

Three steps stay in install.sh as Python text, because tests read them there, and run from it:
the helpers every migrations step shares (INSTALL_PY_HELPERS, #396), the .gitignore block
(INSTALL_PY_GITIGNORE), and the config writer (INSTALL_PY_CONFIG). Each phase runs the helpers
first, as each heredoc did.

Standard library only; install.sh checks for Python 3.11 or later before it starts a phase.
"""
import ast
import contextlib
import glob
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import traceback
import importlib.util


class Stopped(Exception):
    """A step stopped the run: the phase runs no later step."""


def exit_status(code, err):
    """The exit status the interpreter gives SystemExit(code), writing its message to `err`."""
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    print(code, file=err)
    return 1


class Phase:
    """The steps of one phase and the assignments that report them to install.sh."""

    def __init__(self):
        self.lines = []

    def assign(self, name, value):
        self.lines.append(f"{name}={shlex.quote(value)}")

    def step(self, name, func, *args, captured=True, stops=True):
        """Runs func(*args) as install.sh ran the step `name`; returns (stdout, result).

        `captured`: install.sh read the step's stdout through `$(...)`, which drops trailing
        newlines. `stops`: a failure stops the run (False: install.sh carried on after it)."""
        out, err = io.StringIO(), io.StringIO()
        result, status = None, 0
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                result = func(*args)
        except SystemExit as stop:
            status = exit_status(stop.code, err)
        except Exception:
            err.write(traceback.format_exc())
            status = 1
        text = out.getvalue().rstrip("\n") if captured else out.getvalue()
        self.assign(f"OUT_{name}", text)
        self.assign(f"ERR_{name}", err.getvalue())
        if status and stops:
            self.assign("FAILED_STEP", name)
            self.assign("FAILED_CODE", str(status))
            raise Stopped
        return text, result


def run_source(variable, *args):
    """Runs the Python text install.sh keeps in `variable`, with `args` as its sys.argv[1:], as
    `python3 -I - <args> << 'PY'` ran it."""
    argv = sys.argv
    sys.argv = ["-", *args]
    try:
        exec(compile(os.environ[variable], f"<{variable}>", "exec"), {"__name__": "__main__"})
    finally:
        sys.argv = argv


# ─── gather ──────────────────────────────────────────────────────────────────

def real_path(path):
    """Resolve the target without creating it: nothing is written before validation passes."""
    print(os.path.realpath(path))


def existing_fields(config_path, helper):
    """Step 1: the project's stored answers, as shell assignments; returns them by name.

    Invalid JSON, or a template merge helper (or its scripts/lib/) that fails to import, aborts
    the install instead of silently discarding the project's settings."""
    c = json.load(open(config_path, encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("agent_merge", helper)
    merge_helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(merge_helper)

    def clean(v):
        if v is None:
            return ""
        if isinstance(v, bool):
            return "y" if v else "n"
        v = str(v)
        return "" if v.startswith("{{") and v.endswith("}}") else v
    fields = {
        "EXISTING_VERSION": c.get("template_version") or "unversioned",
        "EXISTING_PROJECT_NAME": c.get("project_name"),
        "EXISTING_PREFIX": c.get("project_prefix"),
        "EXISTING_REPO": c.get("github_repo"),
        "EXISTING_PROJECT_BOARD": c.get("github_project_name"),
        "EXISTING_TEST_CMD": c.get("test_command"),
        "EXISTING_COVERAGE_CMD": c.get("coverage_command"),
        "EXISTING_THRESHOLD": c.get("coverage_threshold"),
        "EXISTING_LINT_CMD": c.get("lint_command"),
        "EXISTING_INT_TEST_CMD": c.get("integration_test_command"),
        "EXISTING_VRAM": c.get("vram_limit_gib"),
        "EXISTING_STOP_GATE": c.get("stop_gate"),
        "EXISTING_PROJECT_NUMBER": c.get("github_project_number"),
        "EXISTING_DELIVERY_MODE": c.get("delivery_mode"),
        # As JSON, so a null or a non-string value is not mistaken for an absent key (#226).
        "EXISTING_RULESETS": json.dumps(c["rulesets"]) if "rulesets" in c else None,
        # sprint_changelog_pr (template ADR 0011): empty when absent or a boolean.
        "EXISTING_CHANGELOG_PR_BAD": None if isinstance(c.get("sprint_changelog_pr", True), bool)
                                     else json.dumps(c["sprint_changelog_pr"]),
        # reviewer_local_gates (template ADR 0050): empty when absent or a boolean.
        "EXISTING_LOCAL_GATES_BAD": None if isinstance(c.get("reviewer_local_gates", True), bool)
                                    else json.dumps(c["reviewer_local_gates"]),
        # protected_paths (#229, #370, #378): the merge helper's own predicate, imported, so
        # both refuse the same values and entries; the message when refused, else empty.
        "EXISTING_PROTECTED_PATHS_BAD": merge_helper.protected_paths_problem(
            c.get("protected_paths")),
    }
    # A command the project set to `none` is stored as "". Read it back as `none`, not as
    # unset, so updates keep it (and do not mistake an empty test command for a new project);
    # `is_none` turns it back into "" before the config is written.
    DELIBERATELY_EMPTY = {"EXISTING_TEST_CMD", "EXISTING_COVERAGE_CMD", "EXISTING_LINT_CMD"}
    texts = {}
    for key, value in fields.items():
        text = "none" if key in DELIBERATELY_EMPTY and value == "" else clean(value)
        texts[key] = text
        print(f"{key}={shlex.quote(text)}")
    return texts


def runtime_fields(config_path, target):
    """runtimes (#745): the runtimes the project uses, from RUNTIME_TABLE; absent, every
    runtime. An unknown name, an empty list, or any other value stops install, update and dry
    run here."""
    rows = [line.split() for line in os.environ["RUNTIME_TABLE"].splitlines() if line.strip()]
    names = list(dict.fromkeys(row[0] for row in rows))
    config = json.load(open(config_path, encoding="utf-8")) if os.path.isfile(config_path) else {}
    listed = names
    if "runtimes" in config:
        value = config["runtimes"]
        if (not isinstance(value, list) or not value
                or not all(isinstance(name, str) and name in names for name in value)):
            sys.exit(f"Error: runtimes in .agents/config.json must be a non-empty list of runtime "
                     f"names ({', '.join(names)}), not {json.dumps(value)}; no files were changed.")
        listed = [name for name in names if name in value]
    present = [path for runtime, kind, path in rows if runtime not in listed and kind == "project"
               and os.path.lexists(os.path.join(target, path))]
    print(f"LISTED_RUNTIMES={shlex.quote(' '.join(listed))}")
    print(f"UNLISTED_PRESENT={shlex.quote(', '.join(present))}")


def new_settings(table_path, config_path, installed, with_sync, template_version):
    """New settings (#295): the config keys in scripts/install_migrations.json that the
    project's config lacks and that were added after its template_version."""
    table = load_migrations(table_path)
    config = json.load(open(config_path, encoding="utf-8"))

    # An unknown version (None) may lack any key (#396).
    since = project_version(installed, template_version, table["renumbered_versions"])
    fields = {"NEW_KEYS": [], "NEW_DEFAULTS": [], "NEW_HINTS": [], "NEW_ASK": [], "NEW_NOTES": []}
    for entry in table["migrations"]:
        if entry["key"] in config or (since is not None and version(entry["version"]) <= since):
            continue
        if entry.get("requires") == "project-sync" and with_sync != "true":
            continue
        fields["NEW_KEYS"].append(entry["key"])
        fields["NEW_DEFAULTS"].append(json.dumps(entry["default"]))
        # A choice prompt lists its values; any other prompt shows the default (#419).
        fields["NEW_HINTS"].append(
            f"[{'/'.join(entry['choices'])}] (default {entry['default']})"
            if entry.get("type") == "choice" else f"[{json.dumps(entry['default'])}]")
        fields["NEW_ASK"].append("n" if entry.get("ask") is False else "y")
        fields["NEW_NOTES"].append(f"{entry['behaviour']} (v{entry['version']}, {entry['ref']})")
    for name, values in fields.items():
        print(f"{name}=(" + " ".join(shlex.quote(v) for v in values) + ")")
    print(f"NEW_COUNT={len(fields['NEW_KEYS'])}")


def gather(phase, ctx, answers):
    template = ctx["template"]
    target = phase.step("realpath", real_path, ctx["target"])[0]
    migrations = f"{template}/scripts/install_migrations.json"
    # install.sh refuses the template itself as the target, and an update from a copy without
    # the migrations table, before it reads anything else (#347, #358): so does this phase,
    # which would otherwise import the template's merge helper into it.
    if target == template or (ctx["update"] == "true" and not os.path.isfile(migrations)):
        return
    phase.step("migrations", load_migrations, migrations)
    config_path = f"{target}/.agents/config.json"
    fields = None
    if os.path.isfile(config_path):
        fields = phase.step("existing", existing_fields, config_path,
                            f"{template}/scripts/agent_merge.py")[1]
    phase.step("runtimes", runtime_fields, config_path, target)
    if fields is not None:
        # An installed component is refreshed on every update (install.sh, before Step 1).
        with_sync = (ctx["with_sync"] == "true"
                     or os.path.isfile(f"{target}/.github/workflows/project-sync.yml"))
        phase.step("new_settings", new_settings, migrations, config_path,
                   fields["EXISTING_VERSION"], "true" if with_sync else "false",
                   ctx["template_version"])


# ─── validate ────────────────────────────────────────────────────────────────

EXPECTED = {
    "bool": "true or false (y/n)",
    "int": "a whole number of 0 or more",
    "int-or-null": "a positive whole number or null",
    "string-list": 'a JSON list of strings, such as ["a", "b"]',
    "cron-or-false": "a five-field cron string or false",
    "fractions-or-false": "false or a JSON list of numbers between 0 and 1, such as [0.5, 0.9]",
    "name-or-null": "null or a one-line name without extra spaces or \u2014, such as Paddock",
    "branch": "a branch name without spaces, quotes, or glob characters, such as dev or main",
    "branch-or-null": "a branch name without spaces, quotes, or glob characters, such as main, or null",
}


def valid(kind, value):
    number = isinstance(value, int) and not isinstance(value, bool)
    strings = isinstance(value, list) and all(isinstance(v, str) for v in value)
    return {
        "bool": isinstance(value, bool),
        "int": number and value >= 0,
        "int-or-null": value is None or (number and value > 0),
        "string-list": strings,
        "cron-or-false": value is False or isinstance(value, str),
        # Turn-budget fractions (#952): each strictly between 0 and 1, as turn_budget.py reads.
        "fractions-or-false": value is False or (
            isinstance(value, list) and value != [] and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 1
                for v in value)),
        # A name (#465): one line, no space at either end or doubled, no long dash.
        "name-or-null": value is None or (
            isinstance(value, str) and value.strip() == value != ""
            and "  " not in value and not any(ch in value for ch in "\n\r\u2014")),
        "branch": isinstance(value, str) and re.fullmatch(BRANCH_NAME, value) is not None,
        "branch-or-null": value is None or (
            isinstance(value, str) and re.fullmatch(BRANCH_NAME, value) is not None),
    }[kind]


def migrated_answers(table_path, pairs):
    """The answers to the new settings, as JSON; a refused one prints its message and stops."""
    entries = {e["key"]: e for e in json.load(open(table_path, encoding="utf-8"))["migrations"]}
    answers = {}
    for key, text in zip(pairs[::2], pairs[1::2]):
        kind = entries[key]["type"]
        if kind == "choice":
            # A choice (#419): one of the listed strings, quoted as JSON or not.
            choices = entries[key]["choices"]
            try:
                value = json.loads(text)
            except ValueError:
                value = text.strip()
            if value not in choices:
                print(f"{key} must be one of {', '.join(choices)}, got '{text}'")
                sys.exit(1)
            answers[key] = value
            continue
        word = text.strip().lower()
        if kind == "bool" and word in ("y", "yes", "n", "no"):
            value = word in ("y", "yes")
        else:
            try:
                value = json.loads(text)
            except ValueError:
                value = text.strip()
        if not valid(kind, value):
            print(f"{key} must be {EXPECTED[kind]}, got '{text}'")
            sys.exit(1)
        answers[key] = value
    print(json.dumps(answers))


def sync_schedule(config_path, migrated):
    """The board sync's schedule (#230): a five-field cron string, or false for none; absent
    means hourly. A new setting answered above counts as configured."""
    config = json.load(open(config_path, encoding="utf-8")) if os.path.exists(config_path) else {}
    config.update(json.loads(migrated))
    value = config.get("project_sync_schedule", "17 * * * *")
    field = r"[0-9A-Za-z*,/-]+"
    if value is False:
        print("false")
    elif isinstance(value, str) and re.fullmatch(rf"{field}( +{field}){{4}}", value):
        print(value)
    else:
        print(json.dumps(value))
        sys.exit(1)


def sync_branch(config_path, migrated):
    """The branch sprint PRs merge into (#551); absent (or null, or empty) means dev."""
    config = json.load(open(config_path, encoding="utf-8")) if os.path.exists(config_path) else {}
    config.update(json.loads(migrated))
    value = config.get("integration_branch")
    if value in (None, ""):
        value = "dev"
    if isinstance(value, str) and re.fullmatch(BRANCH_NAME, value):
        print(value)
    else:
        print(json.dumps(value))
        sys.exit(1)


def protected_paths(config_path, helper, template_config, migrations, installed,
                    template_version):
    """The protected_paths outcome (#229, #332) and its report, as shell assignments."""
    config = json.load(open(config_path, encoding="utf-8"))
    report = []

    # Required protected paths (#229): the merge helper's REQUIRED_PROTECTED_PATHS is the one
    # list. Its DEFAULT_PROTECTED_PATHS, the fallback for a config without the key, also holds
    # the entries below that the #332 step adds only to an earlier default list (#343).
    # Install and update add each missing entry after the project's own, and say so; an entry
    # that differs only by a trailing slash or a leading ./ takes the required spelling in place.
    def helper_literal(name, shape, wanted):
        try:
            body = ast.parse(open(helper, encoding="utf-8").read()).body
        except (OSError, SyntaxError, ValueError) as error:
            stop(f"could not read {helper} ({error})")
        for node in body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and getattr(node.targets[0], "id", None) == name):
                try:
                    value = ast.literal_eval(node.value)
                except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                    stop(f"{name} in {helper} is not a literal")
                if not shape(value):
                    stop(f"{name} in {helper} is not {wanted}")
                return value
        stop(f"{name} not found in {helper}")

    # An empty list would require nothing, so the merge gate would protect nothing (#396).
    def required_protected_paths():
        return list(helper_literal("REQUIRED_PROTECTED_PATHS",
                                   lambda value: paths(value) and value,
                                   "a non-empty tuple or list of non-empty strings"))

    # Read before any list is changed, so a bad value stops the run whatever the project's list.
    required = required_protected_paths()
    earlier_lists = helper_literal(
        "EARLIER_DEFAULT_PROTECTED_PATHS",
        lambda value: isinstance(value, (list, tuple)) and all(paths(each) for each in value),
        "a tuple or list of tuples or lists of non-empty strings")
    defaults = json.load(open(template_config, encoding="utf-8")).get("protected_paths")
    if not isinstance(defaults, list) or not paths(defaults):
        stop(f"protected_paths in {template_config} is not a list of non-empty strings")
    # The release that added each default entry beyond the required ones (#383).
    table = load_migrations(migrations)
    rows = table["default_protected_paths"]

    def path_key(entry):
        entry = entry.strip()
        while entry.startswith("./"):
            entry = entry[2:]
        return entry.rstrip("/")

    # Step 2 stopped on a value that is not a list of paths; absent or null starts empty.
    protected = config.get("protected_paths")
    if protected is None:
        protected = []
    for entry in required:
        found = [i for i, own in enumerate(protected) if path_key(own) == path_key(entry)]
        if not found:
            protected.append(entry)
            report.append(f"protected_paths: added required {entry}")
        elif entry not in [protected[i] for i in found]:
            report.append(f"protected_paths: {protected[found[0]]} is now {entry}")
            protected[found[0]] = entry
    # Default protected paths (#332): the template config's list. A list equal, in any order,
    # to an earlier template default (the helper's EARLIER_DEFAULT_PROTECTED_PATHS, read after
    # the #229 step) is one the project never changed: it gains the missing default entries
    # after its own. Both sides are compared without the required entries (#769): the #229 step
    # adds a newly required entry first, and an earlier default never held it.
    # Any other list (an entry of the project's own, or a default entry left out) is kept as it
    # is, and the installer names the default entries it lacks (template ADR 0028) that a release
    # newer than the project's template_version added: the update to that version named the
    # older ones, so an entry the project left out on purpose is not named again (#383). An
    # unknown version, or an entry without a release in the table, names every missing entry.
    required_keys = {path_key(entry) for entry in required}
    earlier_defaults = [{path_key(entry) for entry in earlier} - required_keys
                        for earlier in earlier_lists]
    missing = [entry for entry in defaults
               if path_key(entry) not in {path_key(own) for own in protected}]

    # The same reading of the project's version as for the new settings above (#396).
    since = project_version(installed, template_version, table["renumbered_versions"])
    added_in = {path_key(entry): version(row["version"]) for row in rows for entry in row["paths"]}
    if missing and {path_key(entry) for entry in protected} - required_keys in earlier_defaults:
        for entry in missing:
            protected.append(entry)
            report.append(f"protected_paths: added default {entry}")
    elif missing:
        newer = [entry for entry in missing
                 if since is None or added_in.get(path_key(entry)) is None
                 or added_in[path_key(entry)] > since]
        if newer:
            report.append("protected_paths: kept the project's list; the template default also "
                          f"protects {', '.join(newer)}: add them to protected_paths so that "
                          "only the maintainer merges changes to them")
    print(f"PROTECTED_PATHS_JSON={shlex.quote(json.dumps(protected))}")
    print(f"PROTECTED_PATHS_REPORT={shlex.quote(chr(10).join(report))}")


def local_edits(target, manifest_rel, schedule, branch, grok_rule):
    """Step 2b (#295): the template files edited since the last install, as shell assignments.
    A file whose SHA-256 differs from the one .agents/template-manifest.json recorded when it
    was installed was edited in the project; one that already equals what this version writes
    is not reported: nothing would be lost."""
    manifest_path = os.path.join(target, manifest_rel)
    if not os.path.isfile(manifest_path):
        print("MANIFEST_FOUND=n MANIFEST_VERSION='' EDITED_FILES=() EDITED_COUNT=0")
        print("GROK_RULE_RECORDED=n")
        sys.exit(0)
    try:
        manifest = json.load(open(manifest_path, encoding="utf-8"))
        recorded = manifest["files"]
    except (ValueError, KeyError, TypeError) as error:
        sys.exit(f"Error: {manifest_rel} is not a template manifest ({error}); delete it to "
                 f"update without the local-edit check; no files were changed.")

    def digest(data):
        return hashlib.sha256(data).hexdigest()

    def new_content(source, kind):
        data = open(source, "rb").read()
        if kind != "schedule":
            return data
        # As Step 3 writes the sync workflow (#230, #551).
        return sync_workflow(data.decode("utf-8"), schedule, branch).encode("utf-8")

    edited = []
    for line in os.environ["PLANNED_FILES"].splitlines():
        rel, source, kind = line.split("\t")
        path = os.path.join(target, rel)
        if rel not in recorded or not os.path.isfile(path):
            continue
        current = digest(open(path, "rb").read())
        if current != recorded[rel] and current != digest(new_content(source, kind)):
            edited.append(rel)
    print(f"MANIFEST_FOUND=y MANIFEST_VERSION={shlex.quote(str(manifest.get('template_version')))}")
    print("EDITED_FILES=(" + " ".join(shlex.quote(rel) for rel in edited) + ")")
    print(f"EDITED_COUNT={len(edited)}")
    print(f"GROK_RULE_RECORDED={'y' if grok_rule in recorded else 'n'}")


def retired_files(mode, migrations, target, manifest_rel, plan=""):
    """Files the template no longer ships or writes (#1391). `plan` reads the project before
    Step 3 rewrites the manifest and prints one `<action>\\t<kind>\\t<path>` line per file;
    `apply` takes those lines in `plan`, deletes, and prints removed lines (install.sh,
    retired_messages, names each action)."""
    def linked(rel):
        prefix = target
        for part in rel.rstrip("/").split("/"):
            prefix = os.path.join(prefix, part)
            if os.path.islink(prefix):
                return True
        return False

    if mode == "apply":
        for line in plan.splitlines():
            action, kind, rel = line.split("\t")
            path = os.path.join(target, rel)
            if action == "remove":
                if not linked(rel) and os.path.isfile(path):
                    os.remove(path)
                    print(f"removed\t{kind}\t{rel}")
            elif action == "rmdir":
                if not linked(rel) and os.path.isdir(path) and not os.listdir(path):
                    os.rmdir(path)
            else:
                print(line)
        sys.exit(0)

    table = load_migrations(migrations)

    def digest(rel, as_json=False):
        try:
            with open(os.path.join(target, rel), "rb") as f:
                data = f.read()
            if as_json:
                data = json.dumps(json.loads(data), sort_keys=True, separators=(",", ":")).encode()
        except (OSError, ValueError):
            return None
        return hashlib.sha256(data).hexdigest()

    def state(rel):
        """file: a regular file reached through no link; link: a link on its path; else None."""
        if not os.path.lexists(os.path.join(target, rel)):
            return None
        if linked(rel):
            return "link"
        return "file" if os.path.isfile(os.path.join(target, rel)) else None

    def rmdir(rel):
        if os.path.isdir(os.path.join(target, rel)) and not linked(rel):
            print(f"rmdir\t-\t{rel}")

    recorded = {}
    if os.path.isfile(os.path.join(target, manifest_rel)):
        with open(os.path.join(target, manifest_rel), encoding="utf-8") as f:
            recorded = json.load(f)["files"]
    for row in table.get("retired_files", []):
        for rel in row["paths"]:
            files, folders = [rel], []
            if rel.endswith("/"):
                files, base = [], rel.rstrip("/")
                if linked(base) and os.path.lexists(os.path.join(target, base)):
                    print(f"link\t-\t{rel}")
                elif os.path.isdir(os.path.join(target, base)):
                    for folder, subfolders, names in os.walk(os.path.join(target, base)):
                        subfolders.sort()
                        folders.append(os.path.relpath(folder, target))
                        files += [f"{folders[-1]}/{name}" for name in sorted(names)]
            for file in files:
                if state(file) == "link":
                    print(f"link\t-\t{file}")
                elif state(file) == "file":
                    if file not in recorded:
                        print(f"keep\tunrecorded\t{file}")
                    elif digest(file) == recorded[file]:
                        print(f"remove\tretired\t{file}")
                    else:
                        print(f"keep\tchanged\t{file}")
            for folder in sorted(folders, key=lambda name: name.count("/"), reverse=True):
                rmdir(folder)
    removal = table.get("cursor_removal", {"files": [], "directories": []})
    listed = {entry["path"] for entry in removal["files"]}
    for entry in removal["files"]:
        rel = entry["path"]
        if state(rel) == "link":
            print(f"link\t-\t{rel}")
        elif state(rel) == "file":
            shipped = digest(rel, entry.get("json", False)) in entry["sha256"]
            print(f"remove\tcursor\t{rel}" if shipped else f"keep\t{entry['reads']}\t{rel}")
    for entry in removal["directories"]:
        rel = entry["path"]
        if "reads" in entry and os.path.isdir(os.path.join(target, rel)) and not linked(rel):
            for name in sorted(os.listdir(os.path.join(target, rel))):
                if f"{rel}/{name}" not in listed and state(f"{rel}/{name}") == "file":
                    print(f"keep\t{entry['reads']}\t{rel}/{name}")
        rmdir(rel)


def test_references(template, target):
    """Project test modules that import or patch a template test by name (#297): an update
    that renames the template test breaks them, so the maintainer checks them after updating."""
    tests = ".agents/policy/tests"
    shipped = {line.split("\t")[0] for line in os.environ["PLANNED_FILES"].splitlines()}
    # A template test an earlier version shipped (and this one no longer does) is not the
    # project's.
    manifest = os.path.join(target, ".agents", "template-manifest.json")
    if os.path.isfile(manifest):
        shipped.update(json.load(open(manifest, encoding="utf-8"))["files"])
    own = [path for path in sorted(glob.glob(os.path.join(target, tests, "*.py")))
           if os.path.relpath(path, target) not in shipped]
    if not own:
        # Parsing every template test costs about 0.3 s: only a project test needs the names.
        return
    names = set()
    for path in glob.glob(os.path.join(template, tests, "*.py")):
        stem = os.path.splitext(os.path.basename(path))[0]
        if stem.startswith("test_"):
            names.add(stem)
        tree = ast.parse(open(path, encoding="utf-8").read())
        names.update(node.name for node in tree.body if isinstance(node, ast.ClassDef))
    for path in own:
        rel = os.path.relpath(path, target)
        text = open(path, encoding="utf-8", errors="replace").read()
        used = sorted(n for n in names if re.search(rf"\b{re.escape(n)}\b", text))
        if used:
            print(f"  {rel} ({', '.join(used)})")


def retired_pattern_notice(config_path):
    """The retired release_tag_pattern (#456, template ADR 0041): the notice Step 4 prints."""
    pattern = json.load(open(config_path, encoding="utf-8")).get("release_tag_pattern")
    if pattern == "release-dash":
        print("Notice: release_tag_pattern removed: release tags now carry the milestone title,"
              " M<nn> — <Description> (vX.Y.Z), in place of Release vX.Y.Z — <description>"
              " (template ADR 0041); existing tags keep their messages.")
    elif pattern is not None:
        print("Notice: release_tag_pattern removed: the milestone title, M<nn> — <Description>"
              " (vX.Y.Z), is the one release tag message (template ADR 0041).")


def retired_runner_notice(config_path, github_repo):
    """The retired ci_runs_on (#466, template ADR 0044): the Quality Gate's runner is the
    repository variable CI_RUNS_ON, so the notice names the gh command that keeps the
    project's runner."""
    config = json.load(open(config_path, encoding="utf-8"))
    # Without a configured repository, a placeholder the maintainer replaces.
    repo = shlex.quote(github_repo.strip()) if github_repo.strip() else "<owner/repo>"
    if "ci_runs_on" in config:
        runner = config["ci_runs_on"]
        if runner in (None, "", "ubuntu-latest"):
            print("Warning: ci_runs_on removed: the Quality Gate runs on the repository variable"
                  " CI_RUNS_ON, else ubuntu-latest, as before (template ADR 0044); no variable"
                  " is needed.")
        else:
            spec = json.dumps(runner)
            print("Warning: ci_runs_on removed: the Quality Gate runs on the repository variable"
                  f" CI_RUNS_ON, else ubuntu-latest (template ADR 0044). To keep {spec}, run:")
            print(f"  gh variable set CI_RUNS_ON --repo {repo} --body {shlex.quote(spec)}")


def model_routing_notice(config_path, template_config):
    """The model map and unit tiers (#1357): an update never changes a project's model_routing,
    so it offers what the template's block holds now."""
    own = json.load(open(config_path, encoding="utf-8")).get("model_routing")
    template = json.load(open(template_config, encoding="utf-8")).get("model_routing") or {}
    # The unit tiers the template shipped before it moved them to its current ones (#1357).
    EARLIER_TIERS = {"integrate": "balanced", "rereview": "balanced"}
    if isinstance(own, dict):
        models = template.get("models")
        if own.get("enabled") is True and "models" not in own and isinstance(models, dict):
            print("Notice: model_routing.models is missing: with routing on, the router prints"
                  " model: unmapped and a launched role needs --model (#1357). The template's"
                  " map:")
            for line in json.dumps(models, indent=2).splitlines():
                print(f"  {line}")
            code = ('import json,sys; p=".agents/config.json"; c=json.load(open(p));'
                    ' c["model_routing"]["models"]=json.loads(sys.argv[1]);'
                    ' f=open(p,"w"); json.dump(c,f,indent=2); f.write("\\n")')
            print("Put your own model ids in it, or add it as it is from the project root:")
            print(f"  python3 -I -c {shlex.quote(code)} {shlex.quote(json.dumps(models))}")
        units = own.get("units") if isinstance(own.get("units"), dict) else {}
        shipped = template.get("units") if isinstance(template.get("units"), dict) else {}
        for unit, earlier in EARLIER_TIERS.items():
            mine = units.get(unit)
            new = shipped.get(unit, {}).get("tier") if isinstance(shipped.get(unit), dict) else None
            if isinstance(mine, dict) and mine.get("tier") == earlier and new not in (None, earlier):
                print(f"Notice: model_routing.units.{unit} keeps tier {earlier}, the earlier"
                      f" template default; the template default is now {new} (#1357). The"
                      " update changes no value: set it in .agents/config.json to follow.")


def skill_changes(root, before=None):
    """The skills an update changes (#704): without `before`, one "<skill> <digest>" line per
    skill under `root`, over each file's path and content; given those lines from before the
    update, the name of each skill added, modified, or removed since, one per line."""
    now = {}
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            skill = os.path.join(root, name)
            if not os.path.isdir(skill):
                continue
            digest = hashlib.sha256()
            found = sorted(os.path.join(folder, file)
                           for folder, _, files in os.walk(skill) for file in files)
            for path in found:
                with open(path, "rb") as f:
                    content = f.read()
                digest.update(os.path.relpath(path, skill).encode() + b"\0")
                digest.update(hashlib.sha256(content).digest())
            now[name] = digest.hexdigest()
    if before is None:
        for name, digest in now.items():
            print(name, digest)
        return
    earlier = dict(line.rsplit(" ", 1) for line in before.splitlines() if line)
    for name in sorted(set(earlier) | set(now)):
        if earlier.get(name) != now.get(name):
            print(name)


def validate(phase, ctx, answers):
    template, target = ctx["template"], ctx["target"]
    migrations = f"{template}/scripts/install_migrations.json"
    config_path = f"{target}/.agents/config.json"
    migrated = "{}"
    if ctx["new_settings"] == "y":
        migrated = phase.step("migrated", migrated_answers, migrations, answers)[0]
    schedule = phase.step("schedule", sync_schedule, config_path, migrated)[0]
    branch = phase.step("branch", sync_branch, config_path, migrated)[0]
    phase.step("protected", protected_paths, ctx["protected_source"],
               f"{template}/scripts/agent_merge.py", f"{template}/.agents/config.json",
               migrations, ctx["existing_version"], ctx["template_version"])
    phase.step("local_edits", local_edits, target, ctx["manifest_rel"], schedule, branch,
               ctx["grok_rule"])
    phase.step("retired_plan", retired_files, "plan", migrations, target, ctx["manifest_rel"])
    phase.step("test_refs", test_references, template, target)
    if os.path.isfile(config_path):
        phase.step("pattern_notice", retired_pattern_notice, config_path)
        phase.step("runner_notice", retired_runner_notice, config_path, ctx["github_repo"])
        phase.step("routing_notice", model_routing_notice, config_path,
                   f"{template}/.agents/config.json")
    if ctx["skills"] == "y":
        phase.step("skills_before", skill_changes, f"{target}/.agents/skills")


# ─── files ───────────────────────────────────────────────────────────────────

def grok_hooks(template_path, project_path):
    """The project's .grok/hooks/policy.json gets each template hook entry it lacks (#1213),
    and an entry the template changed is brought to its form when it equals an earlier form
    exactly (#1379); prints one line per change for install.sh to report."""
    template = json.load(open(template_path, encoding="utf-8"))["hooks"]

    def commands(entries):
        return {h.get("command") for e in entries if isinstance(e, dict)
                for h in e.get("hooks", []) if isinstance(h, dict)}

    try:
        project = json.load(open(project_path, encoding="utf-8"))
        hooks = project["hooks"]
        if not isinstance(hooks, dict) or not all(isinstance(v, list) for v in hooks.values()):
            raise TypeError("hooks must map each event to a list")
        if not all(isinstance(e, dict) and isinstance(e.get("hooks", []), list)
                   for entries in hooks.values() for e in entries):
            raise TypeError("each entry must hold its handlers in a list")
    except (ValueError, KeyError, TypeError):
        print("unreadable " + json.dumps(template))
        sys.exit(0)

    # The command entry from #590 until #1177 made it fail closed on every tool that runs a
    # command, the file-tool entry from #1213 until #1384 added Delete and CallDynamicTool to its
    # matcher, and both ran the adapter from the workspace root until #1385 anchored them on
    # AGENTS_HOOK_ROOT, so that a launched role runs the main checkout's adapter. Each entry
    # names the commands it has run (ALIASES) and each earlier form with the change an update
    # makes to it; a project entry running any of those commands is the template's entry for
    # the added check below, so an edited one is never doubled.
    COMMAND = "python3 .agents/policy/adapter_grok.py"
    FILE_TOOLS = COMMAND + " file-tools"
    ANCHORED = 'python3 "${AGENTS_HOOK_ROOT:-.}/.agents/policy/adapter_grok.py"'
    ANCHORED_FILE_TOOLS = ANCHORED + " file-tools"
    FILE_MATCHER = ("Edit|Write|MultiEdit|NotebookEdit|search_replace|hashline_edit|write"
                    "|StrReplace|EditNotebook")

    def handler(command, closed=True):
        return {"type": "command", "command": command, "timeout": 10,
                **({"failClosed": True} if closed else {})}

    EARLIER = [
        ("PreToolUse", (COMMAND, ANCHORED), [
            ("failclosed", {"matcher": "Bash", "hooks": [handler(COMMAND, closed=False)]}),
            ("anchored", {"matcher": "Bash|monitor|workflow|scheduler_create"
                                     "|kill_command_or_subagent", "hooks": [handler(COMMAND)]})]),
        ("PreToolUse", (FILE_TOOLS, ANCHORED_FILE_TOOLS), [
            ("matcher", {"matcher": FILE_MATCHER, "hooks": [handler(FILE_TOOLS)]}),
            ("anchored", {"matcher": FILE_MATCHER + "|Delete|CallDynamicTool",
                          "hooks": [handler(FILE_TOOLS)]})]),
    ]
    ALIASES = {command: aliases for _, aliases, _ in EARLIER for command in aliases}

    def same(entries):
        return {ALIASES.get(command, command) for command in commands(entries)}

    def fail_closed(entry, new, aliases):
        names = set(str(entry.get("matcher", "")).split("|"))
        return (set(new.get("matcher", "").split("|")) <= names
                and all(h.get("failClosed") is True for h in entry.get("hooks", [])
                        if isinstance(h, dict) and h.get("command") in aliases))

    upgraded, edited = [], []
    for event, aliases, forms in EARLIER:
        news = [e for e in template.get(event, [])
                if commands([e]) and commands([e]) <= set(aliases)]
        if len(news) != 1:
            continue
        new, current = news[0], hooks.get(event, [])
        for index, entry in enumerate(current):
            own = sorted(commands([entry]) & set(aliases))
            if not own or entry == new:
                continue
            kinds = [kind for kind, form in forms if form == entry]
            if kinds:
                current[index] = new
                upgraded.append(f"{kinds[0]} {event} {new.get('matcher', '')}".strip())
            elif not fail_closed(entry, new, aliases):
                edited.append(f"the project's {event} entry running {own[0]} is its own and "
                              f"stays as it is; give it the template's matcher and "
                              f"\"failClosed\": true, as in {json.dumps(new)}")
    added = []
    for event, entries in template.items():
        current = hooks.setdefault(event, [])
        for entry in entries:
            if not same([entry]) & same(current):
                current.append(entry)
                added.append(f"{event} {entry.get('matcher', '')}".strip())
    if added or upgraded:
        with open(project_path, "w", encoding="utf-8") as f:
            json.dump(project, f, indent=2)
            f.write("\n")
    for entry in upgraded:
        print("upgraded " + entry)
    if added:
        print("added " + ", ".join(added))
    for notice in edited:
        print("edited " + notice)


def write_sync_workflow(source, target, schedule, branch):
    """The board sync's workflow: the schedule block from project_sync_schedule (#230) and the
    PR trigger's branch filter from integration_branch (#551); the rest ships as is."""
    text = open(source, encoding="utf-8").read()
    for block, name in (("  schedule:\n    - cron: '17 * * * *'\n", "default schedule block"),
                        ("    branches: [dev, 'feat/sprint-*']\n", "default branch filter")):
        if text.count(block) != 1:
            sys.exit(f"Error: {source} must hold its {name} once.")
    with open(target, "w", encoding="utf-8") as f:
        f.write(sync_workflow(text, schedule, branch))


def write_manifest(target, manifest_rel, version, unrecorded):
    """The template manifest (#295): the version and a SHA-256 of each template-owned file just
    installed, so the next update can tell a local edit from the shipped file."""
    files = {}
    for line in os.environ["PLANNED_FILES"].splitlines():
        rel = line.split("\t")[0]
        path = os.path.join(target, rel)
        if os.path.isfile(path) and rel != unrecorded:
            files[rel] = hashlib.sha256(open(path, "rb").read()).hexdigest()
    manifest = {
        "_comment": "Written by scripts/install.sh: the SHA-256 of each template-owned file as "
                    "installed. An update reports a file whose hash differs as locally edited.",
        "template_version": version,
        "files": dict(sorted(files.items())),
    }
    with open(os.path.join(target, manifest_rel), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")


def merge_settings(template_path, target_path, config_path):
    """.claude/settings.json may hold project customizations: merge template hooks and
    permission rules into it instead of overwriting. Prints `removed <kind> <rule>` for each
    exempted rule it removes from permissions.deny or permissions.ask (#1607), and names on
    stderr each `sandbox` value of the project it keeps over the template's (#1721)."""
    template = json.load(open(template_path, encoding="utf-8"))
    target = json.load(open(target_path, encoding="utf-8")) if os.path.exists(target_path) else {}
    # Template rules the project exempted on purpose (template ADR 0009) are not added back,
    # and an update removes them from permissions.deny and permissions.ask (#1607).
    config = json.load(open(config_path, encoding="utf-8")) if os.path.exists(config_path) else {}
    exempted = set(config.get("permission_exemptions") or [])

    perms = target.setdefault("permissions", {})
    removed = []
    for kind in ("deny", "ask"):
        if isinstance(perms.get(kind), list):
            removed.extend((kind, r) for r in perms[kind] if r in exempted)
            perms[kind] = [r for r in perms[kind] if r not in exempted]
    for kind, rules in template.get("permissions", {}).items():
        existing = perms.setdefault(kind, [])
        existing.extend(r for r in rules if r not in existing and r not in exempted)

    file_tools_cmd = 'python3 "$CLAUDE_PROJECT_DIR/.agents/policy/adapter_claude.py" file-tools'

    def merge_pipe_alternatives(current_matcher, template_matcher):
        parts = [p for p in (current_matcher or "").split("|") if p]
        for alt in (template_matcher or "").split("|"):
            if alt and alt not in parts:
                parts.append(alt)
        return "|".join(parts)

    hooks = target.setdefault("hooks", {})
    for event, entries in template.get("hooks", {}).items():
        current = hooks.setdefault(event, [])
        known = {h.get("command") for e in current for h in e.get("hooks", [])
                 if isinstance(h, dict)}
        for entry in entries:
            entry_cmds = [h["command"] for h in entry.get("hooks", [])]
            if not any(cmd in known for cmd in entry_cmds):
                current.append(entry)
                known.update(entry_cmds)
            elif event == "PreToolUse" and file_tools_cmd in entry_cmds:
                for target_entry in current:
                    if any(isinstance(h, dict) and h.get("command") == file_tools_cmd
                           for h in target_entry.get("hooks", [])):
                        target_entry["matcher"] = merge_pipe_alternatives(
                            target_entry.get("matcher", ""), entry.get("matcher", ""))

    # AI attribution is off by default (AGENTS.md §8); keep a project's own value if it set one.
    if "attribution" in template:
        target.setdefault("attribution", template["attribution"])
    # Worktrees branch from the current branch, so implementers start from the sprint branch
    # (template v0.8.0); keep a project's own value if it set one.
    if "worktree" in template:
        target.setdefault("worktree", template["worktree"])
    # The Claude Code sandbox (template ADR 0070, layer A; #1721): add the template's missing
    # keys, take the union of its lists, and keep the project's value where one differs,
    # naming each such key on stderr.
    def merge_kept(project, shipped, key, conflicts):
        """`project` with what `shipped` adds: a missing key, a list item not yet listed. Where
        the two hold different values that are not both objects or both lists, the project's
        is kept and (key, project value, shipped value) is appended to `conflicts`."""
        if isinstance(project, dict) and isinstance(shipped, dict):
            merged = dict(project)
            for name, value in shipped.items():
                merged[name] = (merge_kept(project[name], value, f"{key}.{name}", conflicts)
                                if name in project else value)
            return merged
        if isinstance(project, list) and isinstance(shipped, list):
            return project + [item for item in shipped if item not in project]
        if project != shipped or type(project) is not type(shipped):
            conflicts.append((key, project, shipped))
        return project

    if "sandbox" in template:
        conflicts = []
        if "sandbox" in target:
            target["sandbox"] = merge_kept(target["sandbox"], template["sandbox"], "sandbox",
                                           conflicts)
        else:
            target["sandbox"] = template["sandbox"]
        for key, kept, shipped in conflicts:
            print(f"Kept the project's {key} ({json.dumps(kept)}) in .claude/settings.json; "
                  f"the template sets {json.dumps(shipped)}.", file=sys.stderr)

    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    with open(target_path, "w", encoding="utf-8") as f:
        json.dump(target, f, indent=2)
        f.write("\n")
    for kind, rule in removed:
        print(f"removed {kind} {rule}")


def files(phase, ctx, answers):
    template, target = ctx["template"], ctx["target"]
    if ctx["grok_hooks"] == "y":
        phase.step("grok_hooks", grok_hooks, f"{template}/.grok/hooks/policy.json",
                   f"{target}/.grok/hooks/policy.json")
    phase.step("gitignore", run_source, "INSTALL_PY_GITIGNORE", f"{target}/.gitignore")
    if ctx["with_sync"] == "true":
        phase.step("sync_workflow", write_sync_workflow,
                   f"{template}/components/project-sync/project-sync.yml",
                   f"{target}/.github/workflows/project-sync.yml", ctx["schedule"], ctx["branch"])
    phase.step("manifest", write_manifest, target, ctx["manifest_rel"], ctx["template_version"],
               ctx["not_recorded"])
    phase.step("settings", merge_settings, f"{template}/.claude/settings.json",
               f"{target}/.claude/settings.json", f"{target}/.agents/config.json")


# ─── finish ──────────────────────────────────────────────────────────────────

def check_json(path):
    """As `python3 -I -m json.tool <path> > /dev/null` checked the written config."""
    with open(path, encoding="utf-8") as infile:
        try:
            json.load(infile)
        except ValueError as error:
            raise SystemExit(error)


def delivery_mode(path):
    print(json.load(open(path))["delivery_mode"])


def ignored_files(template, target):
    """No shipped file may be ignored in the project (#228): git would keep it out of CI and of
    agent worktrees. Shipped files are the template's files under the paths it installs that the
    target holds byte for byte, plus the two it writes in place."""
    roots = [".agents", ".claude", ".github", "scripts", "AGENTS.md", "CLAUDE.md", "GEMINI.md"]
    listed = subprocess.run(["git", "-C", template, "ls-files", "-z", "--", *roots],
                            capture_output=True, check=False)
    if listed.returncode == 0:
        candidates = [p for p in listed.stdout.decode().split("\0") if p]
    else:
        candidates = []
        for root in roots:
            if os.path.isfile(os.path.join(template, root)):
                candidates.append(root)
            for folder, _, names in os.walk(os.path.join(template, root)):
                candidates += [os.path.relpath(os.path.join(folder, f), template) for f in names]

    def same(rel):
        mine, theirs = os.path.join(template, rel), os.path.join(target, rel)
        if not os.path.isfile(theirs) or os.path.islink(theirs):
            return False
        with open(mine, "rb") as a, open(theirs, "rb") as b:
            return a.read() == b.read()

    shipped = [p for p in candidates if os.path.isfile(os.path.join(template, p)) and same(p)]
    shipped += [p for p in (".agents/config.json", ".claude/settings.json")
                if p not in shipped and os.path.isfile(os.path.join(target, p))]

    def check_ignore(paths, *args):
        result = subprocess.run(["git", "-C", target, "check-ignore", *args, "--stdin", "-z"],
                                input="\0".join(paths).encode(), capture_output=True,
                                check=False)
        if result.returncode not in (0, 1):
            sys.exit(f"Error: git check-ignore failed: {result.stderr.decode().strip()}")
        return [f for f in result.stdout.decode().split("\0") if f]

    ignored = check_ignore(shipped)
    if ignored:
        # -v names the rule; run it on the ignored paths only (it also reports negations).
        fields = check_ignore(ignored, "-v")
        lines = [f"  {fields[i + 3]}  ({fields[i]}:{fields[i + 1]}:{fields[i + 2]})"
                 for i in range(0, len(fields), 4)]
        sys.exit("Error: the project's ignore rules hide these shipped template files, so git "
                 "would keep them out of CI and agent worktrees:\n" + "\n".join(lines) + "\n"
                 "Remove or narrow those rules (or add a negation after them), then run the "
                 "installer again.")


def finish(phase, ctx, answers):
    template, target = ctx["template"], ctx["target"]
    config_path = f"{target}/.agents/config.json"
    if ctx["retired_plan"]:
        phase.step("retired_apply", retired_files, "apply",
                   f"{template}/scripts/install_migrations.json", target, ctx["manifest_rel"],
                   ctx["retired_plan"])
    phase.step("config", run_source, "INSTALL_PY_CONFIG", config_path, captured=False)
    phase.step("json_check", check_json, config_path)
    phase.step("delivery_mode", delivery_mode, config_path, stops=False)
    if ctx["git"] == "y":
        phase.step("ignored", ignored_files, template, target)
    if ctx["update"] == "true":
        phase.step("skills_after", skill_changes, f"{target}/.agents/skills",
                   ctx["skills_before"])


PHASES = {"gather": gather, "validate": validate, "files": files, "finish": finish}


def main(argv):
    name, rest = argv[1], argv[2:]
    answers = []
    if "--" in rest:
        answers = rest[rest.index("--") + 1:]
        rest = rest[:rest.index("--")]
    ctx = dict(arg.split("=", 1) for arg in rest)
    # The helpers every migrations step shares, kept in install.sh (#396).
    exec(os.environ["INSTALL_PY_HELPERS"], globals())
    phase = Phase()
    try:
        PHASES[name](phase, ctx, answers)
    except Stopped:
        pass
    print("\n".join(phase.lines))


if __name__ == "__main__":
    main(sys.argv)
