#!/usr/bin/env bash
# =============================================================================
# sync-claude-skills.sh — Mirror .agents/skills/ into .claude/skills/, and generate
# .grok/agents/ from .claude/agents/
#
# .agents/skills/ is the single source of truth for skills (template ADR 0004). Claude Code
# discovers project skills only in .claude/skills/, so this script copies them there.
# Never edit .claude/skills/ directly: edit .agents/skills/ and re-run this script.
#
# It also generates .grok/agents/<role>.md from each .claude/agents/<role>.md when
# .agents/config.json → runtimes lists grok or is absent (#1232), with only the frontmatter the
# Grok Build user guide documents for an agent (~/.grok/docs/user-guide/16-subagents.md: name,
# description, tools), each field cited in the generated body, which also states the worktree
# and turn-limit rules the guide gives an agent no field for. A generated file carries a
# "Generated from" line: never edit it; edit .claude/agents/ and re-run this script. A file
# whose name no .claude/agents/ file has and that lacks that line is the project's own and is
# left alone. The runtime names a runtimes value may list come from RUNTIME_TABLE in the
# project's scripts/install.sh, never from a list here (#902). With --check it also checks the
# Grok adapter rule, .grok/rules/grok-adapter.md, which the installer ships: it must carry the
# delivery preflight line, and it or another .grok/rules/*.md must name every generated role.
# A symbolic link in a generated path or in the rule's is never followed: a write skips it with a
# warning and exits 0, and --check fails naming it, as install.sh never writes through a link.
#
# Usage:
#   ./scripts/sync-claude-skills.sh                 # Mirror skills, generate role agents
#   ./scripts/sync-claude-skills.sh --check         # Exit 1 if any is out of date
#   ./scripts/sync-claude-skills.sh --root <dir>    # Operate on another project root
# =============================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHECK_ONLY=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) CHECK_ONLY=true; shift ;;
    --root) ROOT="$2"; shift 2 ;;
    --root=*) ROOT="${1#*=}"; shift ;;
    -h|--help)
      sed -n '2,28p' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *) echo "Unknown argument: $1" >&2; exit 64 ;;
  esac
done

