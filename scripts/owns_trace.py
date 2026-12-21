#!/usr/bin/env python3
"""List the files that read a ticket's owned files and are not on its `**Owns**:` line (#988).

The Lead runs it before dispatching a ticket (`agile-workflow` Section 2, Ticket ownership): a
test that asserts the old behaviour of an owned module, or a shared file that names it, is then
added to the line, or noted in the ticket as staying out, instead of being found by CI after
the pull request opened. The output is advice: template ADR 0064 and `scripts/sprint_preflight.py`
check that Owns lines do not overlap, not that they are complete.

It reads the ticket body (`gh issue view <n> --json body`, or `--body-file`), parses the line
with `scripts/lib/owns.py`, and takes the owned files that exist in the tree: a file item when
it is tracked, and the tracked files under a directory item or matching a glob item, in path
order, at most `--max-files` per item (default 50; a note names an item that holds more). A
path the ticket creates is not in the tree yet and is skipped. For each such file it searches
the tracked files with `git grep` (fixed strings, whole words; untracked files are not read)
and lists every file outside Owns, generated mirrors left out, with its reason:

- `imports <path>`: a Python `import` or `from ... import` of the module (a dotted name must
  end the owned path; a relative one must resolve to it), or a JavaScript or TypeScript
  `import`, `export ... from`, or `require` whose path resolves to the file (a relative path,
  or an aliased one of two or more segments that ends the owned path);
- `names <path>`: the repository-relative path appears in the file;
- `names <basename> (<path>)`: only the file name appears;
- `uses <names> of <path>`: only with `--names`, a name the file exports appears: a Python
  module-level `def` or `class`, a TypeScript or JavaScript `export`. Names of fewer than 3
  characters, names starting with `_`, and `main` are not searched. Off by default: a name
  search over a large tree is noisy.

It also searches the values the ticket changes (#1580) and reads `.agents/couplings.json` when
present (#1581): the backticked literals or identifiers of the `**Values**:` line in the
ticket's `## Plan note` (`scripts/lib/owns.py`, `plan_values`) and each `--value <text>` are
searched as fixed strings across the tracked files (a file outside Owns gets
`holds <value> at line <n>[, and <k> more lines]: <the line>`), and each entry of
`.agents/couplings.json` whose source overlaps Owns adds its coupled docs outside Owns as class
3 candidates (when the file is absent, this source is skipped).

A file gets one line, `<file>: <reason>; <reason>`, with its strongest reason per owned file
and per value, under the heading of its class, the strongest of its reasons:

1. files that import an owned module;
2. test files (in a `tests`, `test`, `__tests__` or `e2e` directory, or named `test_*`,
   `*_test.*`, `*.test.*` or `*.spec.*`) that run or name an owned file, or use a name it
   exports;
3. files that hold a value the ticket changes (`VALUE_SOURCES`, one function per source of
   evidence);
4. files that only name an owned path, or use a name it exports.

Classes 1 to 3 are never capped. In class 4, the files under `.agents/decisions/` and
`docs/adr/` and `CHANGELOG.md` are left out and counted in a note unless `--all` is given,
since an ADR or a changelog entry records a name and does not change with it; and when more
than `--max-per-file` files (default 20) name or use one owned file, they are counted in a
note, not listed, so a name such as `README.md` does not flood the output. Within a class the
lines are sorted. The last line counts the candidates. `sprint_preflight.py` prints classes
1 to 3 of each open ticket through `trace` and `CANDIDATE_CLASSES`.

The script only reads: it writes no file, issue, branch or ref.

Exit codes: 0 reported (candidates or not); 1 with `--strict` when a candidate remains, listed
or counted (standard error names them); 2 a usage error, an issue or body file that cannot be
read, a ticket without a readable `**Owns**:` line, or a git failure.

Usage: scripts/owns_trace.py (--issue <n> | --body-file <path>) [--strict] [--names] [--all]
                             [--value <text>]... [--max-files <n>] [--max-per-file <n>]
"""
import argparse
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.owns import (  # noqa: E402
    is_generated_mirror, items_overlap, normalize_own_path, own_items, owns_path,
    owns_problem, plan_values,
)
from sprint_issues import GhError, gh_json  # noqa: E402

COUPLINGS_FILE = ".agents/couplings.json"

