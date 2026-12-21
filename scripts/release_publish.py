#!/usr/bin/env python3
"""Publish the release tag and GitHub Release of a release merge into `main` (#521, template ADR 0052).

The Release Publishing workflow (`.github/workflows/release.yml`) runs this script on every push
to `main`, the maintainer's merge of a release or hotfix PR, and on `workflow_dispatch` as a dry
run. It releases the newest `## [X.Y.Z]` section of `CHANGELOG.md` at the pushed commit:

1. `release_publishing` in `.agents/config.json` must be `ci`; `manual` (the default of an
   installed project) publishes nothing and exits 0.
2. The version facts must agree: a root `VERSION`, when the repository has one, holds `X.Y.Z`;
   in the template repository (it has `scripts/install_migrations.json`), `template_version`
   does too (template ADR 0049).
3. The open milestone whose title ends ` (vX.Y.Z)`, or a hotfix milestone's that starts
   `Hotfix vX.Y.Z — ` (#613), is found: exactly one, and its title passes
   `scripts/release_tag.py` (it is the tag message, template ADR 0041). `X.Y.Z` may have a
   fourth part, `X.Y.Z.N`, in a calendar-versioned project.
4. The Release title (`scripts/release_notes.py X.Y.Z --title --milestone "<title>"`) and the
   notes (`scripts/release_notes.py X.Y.Z`, the `### Highlights` summary) are built and checked.
5. The annotated tag `vX.Y.Z` is created on the pushed commit with the milestone title as its
   message and pushed; then `gh release create vX.Y.Z --verify-tag` publishes the Release with
   that title and notes, `--latest`, or `--prerelease` for a pre-release version.
6. The published Release's title (`gh release view vX.Y.Z --json name`) is compared with the one
   derived again from the tag (`release_notes.py X.Y.Z --title`). When they differ, the run fails
   and prints the `gh release edit` command that sets the derived title; it never edits the
   Release, which stays the maintainer's (template ADR 0052 decision 7, #620). A push run that
   finds the tag on the pushed commit and its Release published (a rerun) compares the title
   too, in `--plan` and without it, so a rerun stays red until the maintainer sets the title.

Every check runs before the first write, so a refusal writes nothing and names its cause. A rerun
creates only what is missing:

| Tag `vX.Y.Z` on the remote | Release | Outcome |
|---|---|---|
| missing | missing | steps 3 to 5 |
| on the pushed commit | missing | the Release only, titled from the tag's subject |
| on the pushed commit | published | nothing to do but step 6 (not in `--dry-run`) |
| on another commit | published | nothing to do (a later push, or a branch without the merge); refused on a push when `## [Unreleased]` has entries |
| on another commit | missing | refused |
| missing | present, or a draft | refused |
| lightweight | any | refused |

A `CHANGELOG.md` without a released `## [X.Y.Z]` section publishes nothing. On a push (not a
`--dry-run`), a newest version already released from another commit while `## [Unreleased]`
still has entries is refused: the release PR most likely forgot to rename that section.

    python3 scripts/release_publish.py [--dry-run | --plan] [--repo <owner/name>] [--config <path>]

`--dry-run` prints the tag message, the Release title and the notes it would publish and writes
nothing: no tag, no push, no Release. It runs in either `release_publishing` mode, for the
`workflow_dispatch` dry run. `--plan` is the publish job's first step: in `ci` mode it checks
and prints like `--dry-run`; in `manual` mode it reports nothing to publish and exits 0 without
reading the release. `--repo` defaults to `GITHUB_REPOSITORY`, else the GitHub repository of
`origin`. When `GITHUB_OUTPUT` is set, the script appends `action=<none|tag-and-release|release>`
and `version=<X.Y.Z>` to it, which the workflow reads to run the project's release hook only when
something is published. `gh` authenticates from `GH_TOKEN`; when it is set, each remote `git`
command (`ls-remote`, `fetch`, `push`) gets a credential helper that reads it when git asks, so
the workflow's checkout keeps no credential and no command line holds the token. The tag's tagger
is `RELEASE_TAGGER_NAME` and `RELEASE_TAGGER_EMAIL`, default the GitHub Actions bot.

Exit codes: 0 published, or nothing to publish; 1 refused before any write, a write failed, or
the published title differs from the derived one (the reason is on standard error); 2 usage error: a `release_publishing` value that is neither
`manual` nor `ci`, or no repository.
"""
import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

