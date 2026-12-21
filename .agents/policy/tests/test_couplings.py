"""Tests for `.agents/couplings.json` and single-source protected-path lists (#1581).

Validates the source-to-doc coupling table when present (every listed source exists, every
optional key appears in a matched source file, and every listed doc holds every listed anchor)
and fails when any test file holds a literal copy of the current default or required
protected-path list instead of importing it from `scripts/agent_merge.py`.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_[b-o]*.py'
"""
import ast
import importlib.util
import json
import posixpath
import shutil
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
COUPLINGS_PATH = ".agents/couplings.json"
IN_TEMPLATE = (REPO_ROOT / "scripts" / "install_migrations.json").is_file()


def load_merge_helper(root=REPO_ROOT):
    """Import `scripts/agent_merge.py` from `root` without polluting `sys.path`."""
    spec = importlib.util.spec_from_file_location(
        "agent_merge_for_couplings_test", Path(root) / "scripts" / "agent_merge.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _is_relative_path(value):
    if not isinstance(value, str) or not value.strip():
        return False
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or normalized in (".", ".."):
        return False
    parts = [part for part in normalized.split("/") if part]
    return bool(parts) and all(part not in (".", "..") for part in parts)


def _matching_sources(root, source):
    """Existing files under `root` matched by a file, directory (`/`), or glob `source`."""
    root = Path(root)
    if "*" in source or "?" in source:
        return sorted(path for path in root.glob(source) if path.is_file())
    target = root / source.rstrip("/")
    if source.endswith("/"):
        return sorted(path for path in target.rglob("*") if path.is_file()) if target.is_dir() else []
    return [target] if target.is_file() else []


def validate_couplings(root, data=None):
    """Return a list of schema or drift errors for `root/.agents/couplings.json`."""
    root = Path(root)
    if data is None:
        table_path = root / COUPLINGS_PATH
        try:
            data = json.loads(table_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            return [f"{COUPLINGS_PATH}: cannot read JSON: {error}"]
    if not isinstance(data, dict):
        return [f"{COUPLINGS_PATH}: top-level value must be a JSON object"]
    entries = data.get("couplings")
    if not isinstance(entries, list) or not entries:
        return [f"{COUPLINGS_PATH}: `couplings` must be a non-empty list"]

    errors = []
    for index, entry in enumerate(entries):
        prefix = f"{COUPLINGS_PATH} couplings[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{prefix}: entry must be an object")
            continue
        source = entry.get("source")
        if not _is_relative_path(source):
            errors.append(f"{prefix}: `source` must be a repository-relative path")
            matched_sources = []
        else:
            matched_sources = _matching_sources(root, source)
            if not matched_sources:
                errors.append(f"{prefix}: source `{source}` matches no file")
        key = entry.get("key")
        if key is not None:
            if not isinstance(key, str) or not key.strip():
                errors.append(f"{prefix}: `key` must be a non-empty string when present")
            elif matched_sources and not any(
                key in path.read_text(encoding="utf-8", errors="replace")
                for path in matched_sources
            ):
                errors.append(f"{prefix}: key `{key}` not found in `{source}`")
        reason = entry.get("reason")
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            errors.append(f"{prefix}: `reason` must be a non-empty string when present")
        docs = entry.get("docs")
        if not isinstance(docs, list) or not docs:
            errors.append(f"{prefix}: `docs` must be a non-empty list")
            continue
        for doc_index, doc in enumerate(docs):
            doc_prefix = f"{prefix}.docs[{doc_index}]"
            if not isinstance(doc, dict):
                errors.append(f"{doc_prefix}: doc entry must be an object")
                continue
            doc_path = doc.get("path")
            if not _is_relative_path(doc_path) or doc_path.endswith("/") or "*" in doc_path or "?" in doc_path:
                errors.append(f"{doc_prefix}: `path` must be a repository-relative file path")
                doc_text = None
            else:
                full = root / doc_path
                if not full.is_file():
                    errors.append(f"{doc_prefix}: doc `{doc_path}` does not exist")
                    doc_text = None
                else:
                    doc_text = full.read_text(encoding="utf-8", errors="replace")
            anchors = doc.get("anchors")
            if not isinstance(anchors, list) or not anchors or not all(
                isinstance(anchor, str) and anchor.strip() for anchor in anchors
            ):
                errors.append(f"{doc_prefix}: `anchors` must be a non-empty list of non-empty strings")
                continue
            if doc_text is not None:
                for anchor in anchors:
                    if anchor not in doc_text:
                        errors.append(f"{doc_prefix}: `{doc_path}` lacks anchor `{anchor}`")
    return errors


def find_protected_list_copies(root, default_paths=None, required_paths=None):
    """Return violations for test files holding a literal copy of the current protected lists.

    Checks each Python file under `tests/` and `.agents/policy/tests/` for any literal sequence
    (or union of literal sequences in one file) that covers `DEFAULT_PROTECTED_PATHS`,
    `REQUIRED_PROTECTED_PATHS`, or the non-required entries of `DEFAULT_PROTECTED_PATHS`.
    """
    root = Path(root)
    if default_paths is None or required_paths is None:
        helper = load_merge_helper(root)
        default_paths = helper.DEFAULT_PROTECTED_PATHS if default_paths is None else default_paths
        required_paths = helper.REQUIRED_PROTECTED_PATHS if required_paths is None else required_paths
    default_set = set(default_paths)
    required_set = set(required_paths)
    non_required_set = default_set - required_set

    test_files = []
    for folder in (root / "tests", root / ".agents" / "policy" / "tests"):
        if folder.is_dir():
            test_files.extend(sorted(path for path in folder.rglob("*.py") if path.is_file()))

    violations = []
    for path in test_files:
        rel = posixpath.normpath(path.relative_to(root).as_posix())
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        file_strings = set()
        node_hit = False
        for node in ast.walk(tree):
            if not isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                continue
            strings = {
                elt.value for elt in node.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
            if not strings:
                continue
            file_strings |= strings
            if default_set and default_set <= strings:
                violations.append(f"{rel}:{node.lineno}: literal copy of DEFAULT_PROTECTED_PATHS")
                node_hit = True
            elif required_set and required_set <= strings:
                violations.append(f"{rel}:{node.lineno}: literal copy of REQUIRED_PROTECTED_PATHS")
                node_hit = True
            elif non_required_set and non_required_set <= strings:
                violations.append(
                    f"{rel}:{node.lineno}: literal copy of non-required DEFAULT_PROTECTED_PATHS")
                node_hit = True
        if not node_hit:
            if default_set and default_set <= file_strings:
                violations.append(f"{rel}: split literal copy of DEFAULT_PROTECTED_PATHS")
            elif required_set and required_set <= file_strings:
                violations.append(f"{rel}: split literal copy of REQUIRED_PROTECTED_PATHS")
            elif non_required_set and non_required_set <= file_strings:
                violations.append(
                    f"{rel}: split literal copy of non-required DEFAULT_PROTECTED_PATHS")
    return violations


class CouplingsValidationUnitTest(unittest.TestCase):
    """Unit tests for `validate_couplings` and `find_protected_list_copies` on scratch repos."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)

    def write(self, rel, text):
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_valid_couplings_table_passes(self):
        self.write("scripts/tool.py", "DEFAULT = ['a', 'b']\n")
        self.write("README.md", "# Tool\n\nDefault values: a, b.\n")
        self.write(COUPLINGS_PATH, json.dumps({
            "couplings": [{
                "source": "scripts/tool.py",
                "key": "DEFAULT",
                "docs": [{"path": "README.md", "anchors": ["Default values:"]}],
            }]
        }))
        self.assertEqual(validate_couplings(self.tmp), [])

    def test_missing_anchor_in_coupled_doc_fails(self):
        self.write("scripts/tool.py", "DEFAULT = ['a']\n")
        self.write("README.md", "# Tool\n\nSome other prose.\n")
        self.write(COUPLINGS_PATH, json.dumps({
            "couplings": [{
                "source": "scripts/tool.py",
                "key": "DEFAULT",
                "docs": [{"path": "README.md", "anchors": ["**List version**:"]}],
            }]
        }))
        errors = validate_couplings(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("README.md", errors[0])
        self.assertIn("**List version**:", errors[0])

    def test_missing_source_key_or_doc_fails(self):
        self.write("scripts/tool.py", "OTHER = 1\n")
        self.write(COUPLINGS_PATH, json.dumps({
            "couplings": [
                {"source": "scripts/missing.py",
                 "docs": [{"path": "README.md", "anchors": ["x"]}]},
                {"source": "scripts/tool.py", "key": "MISSING_KEY",
                 "docs": [{"path": "docs/missing.md", "anchors": ["y"]}]},
            ]
        }))
        errors = validate_couplings(self.tmp)
        self.assertTrue(any("scripts/missing.py" in e for e in errors), errors)
        self.assertTrue(any("MISSING_KEY" in e for e in errors), errors)
        self.assertTrue(any("docs/missing.md" in e for e in errors), errors)

    def test_malformed_couplings_table_fails(self):
        self.write(COUPLINGS_PATH, "{not json")
        self.assertTrue(validate_couplings(self.tmp))
        self.assertTrue(validate_couplings(self.tmp, data=[]))
        self.assertTrue(validate_couplings(self.tmp, data={"couplings": []}))
        self.assertTrue(validate_couplings(self.tmp, data={"couplings": [{"source": "/abs.py", "docs": []}]}))

    def test_literal_copy_of_current_default_list_in_a_test_file_fails(self):
        required = (".github/", ".agents/")
        default = required + ("scripts/a.py", "scripts/b.py")
        self.write("tests/test_copy.py",
                   "PATHS = ['.github/', '.agents/', 'scripts/a.py', 'scripts/b.py']\n")
        violations = find_protected_list_copies(self.tmp, default_paths=default, required_paths=required)
        self.assertEqual(violations, ["tests/test_copy.py:1: literal copy of DEFAULT_PROTECTED_PATHS"])

    def test_literal_copy_of_required_or_non_required_or_split_list_fails(self):
        required = (".github/", ".agents/")
        default = required + ("scripts/a.py", "scripts/b.py")
        self.write("tests/test_req.py", "REQ = ('.github/', '.agents/')\n")
        self.write(".agents/policy/tests/test_tail.py", "TAIL = ['scripts/a.py', 'scripts/b.py']\n")
        self.write("tests/test_split.py", "A = ['scripts/a.py']\nB = ['scripts/b.py']\n")
        violations = find_protected_list_copies(self.tmp, default_paths=default, required_paths=required)
        self.assertEqual(len(violations), 3, violations)
        self.assertTrue(any("test_req.py:1: literal copy of REQUIRED_PROTECTED_PATHS" in v for v in violations))
        self.assertTrue(any("test_tail.py:1: literal copy of non-required DEFAULT_PROTECTED_PATHS" in v
                            for v in violations))
        self.assertTrue(any("test_split.py: split literal copy of non-required DEFAULT_PROTECTED_PATHS" in v
                            for v in violations))

    def test_importing_lists_or_pinning_a_smaller_historical_subset_passes(self):
        required = (".github/", ".agents/", ".grok/")
        default = required + ("scripts/a.py", "scripts/b.py")
        self.write("tests/test_ok.py",
                   "from agent_merge import DEFAULT_PROTECTED_PATHS, REQUIRED_PROTECTED_PATHS\n"
                   "HISTORICAL = ['.github/', '.agents/']\n"
                   "ONE_RELEASE = ['scripts/a.py']\n")
        self.assertEqual(
            find_protected_list_copies(self.tmp, default_paths=default, required_paths=required), [])


class RepositoryCouplingsTest(unittest.TestCase):
    """Checks the repository's `.agents/couplings.json` and test files."""

    @unittest.skipUnless(IN_TEMPLATE, "template-only: installed projects are not required to have a table")
    def test_template_couplings_table_exists_and_lists_required_pairs(self):
        table_path = REPO_ROOT / COUPLINGS_PATH
        self.assertTrue(table_path.is_file(), f"{COUPLINGS_PATH} is missing in the template repository")
        data = json.loads(table_path.read_text(encoding="utf-8"))
        self.assertEqual(validate_couplings(REPO_ROOT, data), [])
        entries = data["couplings"]
        # Protected-paths default: README Configuration example and the reason paragraph after it.
        protected = [e for e in entries
                     if e["source"] == "scripts/agent_merge.py"
                     and e.get("key") == "DEFAULT_PROTECTED_PATHS"]
        self.assertTrue(protected, "couplings.json lacks scripts/agent_merge.py (DEFAULT_PROTECTED_PATHS)")
        protected_anchors = [anchor for entry in protected for doc in entry["docs"]
                             if doc["path"] == "README.md" for anchor in doc["anchors"]]
        self.assertIn('"protected_paths": [', protected_anchors)
        self.assertIn("by default the list shown above, which is the current default:", protected_anchors)
        # Runner Variables list and README's **List version** marker.
        runner_docs = [doc for entry in entries
                       if "workflows" in entry["source"] or "project-sync" in entry["source"]
                       for doc in entry["docs"] if doc["path"] == "README.md"]
        runner_anchors = [anchor for doc in runner_docs for anchor in doc["anchors"]]
        self.assertIn("## Runner Variables", runner_anchors)
        self.assertIn("**List version**:", runner_anchors)

    @unittest.skipUnless((REPO_ROOT / COUPLINGS_PATH).is_file(), "no .agents/couplings.json in this repository")
    def test_repo_couplings_table_anchors_match_docs(self):
        self.assertEqual(validate_couplings(REPO_ROOT), [])

    def test_no_test_file_holds_a_literal_copy_of_default_protected_paths(self):
        self.assertEqual(find_protected_list_copies(REPO_ROOT), [])


if __name__ == "__main__":
    unittest.main()