MAX_FILES = 50
MAX_PER_FILE = 20
STRICT_NAMED = 10  # candidates the --strict message names before it counts the rest
NAME_BATCH = 100   # exported names per git grep call

PYTHON = (".py", ".pyi")
SCRIPT = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
SCRIPT_READERS = SCRIPT + (".vue", ".svelte")

PY_FROM = re.compile(r"^[ \t]*from[ \t]+(\.*[\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^\n]*)", re.M)
PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^\n]*)", re.M)
PY_EXPORT = re.compile(r"^(?:async[ \t]+)?(?:def|class)[ \t]+([A-Za-z_]\w*)", re.M)
SCRIPT_SPEC = re.compile(r"""\b(?:from|import|require)\s*\(?\s*['"]([^'"\n]+)['"]""")
SCRIPT_EXPORT = re.compile(
    r"^export[ \t]+(?:default[ \t]+)?(?:declare[ \t]+)?(?:abstract[ \t]+)?(?:async[ \t]+)?"
    r"(?:function[ \t]*\*?|class|const|let|var|interface|type|enum|namespace)[ \t]+"
    r"([A-Za-z_$][\w$]*)", re.M)
SCRIPT_EXPORT_LIST = re.compile(r"^export[ \t]*(?:type[ \t]*)?\{([^}]*)\}", re.M)

IMPORTS, NAMES_PATH, NAMES_BASENAME, USES = range(4)

# The ranked classes (#1580); the first three are never capped.
IMPORTER, TEST, VALUE, NAMED = 1, 2, 3, 4
CLASSES = {
    IMPORTER: "files that import an owned module",
    TEST: "test files that run or name an owned file",
    VALUE: "files that hold a value the ticket changes",
    NAMED: "files that only name an owned path",
}
CANDIDATE_CLASSES = (IMPORTER, TEST, VALUE)  # the classes preflight prints and warns on
RECORDS = (".agents/decisions/", "docs/adr/", "CHANGELOG.md")  # left out of class 4
TEST_DIRS = ("tests", "test", "__tests__", "e2e")
TEST_NAME = re.compile(r"^(?:test_.+|.+_test\.[^.]+|.+\.(?:test|spec)\.[^.]+)$")
SNIPPET = 80  # characters of a matched line shown with a value


class TraceError(Exception):
    """The trace cannot run: the message says why."""


def git(root, *args, no_match_ok=False):
    """The output of `git <args>` in `root`, decoded; raises TraceError when git fails."""
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    except OSError as error:
        raise TraceError(f"`git` could not run: {error}")
    if result.returncode == 1 and no_match_ok and not result.stderr.strip():
        return ""
    if result.returncode != 0:
        reason = result.stderr.decode("utf-8", "replace").strip()
        raise TraceError(f"`git {' '.join(args[:2])}` failed: {reason}")
    return result.stdout.decode("utf-8", "surrogateescape")


def files_with(root, patterns, pathspecs=()):
    """The tracked files holding one of the fixed strings `patterns` as a whole word."""
    expressions = [part for pattern in patterns for part in ("-e", pattern)]
    output = git(root, "grep", "-I", "-z", "-l", "-F", "-w", *expressions, "--", *pathspecs,
                 no_match_ok=True)
    return [name for name in output.split("\0") if name]


def matches_in(root, patterns):
    """`(file, pattern)` for each fixed string of `patterns` a tracked file holds as a word."""
    found = set()
    for start in range(0, len(patterns), NAME_BATCH):
        expressions = [part for pattern in patterns[start:start + NAME_BATCH]
                       for part in ("-e", pattern)]
        output = git(root, "grep", "-I", "-z", "-o", "-F", "-w", *expressions,
                     no_match_ok=True)
        for line in output.split("\n"):
            name, separator, match = line.partition("\0")
            if separator:
                found.add((name, match))
    return found