from release_tag import check_message  # noqa: E402

MODES = ("manual", "ci")
DEFAULT_MODE = "manual"
TAGGER = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")
# Three parts, or four in a calendar-versioned project (`0.26.45.1`, #613).
_SEMVER = r"\d+\.\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
_SECTION = re.compile(r"## \[([^\]]+)\]")
_ENTRY = re.compile(r"\s*[-*] \S")
# A credential helper that answers git's `get` with GH_TOKEN from the environment at that moment
# (template ADR 0052): the token is never on a command line or in .git/config.
CREDENTIAL_HELPER = ('!f() { test "$1" = get || return 0; echo username=x-access-token; '
                     'echo "password=$GH_TOKEN"; }; f')
_VERSION = re.compile(_SEMVER)
_REMOTE = re.compile(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                     r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?")


class Refused(Exception):
    """A check failed before any write; the message names the cause."""


class TitleMismatch(Exception):
    """The published Release's title is not the derived one; the message holds the fix."""


def run(command):
    """Run `command` (a list); (returncode, stdout, stderr)."""
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    return result.returncode, result.stdout, result.stderr


def newest_version(changelog):
    """The version of the first `## [X.Y.Z]` heading below `## [Unreleased]`, or None."""
    for line in changelog.splitlines():
        match = _SECTION.match(line)
        if match is None or match.group(1) == "Unreleased":
            continue
        if not _VERSION.fullmatch(match.group(1)):
            raise Refused(f"the newest CHANGELOG.md section `## [{match.group(1)}]` is not "
                          "MAJOR.MINOR.PATCH or MAJOR.MINOR.PATCH.MICRO")
        return match.group(1)
    return None


def unreleased_entries(changelog):
    """True when the `## [Unreleased]` section holds a list entry."""
    inside = False
    for line in changelog.splitlines():
        if line.startswith("## "):
            if inside:
                return False
            inside = line.startswith("## [Unreleased]")
        elif inside and _ENTRY.match(line):
            return True
    return False


def release_mode(config):
    """`manual` or `ci` from the config's release_publishing; ValueError for any other value."""
    mode = config.get("release_publishing", DEFAULT_MODE)
    if mode not in MODES:
        raise ValueError(f"release_publishing must be manual or ci, not {mode!r}")
    return mode


def milestone_for(version, titles):
    """The one milestone title ending ` (v<version>)`, or starting `Hotfix v<version> — ` for a
    hotfix milestone, which takes no `M<nn>` (#613); Refused when none or several match."""
    found = [title for title in titles
             if title.endswith(f" (v{version})") or title.startswith(f"Hotfix v{version} — ")]
    if not found:
        raise Refused(f"no open milestone ends with `(v{version})` or starts with "
                      f"`Hotfix v{version} — `; the release closes its milestone, "
                      "M<nn> — <Description> (vX.Y.Z), or Hotfix vX.Y.Z — <Summary>")
    if len(found) > 1:
        raise Refused(f"several open milestones end with `(v{version})`: "
                      + "; ".join(found))
    reason = check_message(version, found[0], found[0])
    if reason:
        raise Refused(f"the milestone title is not a release tag message: {reason}")
    return found[0]


def parse_remote_tag(output, tag):
    """(kind, commit) of `git ls-remote` output for `tag`: kind is None (missing),
    `lightweight` or `annotated`; commit is the commit the tag names."""
    refs = {}
    for line in output.splitlines():
        sha, _, ref = line.partition("\t")
        refs[ref.strip()] = sha.strip()
    if f"refs/tags/{tag}^{{}}" in refs:
        return "annotated", refs[f"refs/tags/{tag}^{{}}"]
    if f"refs/tags/{tag}" in refs:
        return "lightweight", refs[f"refs/tags/{tag}"]
    return None, None


class Publisher:
    """One run: `runner(command) -> (code, out, err)` runs every git and gh command, so tests
    can see each command and that a dry run issues no write."""

    def __init__(self, repo, config, runner=run, out=None, err=None,
                 python=sys.executable, tagger=TAGGER, env=None):
        self.repo, self.config, self.runner = repo, config, runner
        self.out, self.err = out or sys.stdout, err or sys.stderr
        self.python, self.tagger = python, tagger
        self.env = os.environ if env is None else env

    def remote(self, *args):
        """A git command that talks to origin: with GH_TOKEN set, git reads it through
        CREDENTIAL_HELPER (the checkout keeps no credential); without it, git's own setup."""
        if not self.env.get("GH_TOKEN"):
            return ["git", *args]
        return ["git", "-c", "credential.helper=", "-c", f"credential.helper={CREDENTIAL_HELPER}",
                *args]

    def say(self, text):
        print(f"release_publish: {text}", file=self.out)

    def call(self, command, what):
        code, stdout, stderr = self.runner(command)
        if code != 0:
            raise Refused(f"{what} failed: {(stderr or stdout).strip()}")
        return stdout

    def script(self, name, *args):
        return [self.python, str(SCRIPTS / name), *args]

    def head(self):
        return self.call(["git", "rev-parse", "HEAD"], "git rev-parse HEAD").strip()

    def show(self, sha, path):
        """The file at `sha`, or None when the commit has no such file."""
        code, stdout, _ = self.runner(["git", "show", f"{sha}:{path}"])
        return stdout if code == 0 else None

    def check_versions(self, sha, version):
        recorded = self.show(sha, "VERSION")
        if recorded is not None and recorded.strip() != version:
            raise Refused(f"VERSION holds {recorded.strip()!r}, but the newest CHANGELOG.md "
                          f"section is [{version}]")
        if self.show(sha, "scripts/install_migrations.json") is not None:
            template = self.config.get("template_version")
            if template != version:
                raise Refused(f".agents/config.json template_version is {template!r}, but the "
                              f"newest CHANGELOG.md section is [{version}]")

    def release_state(self, tag):
        """None (no Release), `draft` or `published`."""
        code, stdout, stderr = self.runner(
            ["gh", "release", "view", tag, "--repo", self.repo, "--json", "isDraft"])
        if code != 0:
            if "not found" in (stderr + stdout).lower():
                return None
            raise Refused(f"gh release view {tag} failed: {(stderr or stdout).strip()}")
        return "draft" if json.loads(stdout or "{}").get("isDraft") else "published"

    def open_milestones(self):
        stdout = self.call(["gh", "api", "--paginate",
                            f"repos/{self.repo}/milestones?state=open&per_page=100",
                            "--jq", ".[].title"], "listing the open milestones")
        return [line for line in stdout.splitlines() if line.strip()]

    def notes(self, version, ref=None):
        args = [version, "--repo", self.repo] + (["--ref", ref] if ref else [])
        return self.call(self.script("release_notes.py", *args),
                         f"release_notes.py {version}")

    def title(self, version, milestone=None):
        args = [version, "--title", "--repo", self.repo]
        args += ["--milestone", milestone] if milestone else []
        return self.call(self.script("release_notes.py", *args),
                         f"release_notes.py {version} --title").strip()

    def plan(self, sha, push=True):
        """(action, version, details) where action is none, tag-and-release, release, or
        published: the tag on `sha` and its Release exist, so nothing is written but a push
        run checks the title again (#620). `push` is false for the dispatch dry run, which may
        run on a branch with unreleased entries."""
        changelog = self.show(sha, "CHANGELOG.md")
        if changelog is None:
            return "none", None, "the commit has no CHANGELOG.md"
        version = newest_version(changelog)
        if version is None:
            return "none", None, "CHANGELOG.md has no released `## [X.Y.Z]` section"
        tag = f"v{version}"
        self.check_versions(sha, version)
        kind, tagged = parse_remote_tag(
            self.call(self.remote("ls-remote", "origin", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"),
                      "git ls-remote origin"), tag)
        if kind == "lightweight":
            raise Refused(f"{tag} on the remote is a lightweight tag; release tags are annotated")
        release = self.release_state(tag)
        if release == "draft":
            raise Refused(f"a draft Release {tag} exists; publish or delete it by hand")
        if kind is None:
            if release is not None:
                raise Refused(f"a Release {tag} exists, but the tag {tag} is not on the remote")
            milestone = milestone_for(version, self.open_milestones())
            details = {"message": milestone, "title": self.title(version, milestone),
                       "notes": self.notes(version, ref=sha)}
            return "tag-and-release", version, details
        if tagged != sha:
            # Released from another commit: a later push to main, or a dry run on a branch
            # that does not hold the release merge. Nothing is left to write.
            if release == "published":
                if push and unreleased_entries(changelog):
                    raise Refused(f"{tag} was released at {tagged[:12]}, but CHANGELOG.md has "
                                  "entries under `## [Unreleased]`: if this push is a release, "
                                  "its PR did not rename it to `## [X.Y.Z]` and nothing would "
                                  "be published; rename it in a new release PR")
                return "none", version, f"{tag} was released at {tagged[:12]}; no new section"
            ancestor = self.runner(["git", "merge-base", "--is-ancestor", tagged, sha])[0] == 0
            raise Refused(f"{tag} exists on commit {tagged[:12]}, not on the pushed commit "
                          f"{sha[:12]}" + ("" if ancestor else ", and is not in its history"))
        if release == "published":
            return "published", version, f"{tag} and its Release already exist"
        self.call(self.remote("fetch", "--no-tags", "origin", f"+refs/tags/{tag}:refs/tags/{tag}"),
                  f"fetching {tag}")
        subject = self.call(["git", "for-each-ref", f"refs/tags/{tag}", "--format=%(contents:subject)"],
                            f"reading {tag}").strip()
        reason = check_message(version, subject)
        if reason:
            raise Refused(f"the message of {tag} is not a release tag message: {reason}")
        details = {"message": subject, "title": self.title(version),
                   "notes": self.notes(version)}
        return "release", version, details

    def publish(self, action, version, sha, details):
        tag = f"v{version}"
        if action == "tag-and-release":
            name, email = self.tagger
            self.call(["git", "-c", f"user.name={name}", "-c", f"user.email={email}",
                       "tag", "-a", tag, "-m", details["message"], sha], f"git tag {tag}")
            # The notes link the section at the tag, as the maintainer's steps did.
            details["notes"] = self.notes(version)
            self.call(self.remote("push", "origin", f"refs/tags/{tag}:refs/tags/{tag}"),
                      f"git push origin {tag}")
            self.say(f"pushed the tag {tag} on {sha[:12]}")
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                         encoding="utf-8") as handle:
            handle.write(details["notes"])
        try:
            latest = "--prerelease" if "-" in version else "--latest"
            self.call(["gh", "release", "create", tag, "--repo", self.repo, "--verify-tag",
                       "--title", details["title"], "--notes-file", handle.name, latest],
                      f"gh release create {tag}")
        finally:
            os.unlink(handle.name)
        self.say(f"published the Release {tag}: {details['title']}")
        self.check_title(version)

    def check_title(self, version):
        """Compare the published Release's title with the one derived again from the tag (#620).

        A mismatch raises TitleMismatch with the `gh release edit` command; it edits nothing,
        since agents and CI never edit a Release (template ADR 0052 decision 7)."""
        tag = f"v{version}"
        stdout = self.call(["gh", "release", "view", tag, "--repo", self.repo, "--json", "name"],
                           f"gh release view {tag}")
        published = json.loads(stdout or "{}").get("name") or ""
        derived = self.title(version)
        if published != derived:
            command = shlex.join(["gh", "release", "edit", tag, "--repo", self.repo,
                                  "--title", derived])
            raise TitleMismatch(f"the published Release {tag} is titled {published!r}, not the "
                                f"derived {derived!r}; the maintainer sets it with:\n{command}\n"
                                "(agents and CI never edit a Release, template ADR 0052 "
                                "decision 7)")
        self.say(f"the published title matches: {derived}")

    def main(self, dry_run, output=None, plan=False):
        """`dry_run`: the dispatch dry run, in either mode. `plan`: the publish job's check,
        which in manual mode reports nothing to publish without reading the release."""
        mode = release_mode(self.config)
        if mode == "manual":
            self.say("release_publishing is manual: the maintainer tags and publishes "
                     "(set it to ci to publish from CI, template ADR 0052)")
            if plan or not dry_run:
                write_output(output, "none", None)
                return 0
        push = plan or not dry_run
        dry_run = dry_run or plan
        sha = self.head()
        try:
            action, version, details = self.plan(sha, push=push)
        except Refused as error:
            print(f"release_publish: refused, nothing written: {error}", file=self.err)
            return 1
        write_output(output, action if mode == "ci" and action != "published" else "none",
                     version)
        if action in ("none", "published"):
            self.say(f"nothing to publish: {details}")
            if action == "none" or not push:
                return 0
            # A rerun after a title mismatch: the Release exists, so the run stays red until
            # the maintainer sets the derived title; it never edits the Release (#620).
            try:
                self.check_title(version)
            except (Refused, TitleMismatch) as error:
                print(f"release_publish: {error}", file=self.err)
                return 1
            return 0
        self.say(f"{'would publish' if dry_run else 'publishing'} v{version} on {sha[:12]} "
                 f"({action})")
        print(f"Tag message: {details['message']}", file=self.out)
        print(f"Release title: {details['title']}", file=self.out)
        print("Release notes:", file=self.out)
        print(details["notes"].rstrip("\n"), file=self.out)
        if dry_run:
            self.say("dry run: nothing written")
            return 0
        try:
            self.publish(action, version, sha, details)
        except Refused as error:
            print(f"release_publish: {error}; rerun the workflow to create what is missing",
                  file=self.err)
            return 1
        except TitleMismatch as error:
            print(f"release_publish: {error}", file=self.err)
            return 1
        return 0


def write_output(path, action, version):
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"action={action}\nversion={version or ''}\n")


