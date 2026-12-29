"""Static checks of docker/Dockerfile: the pins of ticket 1.1, AC1 (ADR 0009).

Run on any host with `make docker-test`; the image build itself is checked by
`make image` here and by the buildah job of `.github/workflows/eoa-ci.yml`.
"""

import base64
import hashlib
import posixpath
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "docker" / "Dockerfile"

PYTHON_DIGEST = "sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
UV_DIGEST = "sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f"
PG_VERSION = "17.12-1.pgdg13+1"
PGDG_KEY_SHA256 = "0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76"
PGDG_KEY_FINGERPRINT = "B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8"
PGDG_KEY = ROOT / "docker" / "pgdg-ACCC4CF8.asc"
PGDG_KEY_TARGET = "/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc"


def primary_key_fingerprint(armored):
    """The v4 fingerprint of the first packet of an armored OpenPGP key (RFC 4880, 12.2)."""
    lines = armored.strip().splitlines()
    body = lines[lines.index("") + 1 :]
    data = base64.b64decode("".join(line for line in body if not line.startswith(("=", "-"))))
    tag = data[0]
    if tag & 0x40:
        raise AssertionError("new-format packet header: not handled")
    if (tag >> 2) & 0x0F != 6:
        raise AssertionError("the first packet is not a public key")
    length_size = {0: 1, 1: 2, 2: 4}[tag & 0x03]
    length = int.from_bytes(data[1 : 1 + length_size], "big")
    packet = data[1 + length_size : 1 + length_size + length]
    if packet[0] != 4:
        raise AssertionError(f"key version {packet[0]}, not 4")
    digest = hashlib.sha1(b"\x99" + length.to_bytes(2, "big") + packet, usedforsecurity=False)
    return digest.hexdigest().upper()