def read(root, path):
    """The text of the tracked file `path`, or "" when it cannot be read as text."""
    try:
        return (Path(root) / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def module_parts(path):
    """The parts of an owned module's path without its suffix; a package for its init file."""
    parts = posixpath.splitext(path)[0].split("/")
    if parts[-1] in ("__init__", "index"):
        parts = parts[:-1]
    return parts


def python_modules(text):
    """Each module a Python source imports, as written: `pkg.mod`, `.mod`, `..pkg.mod`."""
    modules = []
    for match in PY_FROM.finditer(text):
        source, names = match.group(1), match.group(2)
        modules.append(source)
        names = names.split("#")[0].strip("()\\ \t")
        for name in re.split(r"[,\n]", names):
            name = name.split("#")[0].strip("()\\ \t").split(" as ")[0].strip()
            if re.fullmatch(r"\w+", name):
                modules.append(f"{source}{name}" if source.endswith(".") or not source
                               else f"{source}.{name}")
    for match in PY_IMPORT.finditer(text):
        for name in match.group(1).split("#")[0].split(","):
            name = name.strip().split(" as ")[0].strip()
            if re.fullmatch(r"[\w.]+", name):
                modules.append(name)
    return modules


def python_imports(reader, text, owned):
    """Whether the Python file `reader` imports the owned module `owned`."""
    target = module_parts(owned)
    if not target:
        return False
    for module in python_modules(text):
        dots = len(module) - len(module.lstrip("."))
        parts = [part for part in module[dots:].split(".") if part]
        if dots:
            base = posixpath.dirname(reader).split("/") if "/" in reader else []
            if dots - 1 > len(base):
                continue
            base = base[:len(base) - (dots - 1)]
            if base + parts == target:
                return True
        elif parts and target[-len(parts):] == parts:
            return True
    return False


def script_imports(reader, text, owned):
    """Whether the JavaScript or TypeScript file `reader` imports the owned file `owned`."""
    target = module_parts(owned)
    for spec in SCRIPT_SPEC.findall(text):
        spec = spec.split("?")[0]
        if spec.startswith("."):
            path = posixpath.normpath(posixpath.join(posixpath.dirname(reader), spec))
            stem, suffix = posixpath.splitext(path)
            if path == owned or path.split("/") == target:
                return True
            if suffix in SCRIPT and stem.split("/") == target:
                return True
            continue
        parts = [part for part in spec.split("/") if part and part not in ("@", "~")]
        if parts and posixpath.splitext(parts[-1])[1] in SCRIPT:
            parts[-1] = posixpath.splitext(parts[-1])[0]
        if parts and parts[-1] == "index":
            parts = parts[:-1]
        if len(parts) >= 2 and target[-len(parts):] == parts:
            return True
    return False


def importers(root, owned):
    """The tracked files that import the owned file `owned`."""
    suffix = posixpath.splitext(owned)[1]
    parts = module_parts(owned)
    if not parts or suffix not in PYTHON + SCRIPT:
        return []
    if suffix in PYTHON:
        readers, imports = PYTHON, python_imports
    else:
        readers, imports = SCRIPT_READERS, script_imports
    candidates = files_with(root, [parts[-1]], [f"*{reader}" for reader in readers])
    return [name for name in candidates if imports(name, read(root, name), owned)]


def exported_names(text, suffix):
    """The names a Python or TypeScript module exports that are worth a search."""
    if suffix in PYTHON:
        names = PY_EXPORT.findall(text)
    elif suffix in SCRIPT:
        names = SCRIPT_EXPORT.findall(text)
        for listed in SCRIPT_EXPORT_LIST.findall(text):
            for item in listed.split(","):
                names.append(item.split(" as ")[-1].strip())
    else:
        return []
    return sorted({name for name in names if len(name) >= 3 and not name.startswith("_")
                   and name not in ("main", "default") and re.fullmatch(r"[\w$]+", name)})


def owned_files(items, tracked, max_files):
    """`(files, notes)`: the owned files in the tree, each item bounded by `max_files`."""
    files, notes = [], []
    tracked_set = set(tracked)
    for item in items:
        path = item["path"]
        if path in tracked_set:
            found = [path]
        elif path.endswith("/") or "*" in path or "?" in path:
            found = [name for name in tracked if owns_path([item], name)]
            if max_files and len(found) > max_files:
                notes.append(f"note: `{path}` holds {len(found)} tracked files: only the first "
                             f"{max_files} traced (--max-files {max_files}; 0 traces all)")
                found = found[:max_files]
        else:
            found = []  # a path the ticket creates, or one that is not tracked
        files.extend(name for name in found if name not in files)
    return files, notes


def reasons_for(root, owned, names):
    """`{reader: (rank, reason)}` for the tracked files that read the owned file `owned`."""
    found = {}

    def add(reader, rank, reason):
        if reader != owned and (reader not in found or rank < found[reader][0]):
            found[reader] = (rank, reason)

    for reader in importers(root, owned):
        add(reader, IMPORTS, f"imports {owned}")
    for reader in files_with(root, [owned]):
        add(reader, NAMES_PATH, f"names {owned}")
    basename = posixpath.basename(owned)
    if basename != owned:
        for reader in files_with(root, [basename]):
            add(reader, NAMES_BASENAME, f"names {basename} ({owned})")
    if names:
        exported = exported_names(read(root, owned), posixpath.splitext(owned)[1])
        used = {}
        for reader, name in matches_in(root, exported):
            used.setdefault(reader, set()).add(name)
        for reader, group in used.items():
            add(reader, USES, f"uses {', '.join(sorted(group))} of {owned}")
    return found


def is_test(path):
    """Whether `path` is a test file: in a test directory, or named as a test (see above)."""
    parts = path.split("/")
    return bool(TEST_NAME.match(parts[-1])) or any(part in TEST_DIRS for part in parts[:-1])


def is_record(path):
    """Whether `path` is an ADR or the changelog, left out of class 4 unless `--all`."""
    return any(path == record or (record.endswith("/") and path.startswith(record))
               for record in RECORDS)


def snippet(text, value):
    """The matched line `text`, cut to about `SNIPPET` characters around `value`."""
    text = text.strip()
    if len(text) <= SNIPPET:
        return text
    at = max(text.find(value), 0)
    start = max(0, min(at - (SNIPPET - len(value)) // 2, len(text) - SNIPPET))
    cut = text[start:start + SNIPPET]
    return ("..." if start else "") + cut + ("..." if start + SNIPPET < len(text) else "")


def value_reasons(root, items, values):
    """`{file: [reason]}` for the tracked files that hold one of `values` (class 3, #1580).

    Each value is a fixed string; the reason names its first line and counts the others."""
    found = {}
    for value in values:
        output = git(root, "grep", "-I", "-z", "-n", "-F", "-e", value, no_match_ok=True)
        lines = {}
        for line in output.split("\n"):
            name, _, rest = line.partition("\0")
            number, separator, text = rest.partition("\0")
            if separator:
                lines.setdefault(name, []).append((int(number), text))
        for name, matched in lines.items():
            first, text = matched[0]
            more = len(matched) - 1
            more = f", and {plural(more, 'more line')}" if more else ""
            found.setdefault(name, []).append(
                f"holds `{value}` at line {first}{more}: {snippet(text, value)}")
    return found


def load_couplings(root):
    """Read and validate `root/.agents/couplings.json`, or return None when absent (#1581)."""
    path = Path(root) / COUPLINGS_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise TraceError(f"{COUPLINGS_FILE} cannot be read: {error}")
    if not isinstance(data, dict) or not isinstance(data.get("couplings"), list):
        raise TraceError(f"{COUPLINGS_FILE} must be a JSON object with a `couplings` list")
    entries = []
    for index, entry in enumerate(data["couplings"]):
        where = f"{COUPLINGS_FILE} couplings[{index}]"
        if not isinstance(entry, dict):
            raise TraceError(f"{where} must be a JSON object")
        source = entry.get("source")
        if not isinstance(source, str) or not source.strip():
            raise TraceError(f"{where} needs a non-empty `source` path")
        try:
            source = normalize_own_path(source)
        except ValueError as error:
            raise TraceError(f"{where} `source` is {error}")
        key = entry.get("key")
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise TraceError(f"{where} `key` must be a non-empty string when present")
        raw_docs = entry.get("docs")
        if not isinstance(raw_docs, list) or not raw_docs:
            raise TraceError(f"{where} needs a non-empty `docs` list")
        docs = []
        for doc_index, doc in enumerate(raw_docs):
            doc_where = f"{where}.docs[{doc_index}]"
            if not isinstance(doc, dict):
                raise TraceError(f"{doc_where} must be a JSON object")
            doc_path = doc.get("path")
            if not isinstance(doc_path, str) or not doc_path.strip():
                raise TraceError(f"{doc_where} needs a non-empty `path`")
            try:
                doc_path = normalize_own_path(doc_path)
            except ValueError as error:
                raise TraceError(f"{doc_where} `path` is {error}")
            anchors = doc.get("anchors")
            if (not isinstance(anchors, list) or not anchors
                    or not all(isinstance(a, str) and a.strip() for a in anchors)):
                raise TraceError(f"{doc_where} needs a non-empty `anchors` list of strings")
            docs.append({"path": doc_path, "anchors": anchors})
        entries.append({"source": source, "key": key, "docs": docs})
    return entries


def coupling_reasons(root, items, values):
    """`{doc: [reason]}` for coupled docs whose listed source overlaps `items` (class 3, #1581)."""
    del values
    entries = load_couplings(root)
    if not entries:
        return {}
    found = {}
    for entry in entries:
        source = entry["source"]
        if not any(items_overlap(item, {"path": source}) for item in items):
            continue
        label = f"{source} ({entry['key']})" if entry["key"] else source
        for doc in entry["docs"]:
            anchors = ", ".join(f"`{anchor}`" for anchor in doc["anchors"])
            reason = f"coupled to {label} ({anchors})"
            reasons = found.setdefault(doc["path"], [])
            if reason not in reasons:
                reasons.append(reason)
    return found


# The sources of class 3 evidence: each takes `(root, items, values)` and returns
# `{file: [reason]}`; `trace` leaves out the owned files and the generated mirrors. A new
# source (a coupling table, say) is one more function here.
VALUE_SOURCES = (value_reasons, coupling_reasons)


class Trace(tuple):
    """The result of `trace`: `(candidates, notes, hidden, traced, left_out)`.

    `candidates` are `(file, class, reasons)` triples sorted by class, then file; `notes` the
    bounds that applied; `hidden` the class 4 files counted in a note and listed nowhere;
    `traced` the number of owned files read; `left_out` the ADRs and changelog files left
    out of class 4."""

    def __new__(cls, candidates, notes, hidden, traced, left_out):
        return super().__new__(cls, (candidates, notes, hidden, traced, left_out))

    candidates = property(lambda self: self[0])
    notes = property(lambda self: self[1])
    hidden = property(lambda self: self[2])
    traced = property(lambda self: self[3])
    left_out = property(lambda self: self[4])


def trace(root, items, names=False, max_files=MAX_FILES, max_per_file=MAX_PER_FILE,
          values=(), include_all=False):
    """The `Trace` of the Owns `items` and the changed `values` in the repository at `root`."""
    tracked = sorted(name for name in git(root, "ls-files", "-z").split("\0") if name)
    files, notes = owned_files(items, tracked, max_files)

    def outside_owns(reader):
        return not owns_path(items, reader) and not is_generated_mirror(reader)

    reasons = {}  # file: [(class, rank, owned or "", reason)]
    for owned in files:
        for reader, (rank, reason) in reasons_for(root, owned, names).items():
            if outside_owns(reader):
                group = IMPORTER if rank == IMPORTS else TEST if is_test(reader) else NAMED
                reasons.setdefault(reader, []).append((group, rank, owned, reason))
    for source in VALUE_SOURCES:
        for reader, found in source(root, items, list(values)).items():
            if outside_owns(reader):
                reasons.setdefault(reader, []).extend((VALUE, 0, "", text) for text in found)
    ranked = {reader: min(group for group, *_ in found) for reader, found in reasons.items()}
    left_out = sorted(reader for reader, group in ranked.items()
                      if group == NAMED and not include_all and is_record(reader))
    for reader in left_out:
        del reasons[reader], ranked[reader]
    hidden = set()
    for owned in files:
        weak = [reader for reader, group in ranked.items() if group == NAMED
                and any(owner == owned for *_, owner, _ in reasons[reader])]
        if max_per_file and len(weak) > max_per_file:
            notes.append(f"note: {len(weak)} files name or use {owned}: not listed "
                         f"(--max-per-file {max_per_file}; 0 lists all)")
            hidden.update(weak)
            for reader in weak:
                reasons[reader] = [entry for entry in reasons[reader] if entry[2] != owned]
    candidates = sorted((ranked[reader], reader,
                         "; ".join(reason for *_, reason in sorted(found)))
                        for reader, found in reasons.items() if found)
    listed = {reader for _, reader, _ in candidates}
    if left_out:
        verbs = ("names", "is") if len(left_out) == 1 else ("name", "are")
        notes.append(f"note: {plural(len(left_out), 'ADR or changelog file')} that only "
                     f"{verbs[0]} an owned file {verbs[1]} left out (--all lists them)")
    return Trace([(reader, group, text) for group, reader, text in candidates], notes,
                 sorted(hidden - listed), len(files), left_out)


def plural(count, noun):
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def ticket_body(args):
    """The ticket body, from `--body-file` when given, else from the issue."""
    if args.body_file:
        try:
            return Path(args.body_file).read_text(encoding="utf-8")
        except (OSError, ValueError) as error:
            raise TraceError(f"the body file {args.body_file} cannot be read: {error}")
    try:
        body = gh_json("issue", "view", str(args.issue), "--json", "body").get("body")
    except GhError as error:
        raise TraceError(str(error))
    return body or ""


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="List the files that read a ticket's owned files and are not on its "
                    "**Owns**: line. Reads only; advice unless --strict.")
    parser.add_argument("--issue", type=int, metavar="<n>", help="the ticket issue to read")
    parser.add_argument("--body-file", metavar="<path>",
                        help="read the ticket body from this file instead of the issue")
    parser.add_argument("--strict", action="store_true",
                        help="exit 1 when a candidate remains outside Owns")
    parser.add_argument("--names", action="store_true",
                        help="also search the names an owned Python or TypeScript module "
                             "exports (off by default: noisy on a large tree)")
    parser.add_argument("--value", action="append", default=[], metavar="<text>",
                        help="a value the ticket changes, searched as a fixed string (class "
                             "3); repeat it; adds to the ticket's **Values**: line")
    parser.add_argument("--all", action="store_true",
                        help="also list the ADRs and the changelog that only name an owned "
                             "file (class 4)")
    parser.add_argument("--max-files", type=int, default=MAX_FILES, metavar="<n>",
                        help="owned files traced per directory or glob item "
                             f"(default {MAX_FILES}; 0 traces all)")
    parser.add_argument("--max-per-file", type=int, default=MAX_PER_FILE, metavar="<n>",
                        help="files listed that name or use one owned file without importing "
                             f"it; above it they are counted (default {MAX_PER_FILE}; 0 lists "
                             "all)")
    args = parser.parse_args(argv)
    if args.issue is None and not args.body_file:
        parser.error("name the ticket: --issue <n> or --body-file <path>")
    if args.max_files < 0 or args.max_per_file < 0:
        parser.error("--max-files and --max-per-file take 0 or a positive number")
    if any(not value.strip() for value in args.value):
        parser.error("--value takes a non-empty text")
    return args


def ticket_values(body, extra=()):
    """The values to search: the `**Values**:` line's, then `extra`, once each."""
    values = []
    for value in [*(plan_values(body) or ()), *extra]:
        if value not in values:
            values.append(value)
    return values


def main(argv=None):
    args = parse_args(argv)
    ticket = f"#{args.issue}" if args.issue is not None else args.body_file
    try:
        body = ticket_body(args)
        problem = owns_problem(body)
        if problem:
            raise TraceError(problem)
        root = git(".", "rev-parse", "--show-toplevel").strip()
        values = ticket_values(body, args.value)
        candidates, notes, hidden, traced, _ = trace(
            root, own_items(body), args.names, args.max_files, args.max_per_file, values,
            args.all)
    except TraceError as error:
        print(f"Error: {ticket}: {error}", file=sys.stderr)
        return 2
    shown_class = None
    for reader, group, reasons in candidates:
        if group != shown_class:
            print(f"class {group}: {CLASSES[group]}")
            shown_class = group
        print(f"{reader}: {reasons}")
    for note in notes:
        print(note)
    more = f", {len(hidden)} more not listed" if hidden else ""
    searched = f", {plural(len(values), 'value')} searched" if values else ""
    print(f"owns_trace: {plural(len(candidates), 'candidate')} outside Owns{more} "
          f"({plural(traced, 'owned file')} traced{searched})")
    if not args.strict or not (candidates or hidden):
        return 0
    named = [reader for reader, *_ in candidates[:STRICT_NAMED]]
    if len(candidates) > STRICT_NAMED:
        named.append(f"and {len(candidates) - STRICT_NAMED} more")
    message = f"{plural(len(candidates), 'candidate')} outside Owns of {ticket}"
    if named:
        message += f": {', '.join(named)}"
    if hidden:
        counted = "; ".join(note[len("note: "):] for note in notes if "name or use" in note)
        message += f"; {len(hidden)} more not listed ({counted})"
    print(f"owns_trace: --strict: {message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