def repository(explicit, runner=run):
    if explicit:
        return explicit
    if os.environ.get("GITHUB_REPOSITORY"):
        return os.environ["GITHUB_REPOSITORY"]
    code, stdout, _ = runner(["git", "remote", "get-url", "origin"])
    match = _REMOTE.fullmatch(stdout.strip()) if code == 0 else None
    return match.group(1) if match else None


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Tag and publish the newest CHANGELOG.md release from CI (template ADR 0052).")
    when = parser.add_mutually_exclusive_group()
    when.add_argument("--dry-run", action="store_true",
                      help="print the tag message, title and notes; write nothing")
    when.add_argument("--plan", action="store_true",
                      help="the publish job's check: --dry-run in ci mode, nothing in manual")
    parser.add_argument("--repo", help="owner/name; default: GITHUB_REPOSITORY, else origin's")
    parser.add_argument("--config", default=str(ROOT / ".agents" / "config.json"),
                        help="the config with release_publishing")
    args = parser.parse_args(argv)
    try:
        with open(args.config, encoding="utf-8") as handle:
            config = json.load(handle)
        release_mode(config)
    except (OSError, ValueError) as error:
        print(f"release_publish: {error}", file=sys.stderr)
        return 2
    repo = repository(args.repo)
    if repo is None:
        print("release_publish: no repository; pass --repo <owner/name>", file=sys.stderr)
        return 2
    tagger = (os.environ.get("RELEASE_TAGGER_NAME") or TAGGER[0],
              os.environ.get("RELEASE_TAGGER_EMAIL") or TAGGER[1])
    return Publisher(repo, config, tagger=tagger).main(args.dry_run, os.environ.get("GITHUB_OUTPUT"),
                                                       plan=args.plan)


if __name__ == "__main__":
    sys.exit(main())
