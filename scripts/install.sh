#!/usr/bin/env bash
# =============================================================================
# install.sh — Agent Orchestration Template Installer
#
# Usage:
#   ./scripts/install.sh                         # Interactive setup
#   ./scripts/install.sh --target /path/to/proj  # Install into another project
#   ./scripts/install.sh --target <proj> --update            # Update template files & config
#   ./scripts/install.sh --target <proj> --update --dry-run  # Print the update report only
#   ./scripts/install.sh --target <proj> --update --force    # Overwrite locally edited files
#   An update runs from a template checkout (#347); a project's installed copy stops on --update.
#   ./scripts/install.sh --non-interactive       # No prompts: stored answers, else defaults
#   ./scripts/install.sh --with-project-sync     # Also install the project board sync
#                                                # (template ADR 0006; --project-number <n>)
#   ./scripts/install.sh --version               # Show template version
#   ./scripts/install.sh --help                  # Show usage
#
# What this does, in this order (gather → validate → apply):
#   1. Reads the target's .agents/config.json, which doubles as the answers file.
#   2. Gathers every answer (prompts, or stored values with --non-interactive) and validates
#      all of them. An invalid answer exits here, before any file is written. An update then
#      reports (#295) the config keys added since the installed version (and asks for them),
#      the template files edited since the last install (.agents/template-manifest.json; the
#      update stops on one unless --force), plan-dependent manual steps, and project test
#      modules that use template tests by name, and the protected_paths outcome (#344).
#      --dry-run stops after this report.
#   3. Copies the runtime-neutral core (AGENTS.md, .agents/skills, .agents/policy,
#      .agents/decisions) and the runtime adapters (GEMINI.md + .agents/hooks.json;
#      CLAUDE.md + .claude/), and mirrors .agents/skills/ into .claude/skills/. With --force,
#      each locally edited file is first kept in .agents/update-backup/<old-version>/. It
#      then writes .agents/template-manifest.json: a SHA-256 of each file it installed.
#   4. Writes .agents/config.json, preserving existing values and custom keys.
#   5. Creates the docs/ directory structure. docs/adr/ belongs to the project; template
#      decisions live in .agents/decisions/ and are refreshed on every update.
#   6. With --with-project-sync (or on --update when it is already installed), installs the
#      optional project board sync component from components/project-sync/.
# =============================================================================
set -euo pipefail

# Python 3.11 or later, checked before the first python3 call: the shipped Quality Gate runs the
# policy tests, which import tomllib (3.11), and the hosted CI jobs pin 3.11.
PYTHON_MIN_MAJOR=3
PYTHON_MIN_MINOR=11
if ! command -v python3 > /dev/null 2>&1; then
  echo "Error: install.sh needs Python ${PYTHON_MIN_MAJOR}.${PYTHON_MIN_MINOR} or later; no python3 is on PATH." >&2
  exit 1
fi
PYTHON_VERSION="$(python3 -I -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
if ! [[ "$PYTHON_VERSION" =~ ^([0-9]+)\.([0-9]+)$ ]] \
  || (( BASH_REMATCH[1] < PYTHON_MIN_MAJOR \
    || (BASH_REMATCH[1] == PYTHON_MIN_MAJOR && BASH_REMATCH[2] < PYTHON_MIN_MINOR) )); then
  echo "Error: install.sh needs Python ${PYTHON_MIN_MAJOR}.${PYTHON_MIN_MINOR} or later; python3 is ${PYTHON_VERSION}." >&2
  exit 1
fi

# Resolved like the target below (pwd -P follows symlinks), so a template checkout reached
# through a symlink is still recognised as the target (#358).
TEMPLATE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
TARGET_DIR="${TARGET_DIR:-$(pwd)}"
UPDATE_ONLY=false
NON_INTERACTIVE=false
RUNTIME=both
WITH_PROJECT_SYNC=false
PROJECT_NUMBER_FLAG=""
FORCE=false
DRY_RUN=false

# A template checkout's root VERSION is the single source of the template version. A project's
# installed copy (no scripts/install_migrations.json) reports the template_version its install
# recorded: a root VERSION there is the project's own, never the template's (template ADR 0049).
if [ -f "${TEMPLATE_DIR}/scripts/install_migrations.json" ]; then
  if [ ! -f "${TEMPLATE_DIR}/VERSION" ]; then
    echo "Error: ${TEMPLATE_DIR}/VERSION is missing; the template checkout is incomplete." >&2
    exit 1
  fi
  TEMPLATE_VERSION="$(tr -d '[:space:]' < "${TEMPLATE_DIR}/VERSION")"
else
  TEMPLATE_VERSION="$(python3 -I - "${TEMPLATE_DIR}/.agents/config.json" << 'PY'
import json, sys
try:
    version = json.load(open(sys.argv[1], encoding="utf-8")).get("template_version")
except (OSError, ValueError, AttributeError):
    version = None
print(version if isinstance(version, str) and version else "unknown")
PY
)"
fi

usage() {
  echo "Usage: $0 [--target <dir>] [--update] [--dry-run] [--force] [--non-interactive]"
  echo "          [--runtime <claude|antigravity|both>] [--with-project-sync [--project-number <n>]] [--version] [--help]"
  echo ""
  echo "  --target <dir>          Install into <dir> instead of current directory"
  echo "  --update                Update template files and refresh project configuration; run it"
  echo "                          from a template checkout: <template>/scripts/install.sh --target <project> --update"
  echo "  --dry-run               Print the update report (local edits, new settings, protected_paths)"
  echo "                          and write nothing"
  echo "  --force                 Overwrite locally edited template files, keeping the project's"
  echo "                          copies in .agents/update-backup/<old-version>/"
  echo "  --non-interactive       Ask nothing: reuse stored answers, else template defaults"
  echo "  --runtime <name>        Runtimes the project uses: claude, antigravity, or both (default). A new config"
  echo "                          for antigravity alone sets verdict_provenance false (template ADR 0014)"
  echo "  --with-project-sync     Also install the optional project board sync (template ADR 0006)"
  echo "  --project-number <n>    Project board number for project sync (from .../projects/<n>)"
  echo "  --version, -v           Show template version and exit"
  echo "  --help, -h              Show this message"
}

# ─── Argument parsing ────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case "$1" in
    --target=*)
      TARGET_DIR="${1#*=}"
      shift
      ;;
    --target)
      TARGET_DIR="$2"
      shift 2
      ;;
    --update)
      UPDATE_ONLY=true
      shift
      ;;
    --non-interactive)
      NON_INTERACTIVE=true
      shift
      ;;
    --runtime=*)
      RUNTIME="${1#*=}"
      shift
      ;;
    --runtime)
      RUNTIME="${2:-}"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    --force)
      FORCE=true
      shift
      ;;
    --with-project-sync)
      WITH_PROJECT_SYNC=true
      shift
      ;;
    --project-number=*)
      PROJECT_NUMBER_FLAG="${1#*=}"
      shift
      ;;
    --project-number)
      PROJECT_NUMBER_FLAG="${2:-}"
      shift 2
      ;;
    --version|-v)
      echo "Agent Orchestration Template v${TEMPLATE_VERSION}"
      exit 0
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      # A mistyped option must not silently change what the installer does.
      echo "Error: unknown option '$1'; no files were changed." >&2
      usage >&2
      exit 1
      ;;
  esac
done

case "$RUNTIME" in
  claude|antigravity|both) ;;
  *)
    echo "Error: --runtime must be claude, antigravity, or both, not '${RUNTIME}'; no files were changed." >&2
    exit 1
    ;;
esac

# Resolve the target without creating it: nothing is written before validation passes.
TARGET_DIR="$(python3 -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$TARGET_DIR")"
# An update runs from a template checkout (#347). A project's installed copy has no migrations
# table (scripts/install_migrations.json is not installed), and run in its own project its
# template directory is the target: either stops here, before anything is read or written.
# A template checkout whose target is itself stops too, and says so (#358).
if [ "$UPDATE_ONLY" = true ] && [ "$TARGET_DIR" = "$TEMPLATE_DIR" ] \
    && [ -f "${TEMPLATE_DIR}/scripts/install_migrations.json" ]; then
  echo "Error: the target is the template checkout itself; pass a project directory as the" \
    "target: ${TEMPLATE_DIR}/scripts/install.sh --target <project-dir> --update; no files" \
    "were changed." >&2
  exit 1
fi
if [ "$UPDATE_ONLY" = true ] && { [ ! -f "${TEMPLATE_DIR}/scripts/install_migrations.json" ] \
    || [ "$TARGET_DIR" = "$TEMPLATE_DIR" ]; }; then
  echo "Error: run the update from a template checkout, not from a project's installed copy:" \
    "<template>/scripts/install.sh --target ${TARGET_DIR} --update; no files were changed." >&2
  exit 1
fi
if [ "$TARGET_DIR" = "$TEMPLATE_DIR" ]; then
  echo "Error: target is the template repository itself. Use --target <project-dir>." >&2
  exit 1
fi

# The one Python helper (#396) of every embedded step that reads scripts/install_migrations.json,
# places a template_version, or writes the sync workflow (#551): each runs
# exec(os.environ["INSTALL_PY_HELPERS"]) first.
INSTALL_PY_HELPERS="$(cat << 'PY'
import json, re, sys

def stop(message):
    sys.exit(f"Error: {message}; no files were changed.")

def paths(value):
    """True for a list or tuple of non-empty strings."""
    return (isinstance(value, (list, tuple))
            and all(isinstance(entry, str) and entry.strip() for entry in value))

def version(text):
    """MAJOR.MINOR.PATCH as a tuple of integers; None for anything else."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text) if isinstance(text, str) else None
    return tuple(int(part) for part in match.groups()) if match else None

MIGRATION_TYPES = ("bool", "int", "int-or-null", "string-list", "cron-or-false",
                   "choice", "name-or-null", "branch", "branch-or-null", "fractions-or-false")

# A branch name the sync workflow's `branches` filter can hold as written (#551): no glob
# character, quote, or space, no `..` or `//`, no leading `-`, `.` or `/`, no trailing `.` or `/`.
BRANCH_NAME = r"(?!.*\.\.)(?!.*//)[A-Za-z0-9_][A-Za-z0-9._/-]*(?<![./])"

def sync_workflow(text, schedule, branch):
    """The sync workflow as Steps 2b and 3 write it: the schedule from project_sync_schedule
    (#230), the PR trigger's branch filter from integration_branch (#551)."""
    block = "  schedule:\n    - cron: '17 * * * *'\n"
    written = "" if schedule == "false" else f"  schedule:\n    - cron: '{schedule}'\n"
    text = text.replace(block, written)
    if branch != "dev":
        text = text.replace("    branches: [dev, 'feat/sprint-*']\n",
                            f"    branches: ['{branch}', 'feat/sprint-*']\n")
    return text

def migration(entry):
    # A choice (#419) lists its values in `choices`, and its default is one of them.
    choice = (not isinstance(entry, dict) or entry.get("type") != "choice"
              or (isinstance(entry.get("choices"), list) and paths(entry["choices"])
                  and entry.get("default") in entry["choices"]))
    return (isinstance(entry, dict) and version(entry.get("version")) is not None
            and all(isinstance(entry.get(name), str) and entry[name]
                    for name in ("key", "behaviour", "ref"))
            and entry.get("type") in MIGRATION_TYPES and "default" in entry and choice
            and isinstance(entry.get("ask", False), bool)
            and isinstance(entry.get("requires", ""), str))

def load_migrations(path):
    """The template's scripts/install_migrations.json; a malformed one stops the run."""
    try:
        with open(path, encoding="utf-8") as handle:
            table = json.load(handle)
    except OSError as error:
        stop(f"could not read {path} ({error.strerror})")
    except ValueError as error:
        stop(f"{path} is not valid JSON ({error})")
    if not isinstance(table, dict):
        stop(f"{path} is not a JSON object")
    for name in ("migrations", "default_protected_paths", "renumbered_versions"):
        if name not in table:
            stop(f"{name} not found in {path}")
    if not (isinstance(table["migrations"], list) and all(map(migration, table["migrations"]))):
        stop(f"migrations in {path} is not a list of "
             "{version, key, type, default, behaviour, ref} entries")
    rows = table["default_protected_paths"]
    if not (isinstance(rows, list) and all(
            isinstance(row, dict) and version(row.get("version")) is not None
            and isinstance(row.get("paths"), list) and paths(row["paths"]) for row in rows)):
        stop(f"default_protected_paths in {path} is not a list of {{version, paths}} entries")
    renumbered = table["renumbered_versions"]
    if not (isinstance(renumbered, dict) and all(
            version(old) is not None and version(new) is not None and version(new)[0] == 0
            for old, new in renumbered.items())):
        stop(f"renumbered_versions in {path} is not an object of old MAJOR.MINOR.PATCH "
             "to 0.x MAJOR.MINOR.PATCH")
    # The files an update removes (#1391): optional, and checked before anything is written,
    # as the paths name files to delete: each relative, without a .. part.
    def removable(value):
        return (paths([value]) and not value.startswith("/")
                and ".." not in value.rstrip("/").split("/"))
    retired = table.get("retired_files", [])
    if not (isinstance(retired, list) and all(
            isinstance(row, dict) and version(row.get("version")) is not None
            and isinstance(row.get("paths"), list) and all(map(removable, row["paths"]))
            for row in retired)):
        stop(f"retired_files in {path} is not a list of {{version, paths}} entries")
    removal = table.get("cursor_removal", {"files": [], "directories": []})
    reads = ("hooks", "rule", "agents")
    if not (isinstance(removal, dict) and isinstance(removal.get("files"), list)
            and isinstance(removal.get("directories"), list)
            and all(isinstance(entry, dict) and removable(entry.get("path"))
                    and entry.get("reads") in reads and isinstance(entry.get("json", False), bool)
                    and isinstance(entry.get("sha256"), list)
                    and all(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
                            for digest in entry["sha256"])
                    for entry in removal["files"])
            and all(isinstance(entry, dict) and removable(entry.get("path"))
                    and entry.get("reads", reads[0]) in reads
                    for entry in removal["directories"])):
        stop(f"cursor_removal in {path} is not an object of files ({{path, reads, sha256}}) "
             "and directories ({path})")
    return table

def project_version(installed, template_version, renumbered):
    """The project's template_version as a tuple, or None when it is unknown: missing,
    unparsable, or a placeholder. Releases 1.0.0-3.8.0 were renumbered to 0.x (#238): while
    the template is below 1.0.0, such a number reads as its 0.x number; from 1.0.0 on it could
    name either release, so it is unknown too."""
    if installed in renumbered:
        template = version(template_version)
        if template is None or template >= (1, 0, 0):
            return None
        return version(renumbered[installed])
    return version(installed)
PY
)"
export INSTALL_PY_HELPERS
MIGRATIONS="${TEMPLATE_DIR}/scripts/install_migrations.json"
# A malformed table stops install, update and dry run here, before anything is written (#396).
if ! python3 -I - "$MIGRATIONS" << 'PY'
import os
exec(os.environ["INSTALL_PY_HELPERS"])
load_migrations(sys.argv[1])
PY
then
  exit 1