def instructions(text):
    """The Dockerfile's instructions, one string each, continuation lines joined."""
    joined = re.sub(r"\\\n", " ", text)
    lines = [line.strip() for line in joined.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


class DockerfilePins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = DOCKERFILE.read_text(encoding="utf-8")
        cls.instructions = instructions(cls.text)
        cls.args = dict(
            re.match(r"ARG (\w+)=(\S+)", line).groups()
            for line in cls.instructions
            if re.match(r"ARG \w+=", line)
        )

    def test_python_base_is_pinned_by_index_digest(self):
        self.assertEqual(
            self.args["PYTHON_IMAGE"],
            f"docker.io/library/python:3.12-slim@{PYTHON_DIGEST}",
        )
        froms = [line for line in self.instructions if line.startswith("FROM ")]
        self.assertTrue(froms, "no FROM instruction")
        for line in froms:
            image = line.split()[1]
            self.assertIn(image, ("${PYTHON_IMAGE}", "${UV_IMAGE}", "base", "project"), line)

    def test_uv_is_copied_from_its_image_by_digest(self):
        self.assertEqual(self.args["UV_IMAGE"], f"ghcr.io/astral-sh/uv@{UV_DIGEST}")
        self.assertIn("FROM ${UV_IMAGE} AS uv", self.instructions)
        copies = [line for line in self.instructions if line.startswith("COPY --from=uv ")]
        self.assertTrue(copies, "uv is not copied from the uv stage")
        for line in copies:
            self.assertIn("/uv", line)

    def test_postgres_packages_are_pinned_from_pgdg_trixie(self):
        self.assertEqual(self.args["PG_MAJOR"], "17")
        self.assertEqual(self.args["PG_VERSION"], PG_VERSION)
        self.assertIn("trixie-pgdg", self.text)
        self.assertIn("https://apt.postgresql.org/pub/repos/apt", self.text)
        self.assertIn('"postgresql-${PG_MAJOR}=${PG_VERSION}"', self.text)
        self.assertIn('"postgresql-client-${PG_MAJOR}=${PG_VERSION}"', self.text)

    def test_the_postgres_repository_is_a_build_argument_with_pgdg_s_main_one_as_default(self):
        # Ticket 6.2 (#216), AC1: `reproduce.sh build` names PGDG's archive instead, once the
        # pinned build has left the main repository. The key is the same for both.
        self.assertEqual(self.args["PGDG_URI"], "https://apt.postgresql.org/pub/repos/apt")
        self.assertEqual(self.args["PGDG_SUITE"], "trixie-pgdg")
        self.assertIn('"URIs: ${PGDG_URI}"', self.text)
        self.assertIn('"Suites: ${PGDG_SUITE}"', self.text)

    def test_pgdg_key_is_committed_and_copied(self):
        # The runner's buildah 1.33.7 (Ubuntu 24.04) rejects `ADD --checksum` (AC1's
        # contingency, ADR 0009), so the key is committed.
        self.assertFalse([line for line in self.instructions if line.startswith("ADD ")])
        self.assertIn(f"COPY docker/{PGDG_KEY.name} {PGDG_KEY_TARGET}", self.instructions)
        self.assertIn(f"chmod 0644 {PGDG_KEY_TARGET}", self.text)
        self.assertIn(PGDG_KEY_FINGERPRINT, self.text)

    def test_committed_pgdg_key_has_the_pinned_digest_and_fingerprint(self):
        data = PGDG_KEY.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), PGDG_KEY_SHA256)
        self.assertEqual(primary_key_fingerprint(data.decode("ascii")), PGDG_KEY_FINGERPRINT)

    def test_comments_name_the_runner_buildah_of_adr_0009(self):
        # ADR 0009: the Paddock runner builds with buildah 1.33.7 on Ubuntu 24.04.
        for path in (DOCKERFILE, Path(__file__)):
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"buildah 1\.4\d")
                self.assertIn("buildah 1.33.7", text)

    def test_default_cluster_is_disabled(self):
        self.assertIn("create_main_cluster = false", self.text)

    def test_python_dependencies_come_from_the_lock(self):
        syncs = [line for line in self.instructions if "uv sync" in line]
        self.assertTrue(syncs, "no uv sync")
        for line in syncs:
            self.assertIn("--frozen", line)

    def test_no_syntax_directive_pulls_an_unpinned_frontend(self):
        self.assertNotRegex(self.text, r"(?im)^#\s*syntax\s*=")

    def test_uid_10001_can_read_the_project_whatever_the_umask_of_the_checkout(self):
        # Ticket 6.2 (#216): COPY keeps the modes of the host, and a grader may have unpacked the
        # archive with umask 077, or have files that others may write (umask 002): only root may
        # change the image's (#19). The modes are set after the last COPY, before any USER.
        lines = stages(self.instructions)[0]["project"][1]
        (opens,) = [n for n, line in enumerate(lines) if "chmod -R go-w,a+rX /app;" in line]
        self.assertTrue(lines[opens].startswith("RUN set -eux;"))
        self.assertGreater(opens, max(n for n, line in enumerate(lines) if sources_of(line)))
        self.assertFalse([line for line in lines if line.startswith("USER ")])

    def test_image_runs_as_uid_10001(self):
        users = [line for line in self.instructions if line.startswith("USER ")]
        self.assertEqual(users[-1:], ["USER 10001:10001"])


def stages(lines):
    """{stage name: (its FROM image, its instructions after FROM)}, and the names in order."""
    found, order = {}, []
    for line in lines:
        match = re.match(r"FROM (\S+) AS (\S+)$", line)
        if line.startswith("FROM "):
            if not match:
                raise AssertionError(f"a stage without a name: {line}")
            image, name = match.groups()
            found[name] = (image, [])
            order.append(name)
        elif order:
            found[order[-1]][1].append(line)
    return found, order