# Generates .grok/agents/ from .claude/agents/ (#1232), or with --check verifies it. Exits 1 on
# drift under --check, or on an invalid runtimes value.
role_agents() {
  python3 -I - "$ROOT" "$@" << 'PY'
import json, os, re, sys

root, check = sys.argv[1], "--check" in sys.argv[2:]
runtime = "grok"
LABEL = "Grok Build"
SRC, DST = ".claude/agents", f".{runtime}/agents"
MARKER = "Generated from .claude/agents/"
INSTALLER = "scripts/install.sh"
TABLE = re.compile(r"^RUNTIME_TABLE=\"\$\(cat << 'TABLE'\n(.*?)^TABLE$", re.M | re.S)


def runtime_names():
    """Each runtime of RUNTIME_TABLE in the project's installer once, in table order (#902): the
    installer's table is the one list of runtimes, as .agents/policy/tests/runtime_table.py reads it."""
    path = os.path.join(root, INSTALLER)
    try:
        with open(path, encoding="utf-8") as f:
            match = TABLE.search(f.read())
    except OSError:
        match = None
    if match is None:
        sys.exit(f"Error: no RUNTIME_TABLE in {INSTALLER}, which lists the runtimes .agents/config.json "
                 "→ runtimes may name: update the template (<template>/scripts/install.sh --target "
                 "<project> --update).")
    rows = [line.split() for line in match.group(1).splitlines() if line.strip()]
    return list(dict.fromkeys(row[0] for row in rows))


config_path = os.path.join(root, ".agents", "config.json")
config = {}
if os.path.isfile(config_path):
    with open(config_path, encoding="utf-8") as f:
        config = json.load(f)
if "runtimes" in config:
    NAMES = runtime_names()
    value = config["runtimes"]
    if (not isinstance(value, list) or not value
            or not all(isinstance(name, str) and name in NAMES for name in value)):
        sys.exit(f"Error: runtimes in .agents/config.json must be a non-empty list of runtime "
                 f"names ({', '.join(NAMES)}), not {json.dumps(value)}.")
    if runtime not in value:
        note = ""
        if not check and os.path.isdir(os.path.join(root, DST)):
            note = f" {DST}/ is present: delete it if the project does not use {LABEL}."
        print(f"✓ {runtime} is not listed in .agents/config.json → runtimes: {DST}/ not "
              f"{'checked' if check else 'generated'}.{note}")
        sys.exit(0)

src_dir = os.path.join(root, SRC)
if not os.path.isdir(src_dir):
    print(f"✓ No {SRC}/: nothing to generate in {DST}/.")
    sys.exit(0)


def split(text):
    lines = text.split("\n")
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        return None, None
    end = lines.index("---", 1)
    fields = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    return fields, "\n".join(lines[end + 1:])


def tool_names(value):
    """The tool names of a `tools` value: each entry's text before its `(` rule, split on the
    commas outside parentheses, so `Bash(npm run test:*, npm run lint)` is one Bash entry (#1119)."""
    names, depth, entry = [], 0, ""
    for char in value + ",":
        if char == "," and depth == 0:
            names.append(entry.split("(", 1)[0].strip())
            entry = ""
            continue
        depth += {"(": 1, ")": -1}.get(char, 0)
        entry += char
    return names


def source_fields(name, text):
    fields, body = split(text)
    if fields is None or "name" not in fields or "description" not in fields:
        sys.exit(f"Error: {SRC}/{name} has no frontmatter with name and description.")
    return fields, body


# The Grok Build user guide installed with the CLI (grok 2.0.15), cited as G/<chapter>:<line>.
GUIDE = "~/.grok/docs/user-guide/"
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
RULES = ".grok/rules"
GROK_RULE = f"{RULES}/grok-adapter.md"
FIXTURES = ".agents/policy/tests/fixtures/grok"
PREFLIGHT = ("Delivery preflight: load agent-delivery Section 1 and agile-workflow Section 3 "
             "before acting.")


def generate_grok(name, text):
    """A Grok Build agent type (#1232): only the frontmatter fields the guide documents for an
    agent, each cited in the body, and the worktree and turn-limit rules it has no field for."""
    fields, body = source_fields(name, text)
    tools = tool_names(fields["tools"]) if "tools" in fields else None
    shell = tools is None or "Bash" in tools
    edits = tools is None or any(tool in EDIT_TOOLS for tool in tools)
    head = ["---", f"name: {fields['name']}", f"description: {fields['description']}"]
    cited = ["`name` (G/16-subagents.md:71) is the `subagent_type` the Lead passes to the "
             "spawn tool (`Task` in grok 2.0.15, `spawn_subagent` in the guide), and the "
             "`subagentType` every hook payload of this session "
             f"carries, bare (`{FIXTURES}/subagent_payloads.json`)",
             "`description` (G/16-subagents.md:242) tells the Lead when to start this role"]
    if "tools" in fields:
        head.append(f"tools: {fields['tools']}")
        cited.append("`tools` (G/16-subagents.md:243) lists the tools you hold, as a child's "
                     "tools come from its agent type (G/16-subagents.md:200)")
    head.append("---")
    rules = [f"- **Frontmatter**: G is `{GUIDE}` (grok 2.0.15). {'; '.join(cited)}. No `model` "
             "is set, so you run on your parent's model (G/16-subagents.md:287)."]
    if fields.get("isolation") == "worktree":
        worktree = ("- **Worktree**: an agent definition has no isolation field in Grok Build: "
                    "`default_isolation` is a persona's (G/16-subagents.md:109), and an unset "
                    "isolation is `none`, the shared workspace (G/16-subagents.md:140). ")
        if shell:
            worktree += (
                "The Lead passes `isolation: worktree` to the spawn tool where it offers it "
                "(G/16-subagents.md:155); grok 2.0.15's `Task` takes none "
                f"(`{FIXTURES}/README.md`), "
                "so the Lead then creates your worktree with `git worktree add` before it "
                "dispatches you and names its absolute path in the brief (`agent-delivery` "
                f"Section 7, Isolation the runtime does not enforce; `{GROK_RULE}`). Before any "
                "other step, check that `git worktree list` shows that path, or, when the brief "
                "names none because Grok gave you a worktree, that `.git` at the top of your "
                "checkout is a `gitdir:` file; run every command there (`git -C <path>` and "
                "absolute paths), and when neither holds, stop and report it to the Lead. Where "
                "the text below says you run in a worktree of your own, it means that path.")
        else:
            worktree += (
                "This role holds no shell, so you run no `git worktree list` and no other "
                "command: read the absolute path the brief names (a worktree the Lead made with "
                "`git worktree add`, or its own checkout) with the file tools this role lists, "
                "and the shared workspace when the brief names none (`agent-delivery` Section 7, "
                "Isolation the runtime does not enforce). Where the text below says you run in a "
                "worktree of your own, it means that path.")
    else:
        worktree = ("- **Worktree**: this role declares no worktree of its own: work in the "
                    "checkout your caller names, the shared workspace unless the Lead passed "
                    "`isolation: worktree` (G/16-subagents.md:155).")
    rules.append(worktree)
    limit = ("- **Turn limit**: an agent definition has no turn limit in Grok Build, only a "
             "headless run's `--max-turns` (G/14-headless-mode.md:62), which counts the main "
             "agent's model rounds (G/14-headless-mode.md:315-318): ")
    if "maxTurns" in fields:
        rules.append(limit + f"stop after {fields['maxTurns']} turns at most, a turn being one "
                     "assistant message of your transcript, the unit the turn-budget hook "
                     "(`.agents/policy/turn_budget.py`) counts, and report what is done and what "
                     "is left.")
    else:
        rules.append(limit + "this role sets no `maxTurns`: keep within your caller's budget "
                     "and the reply format below.")
    if tools is not None:
        rules.append(f"- **Tools**: use only {fields['tools']}, the tools this role lists.")
    if shell and not edits:
        rules.append("- **Read-only**: you hold no file-edit tool: read and run commands, and "
                     "never change a file, also not through the shell. When `read_only_agents` "
                     "in `.agents/config.json` names this role, `.agents/policy/adapter_grok.py` "
                     "holds your commands to the read-only allowlist by your `subagentType`, and "
                     "when `review_agents` names it, records the `REVIEW-VERDICT` you post.")
    elif not edits:
        rules.append("- **Read-only**: you hold no shell and no file-edit tool, the limits of "
                     "the guide's `read-only` capability mode (G/16-subagents.md:204): run no "
                     "shell command, and write, edit, or push nothing.")
    rules.append("- **Adapter**: where the text below points to `CLAUDE.md` or a Claude Code "
                 "tool (the Agent tool, `SendMessage`, `TaskStop`, `run_in_background`), follow "
                 f"`{GROK_RULE}` instead.")
    head += ["", f"<!-- {MARKER}{name} by scripts/sync-claude-skills.sh: edit that file and "
             "re-run the script, never this one (#1232). -->", "", "## Under Grok Build", "",
             *rules, ""]
    return "\n".join(head) + body


def rule_check(names):
    """(error, note) on the Grok adapter rule (#1232 AC5): it carries the delivery preflight line,
    which an allowing UserPromptSubmit hook cannot add under Grok Build (G/10-hooks.md:121), and
    each generated role is named in it or in another `*.md` rule of .grok/rules/, which Grok Build
    loads whole too (G/12-project-rules.md:34, :48), so a project names the roles it adds to
    .claude/agents/ in a rule of its own (#1392). The installer ships the adapter rule to every
    project whose runtimes lists grok (#1391), so a project without it fails as the template does.
    A rule file reached through a symbolic link is not read."""
    path = os.path.join(root, GROK_RULE)
    if linked(GROK_RULE):
        return (f"{GROK_RULE} or a directory above it is a symbolic link: never read through "
                f"{REFUSED}"), None
    if not os.path.isfile(path):
        return (f"{GROK_RULE} is missing: the installer ships it to a project whose runtimes "
                "lists grok. Run the update (<template>/scripts/install.sh --target <project> "
                "--update)."), None
    with open(path, encoding="utf-8") as f:
        text = f.read()
    named = [text]
    for other in sorted(os.listdir(os.path.dirname(path))):
        rel = f"{RULES}/{other}"
        if (other.endswith(".md") and rel != GROK_RULE and not linked(rel)
                and os.path.isfile(os.path.join(root, rel))):
            with open(os.path.join(root, rel), encoding="utf-8") as f:
                named.append(f.read())
    missing = [f"`{DST}/{name}`" for name in names
               if not any(f"`{DST}/{name}`" in rule for rule in named)]
    errors = []
    if missing:
        errors.append(f"no {RULES}/*.md names {', '.join(missing)}")
    if PREFLIGHT not in text:
        errors.append(f"{GROK_RULE} does not carry the delivery preflight line")
    if errors:
        return f"{'; '.join(errors)}.", None
    return None, (f"{GROK_RULE} names the delivery preflight line, and {RULES}/*.md names every "
                  "role.")


generate = generate_grok
# A symbolic link in a generated or checked path is never followed, as the installer never writes
# a hook file through a link in its path (no_link_in in scripts/install.sh): a write skips it and
# says so, exiting 0 so the installer that runs this goes on, and --check fails naming it.
REFUSED = ("(it may lead out of the project). Replace it with a real directory or file: "
           "until then --check fails on it.")


def linked(rel):
    prefix = root
    for part in rel.split("/"):
        prefix = os.path.join(prefix, part)
        if os.path.islink(prefix):
            return True
    return False


def generated(path):
    try:
        with open(path, encoding="utf-8") as f:
            return MARKER in f.read()
    except (OSError, UnicodeDecodeError):
        return False


expected = {}
for name in sorted(os.listdir(src_dir)):
    path = os.path.join(src_dir, name)
    if name.endswith(".md") and os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            expected[name] = generate(name, f.read())

if linked(DST):
    message = f"{DST}/ or a directory above it is a symbolic link: never written through {REFUSED}"
    if check:
        sys.exit(f"Error: {message}")
    print(f"Warning: {message} Nothing generated.")
    sys.exit(0)
dst_dir = os.path.join(root, DST)
orphans = []
if os.path.isdir(dst_dir):
    orphans = sorted(name for name in os.listdir(dst_dir)
                     if name.endswith(".md") and name not in expected
                     and os.path.isfile(os.path.join(dst_dir, name))
                     and not os.path.islink(os.path.join(dst_dir, name))
                     and generated(os.path.join(dst_dir, name)))


def current(name):
    path = os.path.join(dst_dir, name)
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return f.read()


links = [f"{DST}/{name}" for name in expected if os.path.islink(os.path.join(dst_dir, name))]
if check:
    if links:
        print(f"Error: {', '.join(links)}: a symbolic link, never written through {REFUSED}",
              file=sys.stderr)
        sys.exit(1)
    drift = [f"{DST}/{name}" for name, text in expected.items() if current(name) != text]
    drift += [f"{DST}/{name} (its source is gone)" for name in orphans]
    if drift:
        print(f"Error: {DST}/ is out of sync with {SRC}/: {', '.join(drift)}. "
              "Run scripts/sync-claude-skills.sh.", file=sys.stderr)
        sys.exit(1)
    print(f"✓ {DST}/ matches {SRC}/.")
    error, note = rule_check(expected)
    if error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    print(f"✓ {note}")
    sys.exit(0)

os.makedirs(dst_dir, exist_ok=True)
for name, text in expected.items():
    path = os.path.join(dst_dir, name)
    if os.path.islink(path):
        print(f"Warning: {DST}/{name} is a symbolic link: never written through {REFUSED}")
    elif current(name) != text:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
for name in orphans:
    os.remove(os.path.join(dst_dir, name))
removed = f"; removed {', '.join(orphans)}, whose source is gone" if orphans else ""
print(f"✓ Generated {len(expected)} {LABEL} agent definitions in {DST}/{removed}.")
error, note = rule_check(expected)
print(f"Warning: {error}" if error else f"✓ {note}")
PY
}

SRC="${ROOT}/.agents/skills"
DST="${ROOT}/.claude/skills"

if [ ! -d "$SRC" ]; then
  echo "Error: ${SRC} not found." >&2
  exit 1
fi

if [ "$CHECK_ONLY" = true ]; then
  if [ ! -d "$DST" ]; then
    echo "Error: ${DST} is missing. Run scripts/sync-claude-skills.sh." >&2
    exit 1
  fi
  if ! diff -r -x .DS_Store "$SRC" "$DST"; then
    echo "Error: .claude/skills/ is out of sync with .agents/skills/. Run scripts/sync-claude-skills.sh." >&2
    exit 1
  fi
  echo "✓ .claude/skills/ mirrors .agents/skills/."
  role_agents --check
  exit 0
fi

rm -rf "$DST"
mkdir -p "$DST"
cp -R "${SRC}/." "${DST}/"
find "$DST" -name .DS_Store -delete
echo "✓ Mirrored $(find "$SRC" -mindepth 1 -maxdepth 1 -type d | wc -l | tr -d ' ') skills into .claude/skills/."
role_agents