fi

# An installed component is refreshed on every update; it is never added without the flag.
if [ -f "${TARGET_DIR}/.github/workflows/project-sync.yml" ]; then
  WITH_PROJECT_SYNC=true
fi

# ─── Colour helpers ──────────────────────────────────────────────────────────
BOLD='\033[1m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RESET='\033[0m'

info()    { echo -e "${BOLD}[INFO]${RESET}  $*"; }
success() { echo -e "${GREEN}[OK]${RESET}    $*"; }
warn()    { echo -e "${YELLOW}[WARN]${RESET}  $*"; }
fail()    { echo "Error: $*; no files were changed." >&2; exit 1; }

# With --non-interactive the fallback (the stored answer, else the default) is used as is.
prompt_value() {
  local prompt_msg="$1"
  local fallback="$2"
  local user_input=""
  if [ "$NON_INTERACTIVE" = true ]; then
    echo "$fallback"
    return
  fi
  if ! read -rp "$prompt_msg" user_input; then
    user_input=""
  fi
  echo "${user_input:-$fallback}"
}

# Directories this run has made in the target, each between newlines, so each is made once.
# Parameter expansion and one string replace a dirname and a mkdir fork per copied file;
# bash 3.2 (macOS) has no associative arrays.
NL=$'\n'
MADE_DIRS="$NL"

# Make the parent directory of a target-relative path, unless this run already made it.
make_parent() {
  local dir="${TARGET_DIR}/."
  case "$1" in
    */*) dir="${TARGET_DIR}/${1%/*}" ;;
  esac
  case "$MADE_DIRS" in
    *"${NL}${dir}${NL}"*) return 0 ;;
  esac
  mkdir -p "$dir"
  MADE_DIRS="${MADE_DIRS}${dir}${NL}"
}

# Copy a template directory. In a git checkout only tracked files are copied, so local
# state (.agents/memory/, gitignored project-specific skills, __pycache__) never leaks.
copy_tree() {
  local rel="$1"
  if git -C "$TEMPLATE_DIR" rev-parse --is-inside-work-tree > /dev/null 2>&1; then
    local file
    while IFS= read -r -d '' file; do
      make_parent "$file"
      cp "${TEMPLATE_DIR}/${file}" "${TARGET_DIR}/${file}"
    done < <(git -C "$TEMPLATE_DIR" ls-files -z -- "$rel")
  else
    mkdir -p "${TARGET_DIR}/${rel}"
    cp -R "${TEMPLATE_DIR}/${rel}/." "${TARGET_DIR}/${rel}/"
  fi
}

copy_file() {
  make_parent "$1"
  cp "${TEMPLATE_DIR}/$1" "${TARGET_DIR}/$1"
}

# The template-owned files Step 3 copies as they are (template trees, then single files);
# .agents/template-manifest.json records a hash of each (#295).
TEMPLATE_TREES=(.agents/skills .agents/policy .agents/decisions .agents/rulesets
  .claude/commands .claude/agents)
# The root VERSION is the template repository's own: a project gets none, and
# .agents/config.json → template_version records the template version (template ADR 0049).
TEMPLATE_FILES=(.agents/hooks.json AGENTS.md GEMINI.md CLAUDE.md
  scripts/install.sh scripts/sync-claude-skills.sh scripts/agent_merge.py
  scripts/lib/__init__.py scripts/lib/patch_identity.py scripts/lib/branches.py
  scripts/lib/acceptance.py scripts/lib/owns.py scripts/lib/verdicts.py
  scripts/lib/closing.py scripts/lib/fences.py
  scripts/agent_watch.py scripts/agent_threads.py scripts/agents_clean.py
  scripts/rebase_ticket.py scripts/sprint_sync.py scripts/sprint_preflight.py
  scripts/sprint_issues.py scripts/sprint_integrate.py
  scripts/review_delta.py scripts/review_base.py scripts/governance_check.py scripts/pr_checks.py
  scripts/pr_wait.py scripts/tip_status.py scripts/release_tag.py scripts/model_route.py
  scripts/release_notes.py scripts/release_publish.py scripts/agent_records.py
  scripts/flow_metrics.py scripts/owns_trace.py
  scripts/triage_issue.py scripts/ci_tools.sh scripts/agent_launch.py)
# The Grok Build adapter rule (#1232), shipped from #1391: Grok Build loads each *.md rule of
# .grok/rules/ whole (its user guide, 12-project-rules.md:34 and :48). Template-owned like the
# files above, so copied on every install and update and hashed in the manifest, but only for a
# project whose runtimes lists grok (absent, every runtime), never through a symbolic link in
# its path, and never over a rule the project wrote itself (GROK_RULE_OWN, Step 2b). It has a
# RUNTIME_TABLE row, as README.md's runtime table names it (tests/test_shipped_files.py).
GROK_RULE=".grok/rules/grok-adapter.md"
if [ -f "${TEMPLATE_DIR}/.github/workflows/ci.yml" ]; then
  # release.yml publishes only when release_publishing is "ci" (template ADR 0052), and
  # sprint-cleanup.yml deletes a merged sprint's branches only when remote_cleanup is "ci" (#1494).
  TEMPLATE_FILES+=(.github/workflows/ci.yml .github/workflows/pr-checks.yml
    .github/workflows/release.yml .github/workflows/sprint-cleanup.yml)
fi
# The project board sync component (template ADR 0006): installed path=path in the component.
# Its workflow is not listed here: Step 3 writes it with the configured schedule.
SYNC_COMPONENT="${TEMPLATE_DIR}/components/project-sync"
SYNC_WORKFLOW=".github/workflows/project-sync.yml"
SYNC_FILES=(.github/scripts/project_sync.py=project_sync.py
  .github/scripts/tests/test_project_sync.py=tests/test_project_sync.py
  .github/scripts/project_board.py=project_board.py
  .github/scripts/tests/test_project_board.py=tests/test_project_board.py)

# The runtimes a project may list in .agents/config.json → runtimes (#745), and every file each
# owns: one row per file, `<runtime> <kind> <path>`. A `template` file is installed with the
# template files above whatever the list says (the shared tests and CI read them); a `project`
# file is written once, only when absent and only for a listed runtime; a `generated` file is
# template-owned and rewritten by scripts/sync-claude-skills.sh on every install and update, only
# for a listed runtime (no runtime has one since Cursor support was removed, #1390).
# Absent, runtimes lists every runtime. The shipped hook-file tests read this table (.agents/policy/tests/runtime_table.py):
# a runtime that gains a file adds its row here.
RUNTIME_TABLE="$(cat << 'TABLE'
claude       template  CLAUDE.md
claude       template  .claude/settings.json
claude       template  .claude/agents/
claude       template  .claude/commands/
claude       template  .claude/skills/
claude       template  .agents/policy/adapter_claude.py
claude       template  .agents/policy/adapter_claude_prompt.py
antigravity  template  GEMINI.md
antigravity  template  .agents/hooks.json
antigravity  template  .agents/policy/adapter_agy.py
neo          template  .agents/policy/adapter_neo.py
neo          project   .neo/config.toml
grok         template  .agents/policy/adapter_grok.py
grok         template  .grok/rules/grok-adapter.md
grok         project   .grok/hooks/policy.json
TABLE
)"
export RUNTIME_TABLE

# Each template file under a tree, as copy_tree copies them.
list_tree() {
  if git -C "$TEMPLATE_DIR" rev-parse --is-inside-work-tree > /dev/null 2>&1; then
    git -C "$TEMPLATE_DIR" ls-files -- "$1"
  else
    (cd "$TEMPLATE_DIR" && find "$1" -type f)
  fi
}

# Every template-owned file the installer writes, one per line: <target path>, its source,
# and how it is written (copy, or schedule: the sync workflow with project_sync_schedule).
planned_files() {
  local rel file pair
  for rel in "${TEMPLATE_TREES[@]}"; do
    while IFS= read -r file; do
      printf '%s\t%s\tcopy\n' "$file" "${TEMPLATE_DIR}/${file}"
    done < <(list_tree "$rel")
  done
  for file in "${TEMPLATE_FILES[@]}"; do
    printf '%s\t%s\tcopy\n' "$file" "${TEMPLATE_DIR}/${file}"
  done
  case " ${LISTED_RUNTIMES} " in
    *" grok "*) printf '%s\t%s\tcopy\n' "$GROK_RULE" "${TEMPLATE_DIR}/${GROK_RULE}" ;;
  esac
  if [ "$WITH_PROJECT_SYNC" = true ]; then
    printf '%s\t%s\tschedule\n' "$SYNC_WORKFLOW" "${SYNC_COMPONENT}/project-sync.yml"
    for pair in "${SYNC_FILES[@]}"; do
      printf '%s\t%s\tcopy\n' "${pair%%=*}" "${SYNC_COMPONENT}/${pair#*=}"
    done
  fi
}

echo ""
echo -e "${BOLD}Agent Orchestration Template Installer (v${TEMPLATE_VERSION})${RESET}"
echo "────────────────────────────────────────"
echo "Template source : ${TEMPLATE_DIR}"
echo "Install target  : ${TARGET_DIR}"
echo ""

# ─── Step 1: Read the answers file (target .agents/config.json) ──────────────
CONFIG_PATH="${TARGET_DIR}/.agents/config.json"
EXISTING_VERSION="unversioned"
EXISTING_PROJECT_NAME=""
EXISTING_PREFIX=""
EXISTING_REPO=""
EXISTING_PROJECT_BOARD=""
EXISTING_TEST_CMD=""
EXISTING_COVERAGE_CMD=""
EXISTING_THRESHOLD=""
EXISTING_LINT_CMD=""
EXISTING_INT_TEST_CMD=""
EXISTING_VRAM=""
EXISTING_STOP_GATE=""
EXISTING_PROJECT_NUMBER=""
EXISTING_DELIVERY_MODE=""
EXISTING_RULESETS=""
EXISTING_CHANGELOG_PR_BAD=""
EXISTING_LOCAL_GATES_BAD=""
EXISTING_PROTECTED_PATHS_BAD=""
PRIOR_CONFIG=false

if [ -f "$CONFIG_PATH" ]; then
  PRIOR_CONFIG=true
  # Invalid JSON, or a template merge helper (or its scripts/lib/) that fails to import, aborts
  # the install instead of silently discarding the project's settings. The output is captured
  # before it is evaluated: `eval "$(...)"` of a failed command evaluates "" and returns 0 (#391).
  # -I: a module file in the current directory cannot shadow the standard library.
  if ! EXISTING_FIELDS="$(python3 -I - "$CONFIG_PATH" "${TEMPLATE_DIR}/scripts/agent_merge.py" << 'PY'
import importlib.util, json, shlex, sys
c = json.load(open(sys.argv[1], encoding="utf-8"))
spec = importlib.util.spec_from_file_location("agent_merge", sys.argv[2])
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
    # protected_paths (#229, #370, #378): the merge helper's own predicate, imported, so both
    # refuse the same values and entries; the message when refused, else empty.
    "EXISTING_PROTECTED_PATHS_BAD": merge_helper.protected_paths_problem(c.get("protected_paths")),
}
# A command the project set to `none` is stored as "". Read it back as `none`, not as unset, so
# updates keep it (and do not mistake an empty test command for a new project); `is_none`
# turns it back into "" before the config is written.
DELIBERATELY_EMPTY = {"EXISTING_TEST_CMD", "EXISTING_COVERAGE_CMD", "EXISTING_LINT_CMD"}
for key, value in fields.items():
    text = "none" if key in DELIBERATELY_EMPTY and value == "" else clean(value)
    print(f"{key}={shlex.quote(text)}")
PY
)"; then
    fail "could not read .agents/config.json or could not load the template's" \
      "scripts/agent_merge.py and scripts/lib/ (Python 3.11 or later; error above)"
  fi
  eval "$EXISTING_FIELDS"

  if [ "$UPDATE_ONLY" = true ]; then
    info "Upgrading target template from v${EXISTING_VERSION} to v${TEMPLATE_VERSION}..."
  fi
  # The template renumbered its releases 1.0.0-3.8.0 to 0.1.0-0.15.0 before its first stable one.
  if [[ "$EXISTING_VERSION" =~ ^[1-9][0-9]*\. && "$TEMPLATE_VERSION" =~ ^0\. ]]; then
    info "The template renumbered its release history to 0.x (3.8.0 is now 0.15.0):" \
      "v${EXISTING_VERSION} to v${TEMPLATE_VERSION} is not a downgrade. See CHANGELOG.md."
  fi
fi

# runtimes (#745): the runtimes the project uses, from RUNTIME_TABLE; absent, every runtime. An
# unknown name, an empty list, or any other value stops install, update and dry run here. The
# key is the project's: it is never added, changed, or removed, and a project file of a runtime
# it leaves out is never written, nor deleted when present (the notice names it).
if ! RUNTIME_FIELDS="$(python3 -I - "$CONFIG_PATH" "$TARGET_DIR" << 'PY'
import json, os, shlex, sys
config_path, target = sys.argv[1:3]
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
PY
)"; then
  exit 1
fi
eval "$RUNTIME_FIELDS"
if [ -n "$UNLISTED_PRESENT" ]; then
  info "Files of runtimes not listed in .agents/config.json → runtimes: ${UNLISTED_PRESENT};" \
    "the installer leaves them as they are: delete them if the project does not use those runtimes."
fi

# ─── Step 2: Gather and validate every answer (no writes) ────────────────────
if [ "$NON_INTERACTIVE" = true ]; then
  info "Non-interactive: using stored answers, else template defaults."
else
  echo ""
  info "Project configuration (press Enter to accept defaults):"
  echo ""
fi

DEFAULT_PROJECT_NAME="${EXISTING_PROJECT_NAME:-my-project}"
PROJECT_NAME="$(prompt_value "  Project name [${DEFAULT_PROJECT_NAME}]: " "${DEFAULT_PROJECT_NAME}")"

DEFAULT_PREFIX="${EXISTING_PREFIX:-$(echo "$PROJECT_NAME" | tr '[:upper:]' '[:lower:]' | tr ' ' '-' | cut -d'-' -f1)}"
PROJECT_PREFIX="$(prompt_value "  Project prefix for namespacing [${DEFAULT_PREFIX}]: " "${DEFAULT_PREFIX}")"

DEFAULT_REPO="${EXISTING_REPO:-}"
GITHUB_REPO="$(prompt_value "  GitHub repo (e.g. myorg/my-project) [${DEFAULT_REPO}]: " "${DEFAULT_REPO}")"

DEFAULT_PROJECT="${EXISTING_PROJECT_BOARD:-}"
GITHUB_PROJECT="$(prompt_value "  GitHub project board name (or leave blank) [${DEFAULT_PROJECT}]: " "${DEFAULT_PROJECT}")"

if [ -n "$EXISTING_TEST_CMD" ]; then
  DEFAULT_TEST="$EXISTING_TEST_CMD"
  DEFAULT_COVERAGE="${EXISTING_COVERAGE_CMD:-make coverage}"
  DEFAULT_THRESHOLD="${EXISTING_THRESHOLD:-85}"
  STACK="existing"
  DEFAULT_LINT="${EXISTING_LINT_CMD:-make lint}"
  DEFAULT_INT_TEST="${EXISTING_INT_TEST_CMD:-}"
  DEFAULT_VRAM="${EXISTING_VRAM:-}"
else
  if [ "$NON_INTERACTIVE" = false ]; then
    echo ""
    echo "  Primary language/stack:"
    echo "    1) Python"
    echo "    2) C++"
    echo "    3) TypeScript/JavaScript"
    echo "    4) Other (use Makefile targets)"
  fi
  LANG_CHOICE="$(prompt_value "  Choice [1]: " "1")"

  # The coverage default is built after the threshold prompt, so it enforces that threshold.
  case "$LANG_CHOICE" in
    1)
      STACK="python"
      DEFAULT_TEST="pytest"
      DEFAULT_LINT="ruff check ."
      ;;
    2)
      STACK="cpp"
      DEFAULT_TEST="ctest --test-dir build"
      DEFAULT_LINT="clang-tidy \$(find src -name '*.cpp')"
      ;;
    3)
      STACK="typescript"
      DEFAULT_TEST="npx jest"
      DEFAULT_LINT="npx eslint ."
      ;;
    *)
      STACK="make"
      DEFAULT_TEST="make test"
      DEFAULT_LINT="make lint"
      ;;
  esac
  DEFAULT_THRESHOLD="85"
  DEFAULT_INT_TEST=""
  DEFAULT_VRAM=""
fi

# A Makefile-stack project without a Makefile gets the starter (components/starter-makefile/),
# which has lint and test targets but nothing to measure, so coverage defaults to "none".
STARTER_MAKEFILE=false
if [ "$STACK" = "make" ] && [ ! -f "${TARGET_DIR}/Makefile" ]; then
  STARTER_MAKEFILE=true
fi

TEST_CMD="$(prompt_value "  Test command, or none [${DEFAULT_TEST}]: " "${DEFAULT_TEST}")"
COVERAGE_THRESHOLD="$(prompt_value "  Coverage threshold % [${DEFAULT_THRESHOLD}]: " "${DEFAULT_THRESHOLD}")"
# Checked here, because the coverage default below is built from it.
if ! [[ "$COVERAGE_THRESHOLD" =~ ^[0-9]+$ ]] || [ "$COVERAGE_THRESHOLD" -gt 100 ]; then
  fail "the coverage threshold must be a whole number from 0 to 100, got '${COVERAGE_THRESHOLD}'"
fi
# The coverage command must fail below the threshold (template ADR 0005); a make target must
# read coverage_threshold from .agents/config.json itself.
case "$STACK" in
  python) DEFAULT_COVERAGE="pytest --cov --cov-fail-under=${COVERAGE_THRESHOLD}" ;;
  cpp) DEFAULT_COVERAGE="gcovr --fail-under-line ${COVERAGE_THRESHOLD}" ;;
  typescript) DEFAULT_COVERAGE="npx jest --coverage --coverageThreshold='{\"global\":{\"lines\":${COVERAGE_THRESHOLD}}}'" ;;
  make) DEFAULT_COVERAGE="make coverage" ;;
esac
if [ "$STARTER_MAKEFILE" = true ]; then
  DEFAULT_COVERAGE="none"
fi
COVERAGE_CMD="$(prompt_value "  Coverage command (must fail below the threshold), or none [${DEFAULT_COVERAGE}]: " "${DEFAULT_COVERAGE}")"
LINT_CMD="$(prompt_value "  Lint command, or none [${DEFAULT_LINT}]: " "${DEFAULT_LINT}")"
INT_TEST_CMD="$(prompt_value "  Integration test command (or leave blank) [${DEFAULT_INT_TEST}]: " "${DEFAULT_INT_TEST}")"
VRAM_LIMIT="$(prompt_value "  VRAM limit in GiB for ML projects (or leave blank) [${DEFAULT_VRAM}]: " "${DEFAULT_VRAM}")"
DEFAULT_STOP_GATE="${EXISTING_STOP_GATE:-y}"
STOP_GATE="$(prompt_value "  Run lint/tests before Claude Code may finish with uncommitted changes? (y/n) [${DEFAULT_STOP_GATE}]: " "${DEFAULT_STOP_GATE}")"

PROJECT_NUMBER="${PROJECT_NUMBER_FLAG:-$EXISTING_PROJECT_NUMBER}"
if [ "$WITH_PROJECT_SYNC" = true ] && [ -z "$PROJECT_NUMBER" ]; then
  PROJECT_NUMBER="$(prompt_value "  GitHub project board number, from its URL .../projects/<number> (project sync): " "")"
fi

# New settings (#295): the config keys in scripts/install_migrations.json that the project's
# config lacks and that were added after its template_version. Each is listed with its default,
# what that default does, and its reference, then asked for like the keys above (--non-interactive
# takes the default). Step 4 writes the answers.
NEW_COUNT=0
MIGRATED_JSON="{}"
if [ "$PRIOR_CONFIG" = true ]; then
  if ! NEW_SETTINGS="$(python3 -I - "$MIGRATIONS" "$CONFIG_PATH" "$EXISTING_VERSION" \
    "$WITH_PROJECT_SYNC" "$TEMPLATE_VERSION" << 'PY'
import os, shlex
exec(os.environ["INSTALL_PY_HELPERS"])
table_path, config_path, installed, with_sync, template_version = sys.argv[1:6]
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
PY
)"; then
    exit 1
  fi
  eval "$NEW_SETTINGS"
fi
if [ "$NEW_COUNT" -gt 0 ]; then
  echo ""
  info "New settings since v${EXISTING_VERSION} (key = default: what the default does):"
  i=0
  while [ "$i" -lt "$NEW_COUNT" ]; do
    echo "  ${NEW_KEYS[$i]} = ${NEW_DEFAULTS[$i]}: ${NEW_NOTES[$i]}"
    i=$((i + 1))
  done
  # Only the keys that are asked are answered; a derived key is left to Step 4.
  MIGRATED_ANSWERS=()
  i=0
  while [ "$i" -lt "$NEW_COUNT" ]; do
    if [ "${NEW_ASK[$i]}" = y ]; then
      MIGRATED_ANSWERS+=("${NEW_KEYS[$i]}"
        "$(prompt_value "  New setting ${NEW_KEYS[$i]} ${NEW_HINTS[$i]}: " "${NEW_DEFAULTS[$i]}")")
    fi
    i=$((i + 1))
  done
  if [ "$NON_INTERACTIVE" = true ]; then
    info "Non-interactive: each new setting takes the default shown."
  fi
  if ! MIGRATED_JSON="$(python3 -I - "$MIGRATIONS" ${MIGRATED_ANSWERS[@]+"${MIGRATED_ANSWERS[@]}"} << 'PY'
import json, os, sys
exec(os.environ["INSTALL_PY_HELPERS"])
entries = {e["key"]: e for e in json.load(open(sys.argv[1], encoding="utf-8"))["migrations"]}
pairs = sys.argv[2:]
answers = {}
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
PY
)"; then
    fail "$MIGRATED_JSON"
  fi
fi

# The board sync's schedule (#230): a five-field cron string, or false for none; absent means
# hourly. Cron fields hold no quote, so the string is safe inside YAML single quotes. A new
# setting answered above counts as configured.
if ! PROJECT_SYNC_SCHEDULE="$(python3 -I - "$CONFIG_PATH" "$MIGRATED_JSON" << 'PY'
import json, os, re, sys
config = json.load(open(sys.argv[1], encoding="utf-8")) if os.path.exists(sys.argv[1]) else {}
config.update(json.loads(sys.argv[2]))
value = config.get("project_sync_schedule", "17 * * * *")
field = r"[0-9A-Za-z*,/-]+"
if value is False:
    print("false")
elif isinstance(value, str) and re.fullmatch(rf"{field}( +{field}){{4}}", value):
    print(value)
else:
    print(json.dumps(value))
    sys.exit(1)
PY
)"; then
  fail "project_sync_schedule in .agents/config.json must be a five-field cron string or false, got ${PROJECT_SYNC_SCHEDULE}"
fi
# The branch sprint PRs merge into (#551): the sync workflow's PR trigger names it; absent
# (or null, or empty) means dev. A repository with no branch set and no dev makes the sync use its default branch, which
# the filter cannot know: set integration_branch to it, or the schedule catches up.
if ! PROJECT_SYNC_BRANCH="$(python3 -I - "$CONFIG_PATH" "$MIGRATED_JSON" << 'PY'
import json, os, sys
exec(os.environ["INSTALL_PY_HELPERS"])
config = json.load(open(sys.argv[1], encoding="utf-8")) if os.path.exists(sys.argv[1]) else {}
config.update(json.loads(sys.argv[2]))
value = config.get("integration_branch")
if value in (None, ""):
    value = "dev"
if isinstance(value, str) and re.fullmatch(BRANCH_NAME, value):
    print(value)
else:
    print(json.dumps(value))
    sys.exit(1)
PY
)"; then
  fail "integration_branch in .agents/config.json must be a branch name without spaces, quotes, or glob characters, got ${PROJECT_SYNC_BRANCH}"
fi

# "none" stores an empty command, which CI skips (coverage until there is code to measure).
# A case pattern instead of ${var,,}, which needs bash 4 (macOS ships bash 3.2).
is_none() { case "$1" in [Nn][Oo][Nn][Ee]) return 0 ;; *) return 1 ;; esac; }
if is_none "$TEST_CMD"; then
  TEST_CMD=""
  warn "No test command: CI will not run tests."
fi
if is_none "$LINT_CMD"; then
  LINT_CMD=""
  warn "No lint command: CI will not run lint."
fi
if is_none "$COVERAGE_CMD"; then
  COVERAGE_CMD=""
fi

# Validate the remaining answers before the first write.
if [ -n "$VRAM_LIMIT" ] && ! [[ "$VRAM_LIMIT" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  fail "the VRAM limit must be blank or a number of GiB, got '${VRAM_LIMIT}'"
fi
if [ -n "$PROJECT_NUMBER_FLAG" ] && [ "$WITH_PROJECT_SYNC" = false ]; then
  fail "--project-number is only used with --with-project-sync"
fi
if [ "$WITH_PROJECT_SYNC" = true ] && ! [[ "$PROJECT_NUMBER" =~ ^[1-9][0-9]*$ ]]; then
  fail "project sync needs the board's number (a positive integer), got '${PROJECT_NUMBER}'"
fi
case "$EXISTING_DELIVERY_MODE" in
  ""|supervised|delegated|prototype) ;;
  *) fail "delivery_mode must be supervised, delegated, or prototype, got '${EXISTING_DELIVERY_MODE}'" ;;
esac
# A plan without rulesets (#226): kept as configured, never defaulted (absent means available).
case "$EXISTING_RULESETS" in
  ""|'"available"'|'"unavailable"') ;;
  *) fail "unknown rulesets value ${EXISTING_RULESETS} in .agents/config.json; use available or unavailable" ;;
esac
if [ -n "$EXISTING_CHANGELOG_PR_BAD" ]; then
  fail "sprint_changelog_pr must be true or false, got ${EXISTING_CHANGELOG_PR_BAD}"
fi
if [ -n "$EXISTING_LOCAL_GATES_BAD" ]; then
  fail "reviewer_local_gates must be true or false, got ${EXISTING_LOCAL_GATES_BAD}"
fi
# Checked here, not when Step 4 merges the required entries, so no file is copied first (#267).
if [ -n "$EXISTING_PROTECTED_PATHS_BAD" ]; then
  fail "$EXISTING_PROTECTED_PATHS_BAD"
fi

# The protected_paths outcome (#229, #332), computed once from the config Step 4 writes (the
# project's, else the template's that Step 3 copies): Step 4 writes it and prints the report,
# and --dry-run prints the same report (#344), so the two cannot drift.
PROTECTED_SOURCE="$CONFIG_PATH"
if [ "$PRIOR_CONFIG" = false ]; then
  PROTECTED_SOURCE="${TEMPLATE_DIR}/.agents/config.json"
fi
# A template value of the wrong shape stops the run here, before any write, with a one-line
# message naming the value and its file (#380); the output is captured before it is evaluated.
if ! PROTECTED_PATHS="$(python3 -I - "$PROTECTED_SOURCE" "${TEMPLATE_DIR}/scripts/agent_merge.py" \
  "${TEMPLATE_DIR}/.agents/config.json" "$MIGRATIONS" "$EXISTING_VERSION" "$TEMPLATE_VERSION" \
  << 'PY'
import ast, os, shlex
exec(os.environ["INSTALL_PY_HELPERS"])
config_path, helper, template_config, migrations, installed, template_version = sys.argv[1:7]
config = json.load(open(config_path, encoding="utf-8"))
report = []

# Required protected paths (#229): the merge helper's REQUIRED_PROTECTED_PATHS is the one list.
# Its DEFAULT_PROTECTED_PATHS, the fallback for a config without the key, also holds the entries
# below that the #332 step adds only to an earlier default list (#343).
# Install and update add each missing entry after the project's own, and say so; an entry that
# differs only by a trailing slash or a leading ./ takes the required spelling in place.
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
    return list(helper_literal("REQUIRED_PROTECTED_PATHS", lambda value: paths(value) and value,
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
# Default protected paths (#332): the template config's list. A list equal, in any order, to an
# earlier template default (the helper's EARLIER_DEFAULT_PROTECTED_PATHS, read after the #229
# step) is one the project never changed: it gains the missing default entries after its own.
# Both sides are compared without the required entries (#769): the #229 step adds a newly
# required entry first, and an earlier default never held it.
# Any other list (an entry of the project's own, or a default entry left out) is kept as it is,
# and the installer names the default entries it lacks (template ADR 0028) that a release newer
# than the project's template_version added: the update to that version named the older ones,
# so an entry the project left out on purpose is not named again (#383). An unknown version, or
# an entry without a release in the table, names every missing entry.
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
                      f"protects {', '.join(newer)}: add them to protected_paths so that only "
                      "the maintainer merges changes to them")
print(f"PROTECTED_PATHS_JSON={shlex.quote(json.dumps(protected))}")
print(f"PROTECTED_PATHS_REPORT={shlex.quote(chr(10).join(report))}")
PY
)"; then
  exit 1
fi
eval "$PROTECTED_PATHS"

# ─── Step 2b: Report what the update changes beyond the template's code (#295) ─
# Still no writes. Locally edited template files: a file whose SHA-256 differs from the one
# .agents/template-manifest.json recorded when it was installed was edited in the project.
# One that already equals what this version writes is not reported: nothing would be lost.
MANIFEST_REL=".agents/template-manifest.json"
PLANNED_FILES="$(planned_files)"
export PLANNED_FILES
LOCAL_EDITS="$(python3 -I - "$TARGET_DIR" "$MANIFEST_REL" "$PROJECT_SYNC_SCHEDULE" \
  "$PROJECT_SYNC_BRANCH" "$GROK_RULE" << 'PY'
import hashlib, json, os, shlex, sys
exec(os.environ["INSTALL_PY_HELPERS"])
target, manifest_rel, schedule, branch, grok_rule = sys.argv[1:6]
manifest_path = os.path.join(target, manifest_rel)
if not os.path.isfile(manifest_path):
    print("MANIFEST_FOUND=n MANIFEST_VERSION='' EDITED_FILES=() EDITED_COUNT=0")
    print("GROK_RULE_RECORDED=n")
    sys.exit(0)
try:
    manifest = json.load(open(manifest_path, encoding="utf-8"))
    recorded = manifest["files"]
except (ValueError, KeyError, TypeError) as error:
    sys.exit(f"Error: {manifest_rel} is not a template manifest ({error}); delete it to update "
             f"without the local-edit check; no files were changed.")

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
PY
)"
eval "$LOCAL_EDITS"
# The Grok Build adapter rule a project wrote itself (#1391): Sprint 79c's sync check let a
# project hold its own .grok/rules/grok-adapter.md before the installer shipped one. A rule the
# manifest does not record as installed, and that differs from the template's (the one version
# its history holds), is the project's: Step 3 keeps it, and the manifest does not record it.
# A recorded copy is checked as the other template files are, above.
GROK_RULE_OWN=false
case " ${LISTED_RUNTIMES} " in
  *" grok "*)
    if [ "$GROK_RULE_RECORDED" = n ] && [ -f "${TARGET_DIR}/${GROK_RULE}" ] \
        && ! cmp -s "${TARGET_DIR}/${GROK_RULE}" "${TEMPLATE_DIR}/${GROK_RULE}"; then
      GROK_RULE_OWN=true
    fi
    ;;
esac
# $1 is the verb: Kept, or Would keep in a dry run.
grok_rule_notice() {
  warn "$1 ${GROK_RULE}: ${MANIFEST_REL} does not record it as installed and it differs from" \
    "the template's Grok Build adapter rule, so it is the project's own. To take the template's," \
    "move what the project wrote to another .grok/rules/*.md file (Grok Build loads each whole)," \
    "delete this one, and rerun the update."
}
# Named after the version the edited files were installed with.
BACKUP_REL=".agents/update-backup/${MANIFEST_VERSION:-${EXISTING_VERSION}}"
if [ "$MANIFEST_FOUND" = n ] && [ "$PRIOR_CONFIG" = true ]; then
  echo ""
  warn "No ${MANIFEST_REL} (installed before template v0.18.0): this update could not check for" \
    "local edits to template files and overwrites them. It writes the manifest, so the next update checks."
fi
if [ "$EDITED_COUNT" -gt 0 ]; then
  echo ""
  warn "Locally edited template files (changed since v${MANIFEST_VERSION} was installed):"
  for file in "${EDITED_FILES[@]}"; do
    echo "  ${file}"
  done
  if [ "$FORCE" = true ]; then
    info "--force: each is overwritten; the project's copy is kept as ${BACKUP_REL}/<path>."
  elif [ "$DRY_RUN" = true ]; then
    warn "The update would stop here: rerun with --force to overwrite them, keeping the project's" \
      "copies in ${BACKUP_REL}/."
  else
    fail "the update would overwrite the ${EDITED_COUNT} locally edited template file(s) listed above." \
      "Carry the changes over (or upstream them), then rerun with --force, which keeps the project's" \
      "copies in ${BACKUP_REL}/"
  fi
fi

# The root VERSION earlier versions copied into the project (#511, template ADR 0049): an
# untouched copy, holding the template version the manifest recorded, is removed in Step 3; any
# other content is the project's and stays. Computed here so --dry-run reports it too.
VERSION_FILE_ACTION=""
if [ -f "${TARGET_DIR}/VERSION" ] && [ "$PRIOR_CONFIG" = true ]; then
  VERSION_FILE_ACTION=keep
  VERSION_FILE_REASON="its content is not the template version the manifest recorded, so it is"
  VERSION_FILE_REASON+=" the project's; the template no longer installs one (template ADR 0049)."
  if [ "$MANIFEST_FOUND" = n ]; then
    VERSION_FILE_REASON="no ${MANIFEST_REL} records the template version it was installed with, so"
    VERSION_FILE_REASON+=" it is left as the project's; delete it if it holds the template's"
    VERSION_FILE_REASON+=" version (template ADR 0049)."
  elif [ "$(tr -d '[:space:]' < "${TARGET_DIR}/VERSION")" = "$MANIFEST_VERSION" ]; then
    VERSION_FILE_ACTION=remove
    VERSION_FILE_REASON="it holds v${MANIFEST_VERSION}, the template version the manifest recorded;"
    VERSION_FILE_REASON+=" .agents/config.json → template_version records it (template ADR 0049)."
  fi
fi
if [ "$DRY_RUN" = true ] && [ -n "$VERSION_FILE_ACTION" ]; then
  echo ""
  info "Would ${VERSION_FILE_ACTION} VERSION: ${VERSION_FILE_REASON}"
fi

# Files the template no longer ships or writes (#1391), from scripts/install_migrations.json:
# retired_files, removed when the manifest records them as they are now, and cursor_removal,
# the Cursor files removed with Cursor support (template ADR 0071) when they are as a template
# version shipped them. `plan` reads the project before Step 3 rewrites the manifest and prints
# one `<action>\t<kind>\t<path>` line per file: remove (cursor, retired), keep (hooks, rule,
# agents: what Grok Build reads from it; changed, unrecorded: a retired file), link (a
# symbolic link in its path, never followed), rmdir (a listed directory, removed when left
# empty). `apply` takes those lines in RETIRED_PLAN, deletes, and prints removed lines.
retired_files() {
  python3 -I - "$1" "$MIGRATIONS" "$TARGET_DIR" "$MANIFEST_REL" << 'PY'
import hashlib, json, os, sys
exec(os.environ["INSTALL_PY_HELPERS"])
mode, migrations, target, manifest_rel = sys.argv[1:5]

def linked(rel):
    prefix = target
    for part in rel.rstrip("/").split("/"):
        prefix = os.path.join(prefix, part)
        if os.path.islink(prefix):
            return True
    return False

if mode == "apply":
    for line in os.environ["RETIRED_PLAN"].splitlines():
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
PY
}

# The update's message for each line of retired_files: $1 and $2 are the verbs (Removed and
# Kept; Would remove and Would keep in a dry run), $3 the lines.
retired_messages() {
  local removed="$1" kept="$2" action kind rel
  local cursor="Cursor support is removed (template ADR 0071)"
  local differs="${cursor}, but the file differs from each version the template shipped."
  local retired="the template no longer ships it"
  while IFS=$'\t' read -r action kind rel; do
    case "${action} ${kind}" in
      "remove cursor"|"removed cursor") success "${removed} ${rel}: ${cursor}, and the file" \
        "is as a template version shipped it." ;;
      "remove retired"|"removed retired") success "${removed} ${rel}: ${retired}, and the" \
        "project had not changed it." ;;
      "keep hooks") warn "${kept} ${rel}: ${differs} Grok Build still runs its hooks in a" \
        "trusted project while [compat.cursor] hooks is on, the default (Grok Build user guide" \
        "05-configuration.md:400, 10-hooks.md:73), and an entry that runs the removed Cursor" \
        "adapter fails, blocking each call it matches when it sets failClosed: move the hooks" \
        "the project still needs to .grok/hooks/, then delete the file." ;;
      "keep rule") warn "${kept} ${rel}: ${differs} Grok Build loads the text of an" \
        "alwaysApply rule in every session while [compat.cursor] rules is on, the default (Grok" \
        "Build user guide 12-project-rules.md:44, 05-configuration.md:397), so its sessions" \
        "still read this removed adapter text: move what the project added to .grok/rules/," \
        "then delete the file." ;;
      "keep agents") warn "${kept} ${rel}: ${cursor}, and the file is not a version the" \
        "template generated. The Grok Build user guide documents no reading of a project's" \
        ".cursor/agents/ (its [compat.cursor] agents setting scans ~/.cursor/," \
        "05-configuration.md:398), so nothing reads it now: delete it." ;;
      "keep changed") warn "${kept} ${rel}: ${retired}, but the project changed it since it" \
        "was installed: delete it unless the project still uses it." ;;
      "keep unrecorded") warn "${kept} ${rel}: ${retired}, and ${MANIFEST_REL} does not" \
        "record it as installed: delete it unless the project still uses it." ;;
      "link -") warn "${kept} ${rel}: a symbolic link is in its path, which the installer" \
        "never follows (it may lead out of the project): delete it yourself unless the project" \
        "still uses it." ;;
    esac
  done <<< "$3"
}
RETIRED_PLAN="$(retired_files plan)"
if [ "$DRY_RUN" = true ] && [ -n "$RETIRED_PLAN" ]; then
  echo ""
  retired_messages "Would remove" "Would keep" "$RETIRED_PLAN"
fi

# Plan-dependent manual steps. The installer cannot read repository variables offline, so this
# is a reminder: a plan without rulesets has no environments either (setup Step 5b).
MANUAL_STEP=false
if [ "$EXISTING_RULESETS" = '"unavailable"' ] && [ "$WITH_PROJECT_SYNC" = true ]; then
  MANUAL_STEP=true
fi
print_manual_steps() {
  if [ "$MANUAL_STEP" = true ]; then
    warn "Manual step: rulesets is unavailable (a plan without environments), so project sync needs" \
      "the repository variable PROJECT_SYNC_ENVIRONMENT=none (setup Step 5b). If it is not set yet, run:"
    echo "    gh variable set PROJECT_SYNC_ENVIRONMENT --body none"
  fi
}
print_manual_steps

# Project test modules that import or patch a template test by name (#297): an update that
# renames the template test breaks them, so the maintainer checks them after updating.
TEST_REFERENCES="$(python3 -I - "$TEMPLATE_DIR" "$TARGET_DIR" << 'PY'
import ast, glob, json, os, re, sys
template, target = sys.argv[1:3]
tests = ".agents/policy/tests"
shipped = {line.split("\t")[0] for line in os.environ["PLANNED_FILES"].splitlines()}
# A template test an earlier version shipped (and this one no longer does) is not the project's.
manifest = os.path.join(target, ".agents", "template-manifest.json")
if os.path.isfile(manifest):
    shipped.update(json.load(open(manifest, encoding="utf-8"))["files"])
names = set()
for path in glob.glob(os.path.join(template, tests, "*.py")):
    stem = os.path.splitext(os.path.basename(path))[0]
    if stem.startswith("test_"):
        names.add(stem)
    tree = ast.parse(open(path, encoding="utf-8").read())
    names.update(node.name for node in tree.body if isinstance(node, ast.ClassDef))
for path in sorted(glob.glob(os.path.join(target, tests, "*.py"))):
    rel = os.path.relpath(path, target)
    if rel in shipped:
        continue
    text = open(path, encoding="utf-8", errors="replace").read()
    used = sorted(n for n in names if re.search(rf"\b{re.escape(n)}\b", text))
    if used:
        print(f"  {rel} ({', '.join(used)})")
PY
)"
if [ -n "$TEST_REFERENCES" ]; then
  warn "Project test modules that use template tests by name: a renamed template test breaks" \
    "them, so check them after the update (setup Step 5d):"
  echo "$TEST_REFERENCES"
fi

# A project-setup step that depends on the pull_request event (#577, template ADR 0055): the
# pull_request run skips on PRs whose head a push run covers, so such a step no longer runs on
# those PRs. Read-only, and computed here so --dry-run reports it too.
if [ "$PRIOR_CONFIG" = true ] && [ -d "${TARGET_DIR}/.github/actions/project-setup" ]; then
  if PULL_REQUEST_LINES="$(cd "$TARGET_DIR" && grep -rnI "pull_request" .github/actions/project-setup)"; then
    echo ""
    warn "The project's CI setup action refers to pull_request events. Since v0.24.0 the" \
      "pull_request run skips on PRs whose head is dev, main, or feat/sprint-* (the push run" \
      "gates them, template ADR 0055), so a step guarded by github.event_name == 'pull_request'" \
      "no longer runs on those PRs: move it to a project workflow, or guard it on the push too:"
    while IFS= read -r line; do echo "  ${line}"; done <<< "$PULL_REQUEST_LINES"
  elif [ $? -gt 1 ]; then
    warn "Could not read .github/actions/project-setup/ to check it for pull_request events."
  fi
fi

# The retired release_tag_pattern (#456, template ADR 0041): the notice Step 4 prints, computed
# here so --dry-run reports it too. A new install has no such key.
RETIRED_PATTERN_NOTICE=""
if [ -f "$CONFIG_PATH" ]; then
  RETIRED_PATTERN_NOTICE="$(python3 -I - "$CONFIG_PATH" << 'PY'
import json, sys
pattern = json.load(open(sys.argv[1], encoding="utf-8")).get("release_tag_pattern")
if pattern == "release-dash":
    print("Notice: release_tag_pattern removed: release tags now carry the milestone title,"
          " M<nn> — <Description> (vX.Y.Z), in place of Release vX.Y.Z — <description>"
          " (template ADR 0041); existing tags keep their messages.")
elif pattern is not None:
    print("Notice: release_tag_pattern removed: the milestone title, M<nn> — <Description>"
          " (vX.Y.Z), is the one release tag message (template ADR 0041).")
PY
)"
fi

# The retired ci_runs_on (#466, template ADR 0044): the Quality Gate's runner is the repository
# variable CI_RUNS_ON, so the notice names the gh command that keeps the project's runner.
# Computed here so --dry-run reports it too. A new install has no such key.
RETIRED_RUNNER_NOTICE=""
if [ -f "$CONFIG_PATH" ]; then
  RETIRED_RUNNER_NOTICE="$(python3 -I - "$CONFIG_PATH" "$GITHUB_REPO" << 'PY'
import json, shlex, sys
config = json.load(open(sys.argv[1], encoding="utf-8"))
# Without a configured repository, a placeholder the maintainer replaces.
repo = shlex.quote(sys.argv[2].strip()) if sys.argv[2].strip() else "<owner/repo>"
if "ci_runs_on" in config:
    runner = config["ci_runs_on"]
    if runner in (None, "", "ubuntu-latest"):
        print("Warning: ci_runs_on removed: the Quality Gate runs on the repository variable"
              " CI_RUNS_ON, else ubuntu-latest, as before (template ADR 0044); no variable is"
              " needed.")
    else:
        spec = json.dumps(runner)
        print("Warning: ci_runs_on removed: the Quality Gate runs on the repository variable"
              f" CI_RUNS_ON, else ubuntu-latest (template ADR 0044). To keep {spec}, run:")
        print(f"  gh variable set CI_RUNS_ON --repo {repo} --body {shlex.quote(spec)}")
PY
)"
fi

# The model map and unit tiers (#1357): an update never changes a project's model_routing, so
# it offers what the template's block holds now. With routing on and no models map, the router
# prints model: unmapped, so the notice prints the template's map and the command that adds it;
# a unit still on its earlier template tier is named with the tier the template now ships.
# Report only, computed here so --dry-run reports it too.
MODEL_ROUTING_NOTICE=""
if [ -f "$CONFIG_PATH" ]; then
  MODEL_ROUTING_NOTICE="$(python3 -I - "$CONFIG_PATH" "${TEMPLATE_DIR}/.agents/config.json" << 'PY'
import json, shlex, sys
own = json.load(open(sys.argv[1], encoding="utf-8")).get("model_routing")
template = json.load(open(sys.argv[2], encoding="utf-8")).get("model_routing") or {}
# The unit tiers the template shipped before it moved them to its current ones (#1357).
EARLIER_TIERS = {"integrate": "balanced", "rereview": "balanced"}
if isinstance(own, dict):
    models = template.get("models")
    if own.get("enabled") is True and "models" not in own and isinstance(models, dict):
        print("Notice: model_routing.models is missing: with routing on, the router prints"
              " model: unmapped and a launched role needs --model (#1357). The template's map:")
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
            print(f"Notice: model_routing.units.{unit} keeps tier {earlier}, the earlier template"
                  f" default; the template default is now {new} (#1357). The update changes"
                  " no value: set it in .agents/config.json to follow.")
PY
)"
fi

if [ "$DRY_RUN" = true ]; then
  if [ -n "$RETIRED_PATTERN_NOTICE" ]; then
    echo ""
    info "release_tag_pattern would be removed from .agents/config.json (Step 4 would print):"
    echo "$RETIRED_PATTERN_NOTICE"
  fi
  if [ -n "$RETIRED_RUNNER_NOTICE" ]; then
    echo ""
    info "ci_runs_on would be removed from .agents/config.json (Step 4 would print):"
    echo "$RETIRED_RUNNER_NOTICE"
  fi
  if [ -n "$PROTECTED_PATHS_REPORT" ]; then
    echo ""
    info "protected_paths in .agents/config.json (Step 4 would write):"
    echo "$PROTECTED_PATHS_REPORT"
  fi
  if [ "$GROK_RULE_OWN" = true ]; then
    echo ""
    grok_rule_notice "Would keep"
  fi
  if [ -n "$MODEL_ROUTING_NOTICE" ]; then
    echo ""
    echo "$MODEL_ROUTING_NOTICE"
  fi
  echo ""
  info "Dry run: the report above is complete; no files were written."
  if [ -n "$RETIRED_RUNNER_NOTICE" ]; then
    echo ""
    echo "$RETIRED_RUNNER_NOTICE"
  fi
  exit 0
fi

# ─── Step 3: Copy / update template files ────────────────────────────────────
mkdir -p "$TARGET_DIR"
echo ""
info "Copying template files (v${TEMPLATE_VERSION})..."

# --force (#295): the project's copy of each locally edited file is kept before it is replaced.
if [ "$EDITED_COUNT" -gt 0 ]; then
  for file in "${EDITED_FILES[@]}"; do
    make_parent "${BACKUP_REL}/${file}"
    cp -p "${TARGET_DIR}/${file}" "${TARGET_DIR}/${BACKUP_REL}/${file}"
  done
fi

# The skills an update changes (#704): with no argument, one "<skill> <digest>" line per skill
# under .agents/skills/, over each file's path and content; given those lines from before the
# update, the name of each skill added, modified, or removed since, one per line.
skill_changes() {
  python3 -I - "${TARGET_DIR}/.agents/skills" "$@" << 'PY'
import hashlib, os, sys

root = sys.argv[1]
now = {}
if os.path.isdir(root):
    for name in sorted(os.listdir(root)):
        skill = os.path.join(root, name)
        if not os.path.isdir(skill):
            continue
        digest = hashlib.sha256()
        paths = sorted(os.path.join(folder, file)
                       for folder, _, files in os.walk(skill) for file in files)
        for path in paths:
            with open(path, "rb") as f:
                content = f.read()
            digest.update(os.path.relpath(path, skill).encode() + b"\0")
            digest.update(hashlib.sha256(content).digest())
        now[name] = digest.hexdigest()
if len(sys.argv) < 3:
    for name, digest in now.items():
        print(name, digest)
    sys.exit(0)
before = dict(line.rsplit(" ", 1) for line in sys.argv[2].splitlines() if line)
for name in sorted(set(before) | set(now)):
    if before.get(name) != now.get(name):
        print(name)
PY
}
SKILLS_BEFORE=""
if [ "$UPDATE_ONLY" = true ]; then
  SKILLS_BEFORE="$(skill_changes)"
fi

for tree in "${TEMPLATE_TREES[@]}"; do
  copy_tree "$tree"
done
for file in "${TEMPLATE_FILES[@]}"; do
  copy_file "$file"
done
FRESH_CONFIG=false
if [ ! -f "$CONFIG_PATH" ]; then
  copy_file ".agents/config.json"
  FRESH_CONFIG=true
fi
chmod +x "${TARGET_DIR}/scripts/install.sh" "${TARGET_DIR}/scripts/sync-claude-skills.sh" \
  "${TARGET_DIR}/scripts/pr_checks.py" "${TARGET_DIR}/scripts/pr_wait.py" \
  "${TARGET_DIR}/scripts/agent_launch.py" \
  "${TARGET_DIR}/scripts/tip_status.py" \
  "${TARGET_DIR}/scripts/agent_merge.py" "${TARGET_DIR}/scripts/agent_watch.py" \
  "${TARGET_DIR}/scripts/agent_threads.py" "${TARGET_DIR}/scripts/agents_clean.py" \
  "${TARGET_DIR}/scripts/rebase_ticket.py" "${TARGET_DIR}/scripts/review_delta.py" \
  "${TARGET_DIR}/scripts/review_base.py" "${TARGET_DIR}/scripts/model_route.py" \
  "${TARGET_DIR}/scripts/governance_check.py" "${TARGET_DIR}/scripts/sprint_sync.py" \
  "${TARGET_DIR}/scripts/sprint_preflight.py" \
  "${TARGET_DIR}/scripts/sprint_issues.py" "${TARGET_DIR}/scripts/sprint_integrate.py" \
  "${TARGET_DIR}/scripts/release_tag.py" \
  "${TARGET_DIR}/scripts/release_notes.py" "${TARGET_DIR}/scripts/release_publish.py" \
  "${TARGET_DIR}/scripts/agent_records.py" "${TARGET_DIR}/scripts/triage_issue.py" \
  "${TARGET_DIR}/scripts/flow_metrics.py" "${TARGET_DIR}/scripts/owns_trace.py" \
  "${TARGET_DIR}/scripts/ci_tools.sh"

# Project-owned CI setup (template ADR 0009): a Rust workspace gets the Rust setup action once;
# after that the file is the project's, and updates never touch it.
PROJECT_SETUP="${TARGET_DIR}/.github/actions/project-setup/action.yml"
if [ -f "${TARGET_DIR}/Cargo.toml" ] && [ ! -e "$PROJECT_SETUP" ]; then
  mkdir -p "$(dirname "$PROJECT_SETUP")"
  cp "${TEMPLATE_DIR}/components/project-setup/rust/action.yml" "$PROJECT_SETUP"
  success "Created .github/actions/project-setup/action.yml (Rust build cache and gate tools)."
fi

# The project files of RUNTIME_TABLE (#745): the hook files of Neo (.neo/config.toml, #587)
# and Grok Build (#590), which run the command policy through their adapters, copied with
# .agents/policy above. Each is the project's: written on an install or update only when
# absent and only for a runtime that runtimes lists, never overwritten, and never written
# through a link in its path.
no_link_in() {
  local prefix="" part
  local -a parts
  IFS='/' read -ra parts <<< "$1"
  for part in "${parts[@]}"; do
    prefix="${prefix:+${prefix}/}${part}"
    if [ -L "${TARGET_DIR}/${prefix}" ]; then
      return 1
    fi
  done
}
while read -r runtime kind rel; do
  case " ${LISTED_RUNTIMES} " in
    *" ${runtime} "*) ;;
    *) continue ;;
  esac
  if [ "$kind" != project ] || [ ! -f "${TEMPLATE_DIR}/${rel}" ] \
      || [ -e "${TARGET_DIR}/${rel}" ] || ! no_link_in "$rel"; then
    continue
  fi
  case "$runtime" in
    neo) hint="the command policy runs once you run \`neo trust\`" ;;
    grok) hint="Grok Build runs the command policy and the stop gate after /hooks-trust" ;;
    *) hint="${runtime} reads it" ;;
  esac
  make_parent "$rel"
  cp "${TEMPLATE_DIR}/${rel}" "${TARGET_DIR}/${rel}"
  success "Created ${rel} (${hint})."
done <<< "$RUNTIME_TABLE"

# The Grok Build adapter rule (GROK_RULE above), refreshed for a project that lists grok.
case " ${LISTED_RUNTIMES} " in
  *" grok "*)
    if ! no_link_in "$GROK_RULE"; then
      warn "Skipped ${GROK_RULE}: a symbolic link is in its path, which the installer never" \
        "follows (it may lead out of the project); replace it with a real directory to get the" \
        "Grok Build adapter rule."
    elif [ "$GROK_RULE_OWN" = true ]; then
      grok_rule_notice "Kept"
    else
      copy_file "$GROK_RULE"
    fi
    ;;
esac

# The project's .grok/hooks/policy.json gets each template hook entry it lacks (#1213), such
# as the file-tool entry that runs adapter_grok.py file-tools: an entry whose handler commands
# the project's copy of that event does not run is appended, and every other hook, the
# project's own included, stays as it is; a file from before #1127 so gains the SubagentStart,
# SubagentStop and Stop entries that run gate_on_stop.py. A file that cannot be read, or that
# holds an entry whose "hooks" is not a list, is left alone, and the notice names the entries
# to add. Grok Build runs the new entry after /hooks-trust.
# An entry the template changed (#1379) is first brought to the template's form when it equals
# one of the template's earlier forms of it exactly (EARLIER, read from the file's git history),
# in place; one that runs the same command in a form of the project's own is kept, and when it
# is not fail-closed (a handler without "failClosed": true, or a matcher without each of the
# template's tool names) the notice names it and the template's entry.
GROK_HOOKS=".grok/hooks/policy.json"
case " ${LISTED_RUNTIMES} " in
  *" grok "*)
    if [ -f "${TARGET_DIR}/${GROK_HOOKS}" ] && [ -f "${TEMPLATE_DIR}/${GROK_HOOKS}" ] \
        && no_link_in "$GROK_HOOKS"; then
      GROK_HOOKS_RESULT="$(python3 -I - "${TEMPLATE_DIR}/${GROK_HOOKS}" \
        "${TARGET_DIR}/${GROK_HOOKS}" << 'PY'
import json, sys
template_path, project_path = sys.argv[1:3]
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

# The command entry from #590 until #1177 made it fail closed on every tool that runs a command,
# the file-tool entry from #1213 until #1384 added Delete and CallDynamicTool to its matcher,
# and both ran the adapter from the workspace root until #1385 anchored them on
# AGENTS_HOOK_ROOT, so that a launched role runs the main checkout's adapter. Each entry names
# the commands it has run (ALIASES) and each earlier form with the change an update makes to
# it; a project entry running any of those commands is the template's entry for the added
# check below, so an edited one is never doubled.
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
    news = [e for e in template.get(event, []) if commands([e]) and commands([e]) <= set(aliases)]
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
PY
)"
      while IFS= read -r GROK_HOOKS_LINE; do
        case "$GROK_HOOKS_LINE" in
          "upgraded matcher "*) success "Updated in ${GROK_HOOKS}: ${GROK_HOOKS_LINE#upgraded matcher }, with" \
            "the template's matcher (Grok Build runs it after /hooks-trust)." ;;
          "upgraded failclosed "*) success "Updated in ${GROK_HOOKS}: ${GROK_HOOKS_LINE#upgraded failclosed }, with" \
            "\"failClosed\": true, the template's form (Grok Build runs it after /hooks-trust)." ;;
          "upgraded anchored "*) success "Updated in ${GROK_HOOKS}: ${GROK_HOOKS_LINE#upgraded anchored }, with" \
            "the template's command, which runs the adapter under AGENTS_HOOK_ROOT when it is set" \
            "(Grok Build runs it after /hooks-trust)." ;;
          added*) success "Added to ${GROK_HOOKS}: ${GROK_HOOKS_LINE#added } (Grok Build runs it after /hooks-trust)." ;;
          edited*) warn "${GROK_HOOKS}: ${GROK_HOOKS_LINE#edited }" ;;
          unreadable*) warn "${GROK_HOOKS} cannot be read as Grok hooks and stays as it is. Its" \
            "\"hooks\" should hold the template's entries: ${GROK_HOOKS_LINE#unreadable }" ;;
        esac
      done <<< "$GROK_HOOKS_RESULT"
    fi
    ;;
esac

if [ "$STARTER_MAKEFILE" = true ]; then
  cp "${TEMPLATE_DIR}/components/starter-makefile/Makefile" "${TARGET_DIR}/Makefile"
  success "Installed a starter Makefile (lint and test targets; add your language's commands)."
fi

# .gitignore: the template owns only the marked block; every other line belongs to the project.
# The block is replaced in place, so project rules after it keep overriding it; the check
# after Step 4 stops on a project rule that hides a shipped file (#228).
python3 -I - "${TARGET_DIR}/.gitignore" << 'PY'
import os, sys
path = sys.argv[1]
start = "# >>> agent-orchestration template >>>"
end = "# <<< agent-orchestration template <<<"
block = "\n".join([
    start,
    "# Managed by scripts/install.sh; edits between these markers are replaced on update.",
    "# Ephemeral agent state (never commit; CI rejects tracked files here).",
    ".agents/memory/",
    "docs/tasks/",
    "docs/research/",
    "docs/drafts/",
    "__pycache__/",
    "*.py[cod]",
    "# Per-user runtime permissions (Claude Code); never shared through git.",
    ".claude/settings.local.json",
    "# Parallel agent sessions and subagents work in worktrees here (Claude Code).",
    ".claude/worktrees/",
    "# Worktrees of role sessions scripts/agent_launch.py starts (template ADR 0063).",
    ".agents/worktrees/",
    "# Shipped template code: a project lib/ rule (GitHub's Python .gitignore) must not hide it.",
    "!scripts/lib/",
    "# The project's copies of template files an update overwrote with --force (#295).",
    ".agents/update-backup/",
    "# Agent session and policy decision records (#584), summarised by scripts/agent_records.py.",
    ".agents/state/",
    end,
]) + "\n"
text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
if start in text and end in text:
    before, rest = text.split(start, 1)
    # Only the newline that ends the block: a blank line after it is the project's (#267).
    after = rest.split(end, 1)[1]
    after = after[1:] if after.startswith("\n") else after
    text = before + block + after
else:
    text = text + ("\n" if text and not text.endswith("\n") else "") + ("\n" if text else "") + block
with open(path, "w", encoding="utf-8") as f:
    f.write(text)
PY

# Optional project board sync (template ADR 0006): its files move from components/ into .github/.
if [ "$WITH_PROJECT_SYNC" = true ]; then
  mkdir -p "${TARGET_DIR}/.github/workflows" "${TARGET_DIR}/.github/scripts/tests"
  # The schedule block comes from project_sync_schedule (#230) and the PR trigger's branch
  # filter from integration_branch (#551); the rest ships as is.
  python3 -I - "${SYNC_COMPONENT}/project-sync.yml" "${TARGET_DIR}/${SYNC_WORKFLOW}" \
    "$PROJECT_SYNC_SCHEDULE" "$PROJECT_SYNC_BRANCH" << 'PY'
import os, sys
exec(os.environ["INSTALL_PY_HELPERS"])
source, target, schedule, branch = sys.argv[1:5]
text = open(source, encoding="utf-8").read()
for block, name in (("  schedule:\n    - cron: '17 * * * *'\n", "default schedule block"),
                    ("    branches: [dev, 'feat/sprint-*']\n", "default branch filter")):
    if text.count(block) != 1:
        sys.exit(f"Error: {source} must hold its {name} once.")
with open(target, "w", encoding="utf-8") as f:
    f.write(sync_workflow(text, schedule, branch))
PY
  for pair in "${SYNC_FILES[@]}"; do
    cp "${SYNC_COMPONENT}/${pair#*=}" "${TARGET_DIR}/${pair%%=*}"
  done
  success "Installed the project board sync component."
fi

# The template manifest (#295): the version and a SHA-256 of each template-owned file just
# installed, so the next update can tell a local edit from the shipped file.
# A Grok rule the project wrote itself (GROK_RULE_OWN) is not recorded, so the next update keeps
# it too.
NOT_RECORDED=""
if [ "$GROK_RULE_OWN" = true ]; then
  NOT_RECORDED="$GROK_RULE"
fi
python3 -I - "$TARGET_DIR" "$MANIFEST_REL" "$TEMPLATE_VERSION" "$NOT_RECORDED" << 'PY'
import hashlib, json, os, sys
target, manifest_rel, version, unrecorded = sys.argv[1:5]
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
PY

# .claude/settings.json may hold project customizations: merge template hooks and
# permission rules into it instead of overwriting.
python3 -I - "${TEMPLATE_DIR}/.claude/settings.json" "${TARGET_DIR}/.claude/settings.json" "$CONFIG_PATH" << 'PY'
import json, os, sys
template_path, target_path, config_path = sys.argv[1], sys.argv[2], sys.argv[3]
template = json.load(open(template_path, encoding="utf-8"))
target = json.load(open(target_path, encoding="utf-8")) if os.path.exists(target_path) else {}
# Template rules the project exempted on purpose (template ADR 0009) are not added back.
config = json.load(open(config_path, encoding="utf-8")) if os.path.exists(config_path) else {}
exempted = set(config.get("permission_exemptions") or [])

perms = target.setdefault("permissions", {})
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
    known = {h.get("command") for e in current for h in e.get("hooks", []) if isinstance(h, dict)}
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

os.makedirs(os.path.dirname(target_path), exist_ok=True)
with open(target_path, "w", encoding="utf-8") as f:
    json.dump(target, f, indent=2)
    f.write("\n")
PY

"${TARGET_DIR}/scripts/sync-claude-skills.sh" --root "$TARGET_DIR"

# Remove components retired in v0.3.0 (template ADR 0004).
LEGACY_GUARD="${TARGET_DIR}/.agents/scripts/tool-guard.py"
if [ -f "$LEGACY_GUARD" ]; then
  rm "$LEGACY_GUARD"
  rmdir "${TARGET_DIR}/.agents/scripts" 2> /dev/null || warn ".agents/scripts/ kept: it contains non-template files."
  success "Removed legacy .agents/scripts/tool-guard.py (replaced by .agents/policy/)."
fi
# Replaced by the per-mode rulesets in v0.7.0 (template ADR 0008).
if [ -f "${TARGET_DIR}/.agents/rulesets/stable-release.json" ]; then
  rm "${TARGET_DIR}/.agents/rulesets/stable-release.json"
  success "Removed .agents/rulesets/stable-release.json (replaced by protected-branches.json)."
fi
if [ -f "${TARGET_DIR}/.agents/memory/circuit_breaker_state.json" ]; then
  rm "${TARGET_DIR}/.agents/memory/circuit_breaker_state.json"
fi
# The root VERSION copy earlier versions installed (template ADR 0049), decided in Step 2b.
if [ "$VERSION_FILE_ACTION" = remove ]; then
  rm "${TARGET_DIR}/VERSION"
  success "Removed VERSION: ${VERSION_FILE_REASON}"
elif [ "$VERSION_FILE_ACTION" = keep ]; then
  info "Kept VERSION: ${VERSION_FILE_REASON}"
fi
# The retired template files and the Cursor files (#1391), planned in Step 2 before the
# manifest was rewritten; after the sync run, so nothing that run writes is judged.
if [ -n "$RETIRED_PLAN" ]; then
  RETIRED_DONE="$(RETIRED_PLAN="$RETIRED_PLAN" retired_files apply)"
  retired_messages "Removed" "Kept" "$RETIRED_DONE"
fi

success "Template files installed."

# ─── Step 4: Write .agents/config.json ───────────────────────────────────────
echo ""
info "Writing .agents/config.json..."

# Values pass through the environment and are serialized by json.dump, so quotes and
# backslashes in commands cannot corrupt the file. Existing keys (forbidden_patterns,
# git_scopes, custom keys) are preserved.
export PROJECT_NAME PROJECT_PREFIX GITHUB_REPO GITHUB_PROJECT TEST_CMD COVERAGE_CMD \
  COVERAGE_THRESHOLD LINT_CMD INT_TEST_CMD VRAM_LIMIT STOP_GATE TEMPLATE_VERSION PROJECT_NUMBER \
  FRESH_CONFIG MIGRATED_JSON PROTECTED_PATHS_JSON PROTECTED_PATHS_REPORT RETIRED_PATTERN_NOTICE \
  RETIRED_RUNNER_NOTICE RUNTIME
python3 -I - "$CONFIG_PATH" << 'PY'
import json, os, sys
path = sys.argv[1]
config = json.load(open(path, encoding="utf-8"))
env = os.environ

def number(value, kind):
    value = value.strip()
    return kind(value) if value else None

updates = {
    "_comment": f"Agent orchestration config for {env['PROJECT_NAME']}. Generated by install.sh.",
    "template_version": env["TEMPLATE_VERSION"],
    "project_name": env["PROJECT_NAME"],
    "project_prefix": env["PROJECT_PREFIX"],
    "github_repo": env["GITHUB_REPO"],
    "github_project_name": env["GITHUB_PROJECT"] or None,
    "test_command": env["TEST_CMD"],
    "coverage_command": env["COVERAGE_CMD"],
    "coverage_threshold": number(env["COVERAGE_THRESHOLD"], int),
    "lint_command": env["LINT_CMD"],
    "integration_test_command": env["INT_TEST_CMD"],
    "stop_gate": env["STOP_GATE"].strip().lower() not in ("n", "no", "false", "0"),
    "vram_limit_gib": number(env["VRAM_LIMIT"], float),
}
config.update(updates)
# A new project starts from neutral scopes and the supervised mode, not the template
# repository's own settings.
if env["FRESH_CONFIG"] == "true":
    config["git_scopes"] = ["core", "api", "infra", "config", "scripts", "governance",
                            "changelog", "readme"]
    config["delivery_mode"] = "supervised"
    # The template copy sets provenance on; an Antigravity-only project decides below (#509).
    if env["RUNTIME"] == "antigravity":
        config.pop("verdict_provenance", None)
    # The template's own Release title name (#465) is not the project's: unset, it is the
    # GitHub repository's name with its first letter capitalised (template ADR 0039).
    config["release_title_name"] = None
    # Likewise the template's own release tag check (#456): a project turns it on itself.
    config["release_tag_check"] = False
    # And the template's own release publishing from CI (#521): a project opts in itself.
    config["release_publishing"] = "manual"
    # The template's own review_commands (pr_checks.py --local) are not the project's.
    config["review_commands"] = []
for retired in ("_placeholders", "safe_recovery_prefixes"):
    config.pop(retired, None)
# One release standard (#456, template ADR 0041): the tag message is the milestone title, so
# the setting that picked a pattern is retired. Tags already pushed are never rewritten.
config.pop("release_tag_pattern", None)
if env["RETIRED_PATTERN_NOTICE"]:
    print(env["RETIRED_PATTERN_NOTICE"])
# CI runners come from repository variables, never from committed code (#466, template ADR 0044): the notice names the CI_RUNS_ON variable that keeps the project's runner.
config.pop("ci_runs_on", None)
if env["RETIRED_RUNNER_NOTICE"]:
    print(env["RETIRED_RUNNER_NOTICE"])
# New settings answered in Step 2 (#295); the defaults below cover the rest.
for key, value in json.loads(env["MIGRATED_JSON"]).items():
    if key not in config:
        config[key] = value
        print(f"new setting: {key} = {json.dumps(value)}")
config.setdefault("forbidden_patterns", [])
# Delivery mode (template ADR 0008) replaces the agent merge switches of ADRs 0005 and 0007:
# either switch on means delegated; prototype is only ever chosen by the maintainer.
ticket_merge = config.pop("agent_ticket_merge", None) is True
sprint_merge = config.pop("agent_sprint_merge", None) is True
if "delivery_mode" not in config:
    config["delivery_mode"] = "delegated" if ticket_merge or sprint_merge else "supervised"
if sprint_merge:
    print("Warning: agent_sprint_merge removed: agent sprint merges into dev are withdrawn "
          "(template ADR 0008). The maintainer merges sprint PRs into dev.", file=sys.stderr)
if config["delivery_mode"] not in ("supervised", "delegated", "prototype"):
    sys.exit(f"Error: delivery_mode must be supervised, delegated, or prototype, "
             f"not {config['delivery_mode']!r}.")
config.setdefault("max_review_iterations", 3)
# Agents that may run only the command lines of the read-only allowlist, which judges every
# command they run, not only gh and git, and post comments (template ADRs 0013 and 0016).
config.setdefault("read_only_agents", ["reviewer"])
# Extra commands those agents may run, judged like the gates (template ADR 0016, #231).
config.setdefault("review_commands", [])
# Only these agents post REVIEW-VERDICT, and only recorded verdicts merge (template ADR 0014).
config.setdefault("review_agents", ["reviewer"])
# Antigravity reports no agent identity, so an Antigravity-only project cannot authenticate a
# verdict: provenance starts off there (#509). An existing value is kept.
if "verdict_provenance" not in config:
    config["verdict_provenance"] = env["RUNTIME"] != "antigravity"
    if not config["verdict_provenance"]:
        print("new setting: verdict_provenance = false (Antigravity alone reports no agent identity: "
              "the merge helper accepts a review verdict by its text, or the maintainer's verdict; "
              "template ADR 0014)")
# The Reviewer runs the full gates itself unless the project turns it off (template ADR 0050).
# A configured value is kept.
config.setdefault("reviewer_local_gates", True)
# The hooks record subagent sessions and policy denials unless the project turns it off (#584).
config.setdefault("agent_records", True)
# The prompt hook adds the delivery preflight line unless the project turns it off (#716).
config.setdefault("preflight_hook", True)
# The turn-budget hook warns a subagent at these fractions of its maxTurns unless the project
# sets false (#952). A configured value is kept.
config.setdefault("turn_warnings", [0.5, 0.75, 0.9])
# protected_paths (#229, #332): Step 2b computed the outcome, which --dry-run prints too.
config["protected_paths"] = json.loads(env["PROTECTED_PATHS_JSON"])
if env["PROTECTED_PATHS_REPORT"]:
    print(env["PROTECTED_PATHS_REPORT"])
# Merges while behind (template ADR 0008, amended 2026-10-19): off at 0, which keeps the
# rebase-first rule and leaves gate `tip` off. A configured value is kept.
config.setdefault("max_behind_commits", 0)
config.setdefault("max_unverified_merges", 3)
config.setdefault("shared_paths", [".agents/config.json", "Makefile"])
config.setdefault("merge_overlap_exempt", ["docs/"])
# Opt-in delivery controls (template ADR 0005): off unless the project turned them on.
config.setdefault("require_signed_commits", False)
config.setdefault("max_pr_lines", None)
# Paths that do not count against max_pr_lines (#300); [] counts every non-test file.
config.setdefault("pr_size_exclude", ["**/*.md", "docs/**"])
# How max_pr_lines counts a moved line (#1330): once, free, or twice. A configured value is kept.
config.setdefault("pr_size_moves", "once")
# PR authors whose PRs skip only the Issue Reference and PR Body Sections rows of PR Hygiene
# (template ADR 0031, #701); [] exempts no one. A configured list is kept.
config.setdefault("issue_reference_exempt_authors", [])
# The ## headings PR Hygiene requires in each PR body, in order (git-orchestration Section 5,
# #701); [] turns the check off. A configured list is kept.
config.setdefault("pr_body_sections", ["Context & Motivation", "Verification"])
# The release tag message check before a tag push (#400, git-orchestration Section 6): off
# unless the project turns it on. A configured value is kept.
config.setdefault("release_tag_check", False)
# The project name GitHub Release titles start with (#465, template ADR 0039); null takes the
# GitHub repository's name, first letter capitalised. A configured name is kept.
config.setdefault("release_title_name", None)
# The limits of the Release summary scripts/release_notes.py prints (#457, template ADR 0039);
# null is no limit. A configured value, null included, is kept.
config.setdefault("release_notes_max_bullets", 7)
config.setdefault("release_notes_max_line_length", 160)
config.setdefault("release_notes_max_lines", 15)
# Who tags and publishes a release (#521, template ADR 0052): "manual", the maintainer, unless
# the project opts in to "ci", the Release Publishing workflow. A configured value is kept; an
# update reports the new key and how to opt in from scripts/install_migrations.json.
config.setdefault("release_publishing", "manual")
# Branch prefixes of bot PRs, which agents never push to (template ADR 0031, #404); [] turns
# the policy rule off. A configured list is kept.
config.setdefault("bot_branch_prefixes", ["dependabot/", "renovate/"])
# Commit subjects (AGENTS.md §8): PR Hygiene and the merge helper fail one longer than
# commit_subject_max and warn above commit_subject_target. A configured max is kept; a max below
# the default target lowers the target to it, so the target never exceeds the max.
config.setdefault("commit_subject_max", 75)
if "commit_subject_target" not in config:
    # An invalid max (null, a string, a bool) is left for PR Hygiene to report.
    limit = config["commit_subject_max"]
    valid = isinstance(limit, int) and not isinstance(limit, bool) and limit > 0
    config["commit_subject_target"] = min(70, limit) if valid else 70
# Project extensions (template ADR 0009): the Quality Gate's timeout, the bound on its project
# setup and teardown steps (template ADR 0053), and template permission rules the project
# exempted on purpose. Its runner is a repository variable (template ADR 0044).
config.setdefault("ci_timeout_minutes", 60)
config.setdefault("ci_setup_timeout_minutes", 15)
# The most Implementers the Lead runs at once (agent-delivery Section 7): written once, a
# configured value is kept.
config.setdefault("max_parallel_implementers", 3)
config.setdefault("permission_exemptions", [])
# Project board sync (template ADR 0006) reads the board number from here.
config.setdefault("github_project_number", None)
# The board sync gives an orphan PR a ticket only once the project opts in (template ADR 0060,
# #619). A configured value is kept.
config.setdefault("project_sync_adopt_orphan_prs", False)
# The release pipeline files PR Hygiene compares between a hotfix PR's base and dev (#620,
# template ADR 0043). A configured list, with the project's own release files, is kept.
config.setdefault("release_pipeline_paths", [
    ".github/workflows/release.yml", ".github/actions/project-release/",
    "scripts/release_publish.py", "scripts/release_notes.py", "scripts/release_tag.py"])
if env["PROJECT_NUMBER"].strip():
    config["github_project_number"] = int(env["PROJECT_NUMBER"])

with open(path, "w", encoding="utf-8") as f:
    json.dump(config, f, indent=2)
    f.write("\n")
PY

python3 -I -m json.tool "$CONFIG_PATH" > /dev/null
success ".agents/config.json written and validated."
info "Delivery mode: $(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["delivery_mode"])' "$CONFIG_PATH") (template ADR 0008). Edit delivery_mode, require_signed_commits, max_pr_lines, pr_size_exclude, and pr_size_moves in .agents/config.json to change them."

# No shipped file may be ignored in the project (#228): git would keep it out of CI and of agent
# worktrees. Shipped files are the template's files under the paths it installs that the target
# holds byte for byte, plus the two it writes in place. It runs after Step 4, so it covers
# .agents/config.json and a stop never leaves the template's own config behind.
if git -C "$TARGET_DIR" rev-parse --is-inside-work-tree > /dev/null 2>&1; then
  python3 -I - "$TEMPLATE_DIR" "$TARGET_DIR" << 'PY'
import os, subprocess, sys
template, target = sys.argv[1], sys.argv[2]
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
        for folder, _, files in os.walk(os.path.join(template, root)):
            candidates += [os.path.relpath(os.path.join(folder, f), template) for f in files]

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
                            input="\0".join(paths).encode(), capture_output=True, check=False)
    if result.returncode not in (0, 1):
        sys.exit(f"Error: git check-ignore failed: {result.stderr.decode().strip()}")
    return [f for f in result.stdout.decode().split("\0") if f]

ignored = check_ignore(shipped)
if ignored:
    # -v names the rule; run it on the ignored paths only (it also reports negations).
    fields = check_ignore(ignored, "-v")
    lines = [f"  {fields[i + 3]}  ({fields[i]}:{fields[i + 1]}:{fields[i + 2]})"
             for i in range(0, len(fields), 4)]
    sys.exit("Error: the project's ignore rules hide these shipped template files, so git would "
             "keep them out of CI and agent worktrees:\n" + "\n".join(lines) + "\n"
             "Remove or narrow those rules (or add a negation after them), then run the "
             "installer again.")
PY
else
  info "Skipped the ignored-files check: ${TARGET_DIR} is not a git repository."
fi

# ─── Step 5: Create docs/ structure ──────────────────────────────────────────
echo ""
info "Creating documentation structure..."

mkdir -p "${TARGET_DIR}/docs/adr"
mkdir -p "${TARGET_DIR}/docs/tasks"
mkdir -p "${TARGET_DIR}/docs/research"
mkdir -p "${TARGET_DIR}/docs/drafts/prs"
mkdir -p "${TARGET_DIR}/docs/drafts/releases"

# CONTEXT.md stub (only if not already present)
if [ ! -f "${TARGET_DIR}/docs/CONTEXT.md" ]; then
  TODAY="$(date +%Y-%m-%d)"
  cat > "${TARGET_DIR}/docs/CONTEXT.md" << CONTEXT
# Project Context & Domain Glossary
> Last updated: ${TODAY}

## Project Overview
${PROJECT_NAME}: <One-sentence description. Update this after your first alignment session.>

## Ubiquitous Language

| Term | Definition | Example Usage |
|---|---|---|
| (add terms here as they emerge) | | |

## Abbreviations & Acronyms
| Abbreviation | Full Form |
|---|---|
CONTEXT
  success "docs/CONTEXT.md stub created."
else
  warn "docs/CONTEXT.md already exists — skipping to avoid overwriting."
fi

# docs/adr/ is the project's own decision record; the template never writes ADRs into it.
if [ ! -f "${TARGET_DIR}/docs/adr/README.md" ]; then
  cat > "${TARGET_DIR}/docs/adr/README.md" << 'ADR_INDEX'
# Architectural Decision Records

This project's own decisions. Template decisions live in `.agents/decisions/`, are refreshed by `scripts/install.sh --update`, and are cited as "template ADR NNNN".

| # | Title | Status | Date |
|---|---|---|---|
ADR_INDEX
  success "docs/adr/README.md stub created."
fi

# The delivery overlay is the project's (template ADR 0015): created on install, never on update.
OVERLAY="${TARGET_DIR}/docs/program/agent-delivery.md"
if [ "$UPDATE_ONLY" = false ] && [ ! -e "$OVERLAY" ]; then
  mkdir -p "$(dirname "$OVERLAY")"
  cat > "$OVERLAY" << 'OVERLAY_SKELETON'
# Project Delivery Rules

This project's own rules for each delivery role (template ADR 0015). Each role reads its section in addition to the `agent-delivery` skill and its agent definition; the Reviewer reads it from the PR's base branch. The overlay only adds rules: it never relaxes or overrides `AGENTS.md`, the template skills, the role definitions, the command policy, the merge gates, or the human-in-the-loop gates; on a conflict, the template wins. `scripts/install.sh --update` never writes this file.

## Lead

## Implementer

## Reviewer

## Integrator
OVERLAY_SKELETON
  success "docs/program/agent-delivery.md skeleton created."
fi

# ─── Done ─────────────────────────────────────────────────────────────────────
echo ""
echo -e "${GREEN}${BOLD}Installation complete!${RESET}"
echo ""
echo "  Template ver: v${TEMPLATE_VERSION}"
echo "  Project     : ${PROJECT_NAME}"
echo "  Target dir  : ${TARGET_DIR}"
echo ""
echo "Next steps:"
echo "  1. Start an agent session in ${TARGET_DIR}"
echo "  2. Run /setup to create the first ADR and finalize configuration"
echo "  3. Claude Code: approve the project hooks when prompted (/hooks to review)"
echo "  4. After editing .agents/skills/, run scripts/sync-claude-skills.sh"
if [ "$WITH_PROJECT_SYNC" = true ]; then
  echo "  5. Project board sync (template ADR 0006):"
  echo "     - Store a PAT with project access, issued from the agent identity (setup Step 5b)."
  echo "       Public repo, or private on Pro/Team/Enterprise: in the project-sync environment:"
  echo "         gh api -X PUT repos/<owner>/<repo>/environments/project-sync"
  echo "         gh secret set PROJECT_TOKEN --env project-sync"
  echo "         gh secret delete PROJECT_TOKEN (if a repository secret exists: older refs read it)"
  echo "       Private on GitHub Free (no environments): opt out, keep a repository secret:"
  echo "         gh variable set PROJECT_SYNC_ENVIRONMENT --body none"
  echo "         gh secret set PROJECT_TOKEN (known gap: older refs' workflows can read it)"
  echo "     - Set up the board: gh auth refresh -s project, then"
  echo "       python3 .github/scripts/project_board.py (dry run; --apply to make the changes, --check to verify)"
fi
# The update report again, after the writes (#295).
if [ "$EDITED_COUNT" -gt 0 ]; then
  echo ""
  warn "Kept the project's copies of the overwritten template files; carry the changes over, then delete them:"
  for file in "${EDITED_FILES[@]}"; do
    echo "  ${BACKUP_REL}/${file}"
  done
fi
if [ "$MANUAL_STEP" = true ]; then
  echo ""
  print_manual_steps
fi
# The ci_runs_on warning again, so a long update log does not bury it (#466).
if [ -n "$RETIRED_RUNNER_NOTICE" ]; then
  echo ""
  echo "$RETIRED_RUNNER_NOTICE"
fi
# The model map and unit tiers the template now ships, which the update did not write (#1357).
if [ -n "$MODEL_ROUTING_NOTICE" ]; then
  echo ""
  echo "$MODEL_ROUTING_NOTICE"
fi
# The skills the update changed, last, so the agent that ran it reloads them (#704).
if [ "$UPDATE_ONLY" = true ]; then
  CHANGED_SKILLS="$(skill_changes "$SKILLS_BEFORE")"
  if [ -n "$CHANGED_SKILLS" ]; then
    echo ""
    echo "Skills this update changed:"
    while IFS= read -r skill; do
      echo "  ${skill}"
    done <<< "$CHANGED_SKILLS"
    echo "Reload these skills before continuing."
  fi
fi
echo ""