class GateStages(unittest.TestCase):
    """The host gates (ADR 0010, ticket 2b.1): the `check` and `unit` roles as RUN steps of a
    stage built on the image's own environment, which `make gate-lint`, `make gate-test` and
    `make coverage` build with a cache-only output, so no image is left behind."""

    @classmethod
    def setUpClass(cls):
        cls.stages, cls.order = stages(instructions(DOCKERFILE.read_text(encoding="utf-8")))

    def test_each_role_has_a_gate_stage_on_the_image_environment(self):
        for role in ("check", "unit"):
            with self.subTest(role=role):
                image, _ = self.stages[f"gate-{role}"]
                self.assertEqual(image, "project")
        self.assertEqual(self.stages["app"][0], "project")

    def test_a_gate_stage_runs_its_role_as_uid_10001_without_network(self):
        for role in ("check", "unit"):
            with self.subTest(role=role):
                _, lines = self.stages[f"gate-{role}"]
                self.assertEqual(
                    lines,
                    ["USER 10001:10001", f"RUN --network=none /app/docker/entrypoint.sh {role}"],
                )

    def test_the_image_is_still_the_default_target(self):
        # `make image` and the buildah job of eoa CI build the last stage, never a gate.
        self.assertEqual(self.order[-1], "app")
        _, lines = self.stages["app"]
        self.assertEqual(
            lines, ["USER 10001:10001", 'ENTRYPOINT ["/app/docker/entrypoint.sh"]', 'CMD ["hello"]']
        )

    def test_the_gate_stages_come_before_the_image(self):
        for role in ("check", "unit"):
            with self.subTest(role=role):
                self.assertLess(self.order.index(f"gate-{role}"), self.order.index("app"))


class BuildContext(unittest.TestCase):
    """docker/Dockerfile.dockerignore: an allowlist that still carries what the image's tests
    read."""

    @classmethod
    def setUpClass(cls):
        text = (ROOT / "docker" / "Dockerfile.dockerignore").read_text(encoding="utf-8")
        cls.lines = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]

    def test_context_is_an_allowlist(self):
        self.assertEqual(self.lines[0], "*")

    def test_the_adrs_are_in_the_context_for_the_integration_tests(self):
        # tests/integration/test_langgraph_facts.py reads docs/adr/0002-*.md inside the image.
        self.assertIn("!docs/adr/", self.lines)

    def test_the_rest_of_docs_stays_out(self):
        self.assertNotIn("!docs/", self.lines)
        self.assertNotIn("!docs", self.lines)

    def test_the_matrix_file_and_the_frozen_results_are_all_of_experiments(self):
        # Ticket 3.2, AC4: the entrypoint's `matrix` role reads /app/experiments/matrix.yaml in
        # the image, so the image fixes the matrix a result came from. Ticket 6.2 (#216), AC1:
        # the tests that run in the image verify the frozen results. The run directories
        # that `make matrix` leaves under experiments/runs/ never enter an image.
        of_experiments = [line for line in self.lines if "experiments" in line]
        self.assertEqual(of_experiments, ["!experiments/matrix.yaml", "!experiments/results/"])

    def test_the_script_of_the_grader_is_all_of_scripts(self):
        # Ticket 6.2 (#216), AC1: tests/integration/test_reproduce.py runs it in the image.
        of_scripts = [line for line in self.lines if "scripts" in line]
        self.assertEqual(of_scripts, ["!scripts/reproduce.sh"])

    def test_no_later_line_takes_the_matrix_file_out_again(self):
        # A later pattern wins: only the two bytecode patterns may follow the allowlist.
        after = self.lines[self.lines.index("!experiments/matrix.yaml") + 1 :]
        self.assertEqual(
            [line for line in after if not line.startswith("!")], ["**/__pycache__", "**/*.pyc"]
        )

    def test_the_project_stage_copies_each_allowed_path_by_name(self):
        # The image holds what the allowlist lets in and nothing else: the two root files first,
        # for the locked environment, then one COPY per allowed path, to the same path under
        # /app (the matrix file at the harness's default path). A path added to the allowlist
        # without its COPY, or the reverse, fails here.
        allowed = [line[1:] for line in self.lines if line.startswith("!")]
        self.assertEqual(allowed[:2], ["pyproject.toml", "uv.lock*"])
        found, _ = stages(instructions(DOCKERFILE.read_text(encoding="utf-8")))
        by_name = [f"COPY {path} /app/{path}" for path in allowed[2:]]
        self.assertEqual(
            [line for line in found["project"][1] if sources_of(line)],
            ["COPY pyproject.toml uv.lock ./", *by_name],
        )


def ignore_regex(pattern):
    """A .dockerignore pattern as a regular expression: `*` and `?` stay within one path
    component, `**` crosses them, `[...]` is a character class and a backslash escapes."""
    out, index = "", 0
    while index < len(pattern):
        char = pattern[index]
        if pattern.startswith("**/", index):
            out, index = out + "(.*/)?", index + 2
        elif pattern.startswith("**", index):
            out, index = out + ".*", index + 1
        elif char == "*":
            out += "[^/]*"
        elif char == "?":
            out += "[^/]"
        elif char == "[" and "]" in pattern[index:]:
            end = pattern.index("]", index)
            out, index = out + pattern[index : end + 1], end
        elif char == "\\" and index + 1 < len(pattern):
            out, index = out + re.escape(pattern[index + 1]), index + 1
        else:
            out += re.escape(char)
        index += 1
    return re.compile(out)


def excluded(source, patterns):
    """Whether the ignore file excludes a COPY source, as BuildKit's CopyIgnoredFile check
    asks it: the source's own text (a glob is not expanded) or one of its parent directories
    is matched, and the last pattern that matches decides."""
    path = posixpath.normpath(source)
    parts = path.split("/")
    candidates = ["/".join(parts[:count]) for count in range(1, len(parts) + 1)]
    out = False
    for pattern in patterns:
        keeps = pattern.startswith("!")
        regex = ignore_regex(posixpath.normpath(pattern[1:] if keeps else pattern))
        if any(regex.fullmatch(candidate) for candidate in candidates):
            out = not keeps
    return out


def sources_of(instruction):
    """The context paths a COPY or ADD instruction names: none when it copies from a stage."""
    words = instruction.split()
    if words[0] not in ("COPY", "ADD") or any(word.startswith("--from=") for word in words):
        return []
    return [word for word in words[1:] if not word.startswith("--")][:-1]


class NoCopyOfAnIgnoredPath(unittest.TestCase):
    """Ticket 4a.5 (#88), AC1: no COPY names a path the ignore file excludes, which BuildKit
    reports as a `CopyIgnoredFile` warning on every build, whatever the target."""

    @classmethod
    def setUpClass(cls):
        text = (ROOT / "docker" / "Dockerfile.dockerignore").read_text(encoding="utf-8")
        cls.patterns = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        cls.instructions = instructions(DOCKERFILE.read_text(encoding="utf-8"))

    def test_the_check_catches_the_two_forms_that_warned(self):
        # `COPY . /app/` under an allowlist, and a glob that only its expansion is allowed.
        allowlist = ["*", "!pyproject.toml", "!uv.lock", "!docker/", "!docs/adr/"]
        self.assertTrue(excluded(".", allowlist))
        self.assertTrue(excluded("uv.loc[k]", allowlist))
        self.assertTrue(excluded("docs/", allowlist))
        self.assertTrue(excluded("docker/__pycache__/", [*allowlist, "**/__pycache__"]))
        for source in ("pyproject.toml", "uv.lock", "docker/", "docker/hello.py", "docs/adr/"):
            with self.subTest(source=source):
                self.assertFalse(excluded(source, allowlist))

    def test_the_dockerfile_copies_from_the_context(self):
        named = [source for line in self.instructions for source in sources_of(line)]
        self.assertIn("pyproject.toml", named)
        self.assertGreater(len(named), 3, named)

    def test_no_copy_names_an_excluded_path(self):
        for line in self.instructions:
            for source in sources_of(line):
                with self.subTest(instruction=line, source=source):
                    self.assertFalse(
                        excluded(source, self.patterns),
                        f"CopyIgnoredFile: {source!r} is excluded by Dockerfile.dockerignore",
                    )


if __name__ == "__main__":
    unittest.main()
