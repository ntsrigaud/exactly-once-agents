"""One run through the run protocol (ticket 3.2, AC1; ADR 0005, Sections 4 and 5).

`eoa.harness.run.run_one` is the harness's part of the protocol: it leaves the run directory
with its six files, in the protocol's order, and gives the run to the checker. The stack is
`FakeStack` (conftest.py); `tests/integration/test_harness.py` runs the same code on the real
one, under either launcher.
"""

from __future__ import annotations

import errno
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from harness_fakes import GIT_SHA, IMAGE_ID, IMAGE_VERSIONS, FakeStack

from eoa.checker.files import InputError
from eoa.checker.verdict import judge, read_ledger
from eoa.harness import HarnessError, run
from eoa.services import contract
from eoa.services.contract import RunConfig, Variants, Verdict


def config(run_id: str = "p1-w1-sync-none-none-s000", fault: str = "none") -> RunConfig:
    return RunConfig.from_json({"run_id": run_id, "durability": "sync", "fault": fault})


VERSIONS: dict[str, Any] = {**IMAGE_VERSIONS, "launcher": "allinone", "git_sha": GIT_SHA}


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# --- AC1: the run directory -------------------------------------------------------------------


def test_a_run_leaves_the_six_files_of_its_run_directory(tmp_path: Path, stack: FakeStack) -> None:
    result = run.run_one(config(), tmp_path, stack, VERSIONS)
    directory = contract.run_dir(tmp_path, "p1-w1-sync-none-none-s000")
    assert result.directory == directory
    assert sorted(path.name for path in directory.iterdir()) == sorted(contract.RUN_DIR_FILES)
    assert RunConfig.from_json(read(directory / "config.json")) == config()
    assert read(directory / "versions.json") == VERSIONS
    assert (directory / "events.jsonl").read_text(encoding="utf-8") == stack.events(config().run_id)


def test_the_ledger_file_holds_the_runs_rows_of_both_ledgers(
    tmp_path: Path, stack: FakeStack
) -> None:
    result = run.run_one(config(fault="T4"), tmp_path, stack, VERSIONS)
    lines = (result.directory / "ledger.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == ",".join(contract.LEDGER_COLUMNS)
    assert [line.split(",")[:2] for line in lines[1:]] == [
        ["1", "payments.charge"],
        ["2", "payments.charge"],
        ["1", "email.send"],
    ]
    # A NULL idempotency key is an empty value; the time is ISO 8601 with its offset.
    assert lines[1].split(",")[3:] == ["", config().run_id, "2026-12-23T09:00:00.100000+00:00"]
    # The checker reads it as the run's ledger.
    assert read_ledger(result.directory, config().run_id) == {
        "payments.charge": [1, 2],
        "email.send": [1],
    }


def test_the_state_file_holds_the_final_state_without_messages(
    tmp_path: Path, stack: FakeStack
) -> None:
    result = run.run_one(config(), tmp_path, stack, VERSIONS)
    assert read(result.directory / "state.json") == {
        "run_id": config().run_id,
        "amount_cents": 1250,
        "email": "customer@example.test",
        "charge_id": 1,
        "email_id": 1,
        "done": True,
    }


def test_final_state_keeps_the_keys_the_state_holds_and_never_a_null() -> None:
    assert run.final_state({}) == {}
    assert run.final_state({"messages": [object()], "run_id": "r", "charge_id": None}) == {
        "run_id": "r"
    }
    # A channel that is not a key of W1's state, as a checkpoint taken mid-run holds.
    assert run.final_state({"branch:to:notify": None, "__start__": {"x": 1}, "done": True}) == {
        "done": True
    }
    assert "messages" not in run.STATE_KEYS
    assert set(run.STATE_KEYS) == {
        "run_id",
        "amount_cents",
        "email",
        "charge_id",
        "email_id",
        "done",
    }


def test_the_verdict_file_is_the_checkers(tmp_path: Path, stack: FakeStack) -> None:
    clean = run.run_one(config(), tmp_path, stack, VERSIONS)
    assert clean.status == "run_complete"
    assert clean.verdict == Verdict.from_json(read(clean.directory / "verdict.json"))
    assert clean.verdict == judge(clean.directory)
    assert (clean.verdict.duplicates, clean.verdict.missing, clean.verdict.restarts) == (0, 0, 0)
    crashed = run.run_one(config("p1-w1-sync-none-T4-s000", fault="T4"), tmp_path, stack, VERSIONS)
    assert (crashed.verdict.duplicates, crashed.verdict.restarts) == (1, 1)
    assert crashed.verdict.belief_mismatch is True


def test_a_result_names_the_tool_whose_effect_is_duplicated(
    tmp_path: Path, stack: FakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The verdict counts duplicates over both tools (ADR 0005, Section 6); the result also
    # says of which tool, so an expectation of a duplicate charge is not met by a second email.
    clean = run.run_one(config(), tmp_path, stack, VERSIONS)
    assert clean.duplicated == {}
    crashed = run.run_one(config("p1-w1-sync-none-T4-s000", fault="T4"), tmp_path, stack, VERSIONS)
    assert crashed.duplicated == {"payments.charge": 1}
    ledger = stack.ledger
    monkeypatch.setattr(
        stack,
        "ledger",
        lambda run_id: [*ledger(run_id), stack._effect("email", run_id, 600)],
    )
    both = run.run_one(config("p1-w1-sync-none-T4-s001", fault="T4"), tmp_path, stack, VERSIONS)
    assert both.duplicated == {"payments.charge": 1, "email.send": 1}
    assert both.verdict.duplicates == 2


def test_the_steps_run_in_the_order_of_the_protocol(tmp_path: Path, stack: FakeStack) -> None:
    run_id = config().run_id
    run.run_one(config(), tmp_path, stack, VERSIONS)
    assert stack.calls == [
        ("set_variants", "payments", run_id),
        ("set_variants", "email", run_id),
        ("run", run_id),
        ("events", run_id),
        ("ledger", run_id),
        ("state", run_id),
    ]


def test_each_service_gets_the_variants_the_run_derives(tmp_path: Path, stack: FakeStack) -> None:
    lost = RunConfig.from_json(
        {"run_id": "p1-w1-sync-none-T3-s000", "durability": "sync", "fault": "T3", "occurrence": 2}
    )
    run.run_one(lost, tmp_path, stack, VERSIONS)
    assert stack.variants == {
        ("payments", lost.run_id): Variants(fault="lost_reply", occurrence=2),
        ("email", lost.run_id): Variants(),
    }


def test_the_configuration_and_versions_are_written_before_the_run_starts(
    tmp_path: Path,
) -> None:
    stack = FakeStack(fail_at="set_variants")
    with pytest.raises(HarnessError):
        run.run_one(config(), tmp_path, stack, VERSIONS)
    directory = contract.run_dir(tmp_path, config().run_id)
    assert sorted(path.name for path in directory.iterdir()) == ["config.json", "versions.json"]


def test_a_failed_run_is_judged_like_any_other(tmp_path: Path) -> None:
    result = run.run_one(config(), tmp_path, FakeStack(status="run_failed"), VERSIONS)
    assert result.status == "run_failed"
    assert (result.directory / "verdict.json").is_file()


# --- What stops a run -------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["set_variants", "run", "events", "ledger", "state"])
def test_a_step_the_stack_fails_stops_the_run_naming_it(tmp_path: Path, step: str) -> None:
    with pytest.raises(HarnessError) as caught:
        run.run_one(config(), tmp_path, FakeStack(fail_at=step), VERSIONS)
    assert config().run_id in str(caught.value)
    assert f"{step} failed" in str(caught.value)
    assert not (contract.run_dir(tmp_path, config().run_id) / "verdict.json").exists()


def test_a_run_id_is_run_once(tmp_path: Path, stack: FakeStack) -> None:
    run.run_one(config(), tmp_path, stack, VERSIONS)
    with pytest.raises(HarnessError, match="exists already"):
        run.run_one(config(), tmp_path, stack, VERSIONS)
    assert [call[0] for call in stack.calls].count("run") == 1


@pytest.mark.parametrize(
    "reply",
    [
        {"run_id": "another", "status": "run_complete", "restarts": 0},
        {"run_id": "p1-w1-sync-none-none-s000", "status": "running", "restarts": 0},
        {"status": "run_complete"},
        ["run_complete"],
    ],
)
def test_a_reply_that_is_not_this_runs_end_stops_the_run(
    tmp_path: Path, stack: FakeStack, reply: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stack, "run", lambda config: reply)
    with pytest.raises(HarnessError, match="agent host replied"):
        run.run_one(config(), tmp_path, stack, VERSIONS)


def test_a_run_the_checker_cannot_judge_stops_naming_the_file(
    tmp_path: Path, stack: FakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stack, "events", lambda run_id: '{"event": "run_start"}\n')
    with pytest.raises(HarnessError, match=r"events\.jsonl"):
        run.run_one(config(), tmp_path, stack, VERSIONS)
    assert not (contract.run_dir(tmp_path, config().run_id) / "verdict.json").exists()


def test_a_state_that_is_not_json_stops_the_run(
    tmp_path: Path, stack: FakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stack, "state", lambda run_id: {"done": object()})
    with pytest.raises(HarnessError, match=r"state\.json"):
        run.run_one(config(), tmp_path, stack, VERSIONS)


# --- A run directory that cannot be written: a run that could not be made (#97) -----------------


@pytest.mark.parametrize("name", contract.RUN_DIR_FILES)
def test_a_file_of_the_run_directory_that_cannot_be_written_stops_the_run_naming_it(
    tmp_path: Path, stack: FakeStack, disk_full: Callable[[str], None], name: str
) -> None:
    # A full disk is no defect of the harness: the run could not be made, which the command
    # line reports with status 2 and this one line, for each of the six files alike.
    disk_full(name)
    with pytest.raises(HarnessError) as caught:
        run.run_one(config(), tmp_path, stack, VERSIONS)
    assert str(contract.run_dir(tmp_path, config().run_id) / name) in str(caught.value)
    assert "No space left on device" in str(caught.value)


def test_a_run_directory_that_cannot_be_created_stops_the_run_naming_it(
    tmp_path: Path, stack: FakeStack
) -> None:
    # A root under a regular file: no user, root included, makes a directory there.
    (tmp_path / "file").write_text("", encoding="utf-8")
    root = tmp_path / "file" / "root"
    with pytest.raises(HarnessError, match="cannot be created") as caught:
        run.run_one(config(), root, stack, VERSIONS)
    assert str(contract.run_dir(root, config().run_id)) in str(caught.value)
    assert stack.calls == []


@pytest.mark.parametrize("target", ["nothing", "link"], ids=["dangling", "loop"])
def test_a_run_directory_under_a_symlink_to_nothing_cannot_be_created(
    tmp_path: Path, stack: FakeStack, target: str
) -> None:
    # `mkdir` answers "File exists" for a symbolic link that leads nowhere, in the path of a
    # run directory that does not exist: "exists already, take a new prefix" would be the wrong
    # reason (#117, AC2). The command line refuses such a root first; this is the same answer
    # for a link made after its check.
    link = tmp_path / "link"
    link.symlink_to(tmp_path / target)
    directory = contract.run_dir(link / "root", config().run_id)
    with pytest.raises(HarnessError, match="cannot be created") as caught:
        run.run_one(config(), link / "root", stack, VERSIONS)
    assert str(directory) in str(caught.value)
    assert "exists already" not in str(caught.value)
    assert stack.calls == []


def test_a_run_directory_whose_own_name_is_a_link_exists_already(
    tmp_path: Path, stack: FakeStack
) -> None:
    # What is at the run directory's own name is there, whatever it is: the id was used.
    directory = contract.run_dir(tmp_path, config().run_id)
    directory.parent.mkdir(parents=True)
    directory.symlink_to(tmp_path / "nothing")
    with pytest.raises(HarnessError, match="exists already"):
        run.run_one(config(), tmp_path, stack, VERSIONS)
    assert stack.calls == []


# --- A verdict the disk cut short is no verdict (#117, AC4) -------------------------------------


def test_a_verdict_the_disk_cut_short_is_removed_so_the_run_has_none(
    tmp_path: Path, stack: FakeStack, disk_fills_at_the_verdict: Callable[[], None]
) -> None:
    # A run directory that holds a `verdict.json` is a result (ADR 0005, Section 5), and the
    # host's copy of `make matrix` tells by the file being there. An empty one, which a disk
    # that fills at that write leaves, must not stay: the run was not made, so it has none.
    disk_fills_at_the_verdict()
    with pytest.raises(HarnessError, match="No space left on device") as caught:
        run.run_one(config(), tmp_path, stack, VERSIONS)
    directory = contract.run_dir(tmp_path, config().run_id)
    assert sorted(path.name for path in directory.iterdir()) == sorted(
        set(contract.RUN_DIR_FILES) - {"verdict.json"}
    )
    assert "could not be removed" not in str(caught.value)


def test_a_cut_short_verdict_that_cannot_be_removed_is_named_as_no_verdict(
    tmp_path: Path,
    stack: FakeStack,
    disk_fills_at_the_verdict: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Then the file stays, and the one line the operator gets says that it is no verdict.
    def unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(errno.EACCES, "Permission denied", str(self))

    disk_fills_at_the_verdict()
    monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(HarnessError, match="No space left on device") as caught:
        run.run_one(config(), tmp_path, stack, VERSIONS)
    path = contract.run_dir(tmp_path, config().run_id) / "verdict.json"
    assert f"{path} could not be removed" in str(caught.value)
    assert "it is no verdict" in str(caught.value)
    assert "Permission denied" in str(caught.value)


# --- Only bad input is bad input: a defect of the checker is no `HarnessError` (#97) ------------


@pytest.mark.parametrize("defect", [ValueError("a defect"), KeyError("a defect")])
def test_a_defect_of_the_checker_is_not_a_run_the_checker_cannot_judge(
    tmp_path: Path, stack: FakeStack, monkeypatch: pytest.MonkeyPatch, defect: Exception
) -> None:
    # `InputError` is what the checker raises for a file; any other `ValueError` of its own
    # logic reaches the command line's last handler, status 70, as it does in the checker.
    def write_verdict(run_dir: Path) -> Verdict:
        raise defect

    monkeypatch.setattr(run, "write_verdict", write_verdict)
    with pytest.raises(type(defect)) as caught:
        run.run_one(config(), tmp_path, stack, VERSIONS)
    assert caught.value is defect


def test_input_the_checker_refuses_is_a_run_the_checker_cannot_judge(
    tmp_path: Path, stack: FakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    def write_verdict(run_dir: Path) -> Verdict:
        raise InputError(f"{run_dir / 'state.json'}: done 7 must be true or false")

    monkeypatch.setattr(run, "write_verdict", write_verdict)
    with pytest.raises(HarnessError, match=r"cannot judge it: .*state\.json"):
        run.run_one(config(), tmp_path, stack, VERSIONS)


# --- AC1: versions.json -----------------------------------------------------------------------


def test_versions_are_the_images_plus_the_launcher_the_host_and_the_commit(
    env: dict[str, str], image_versions: Path
) -> None:
    found = run.versions(env, image_versions)
    assert {key: found[key] for key in IMAGE_VERSIONS} == IMAGE_VERSIONS
    assert found["launcher"] == "allinone"
    assert found["git_sha"] == GIT_SHA
    assert isinstance(found["host"], str) and found["host"]
    assert isinstance(found["arch"], str) and found["arch"]
    assert isinstance(found["kernel"], str) and found["kernel"]
    assert found["image_id"] == IMAGE_ID
    # The fields the harness adds to the image's, as ADR 0005, Section 5 names them; the command
    # line adds the last two (test_cli.py).
    assert set(found) == set(IMAGE_VERSIONS) | set(run.VERSION_FIELDS[:-2])
    assert run.VERSION_FIELDS == (
        "launcher",
        "host",
        "arch",
        "kernel",
        "git_sha",
        "image_id",
        "matrix_file",
        "matrix_sha256",
    )


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "unknown",
        "8da10a247c54",
        "sha256:abc",
        "a" * 64,
        "sha256:" + "A" * 64,
        "sha256:" + "a" * 63,
        "sha256:" + "a" * 65,
        "sha512:" + "a" * 64,
        "eoa-app:9a9aa5d3559b",
    ],
)
def test_the_image_id_must_be_set(
    env: dict[str, str], image_versions: Path, value: str | None
) -> None:
    # The story of ticket 3.2: every result is tied to a commit and an image digest. Without
    # the digest no run starts, as without the commit: a result without one cannot be made.
    if value is None:
        del env["EOA_IMAGE_ID"]
    else:
        env["EOA_IMAGE_ID"] = value
    with pytest.raises(HarnessError, match="EOA_IMAGE_ID"):
        run.versions(env, image_versions)


def test_the_image_id_is_recorded_as_the_launcher_gave_it(
    env: dict[str, str], image_versions: Path
) -> None:
    other = "sha256:" + "0123456789abcdef" * 4
    assert run.versions({**env, "EOA_IMAGE_ID": other}, image_versions)["image_id"] == other


@pytest.mark.parametrize("value", [None, "", "unknown", "2B36CBC", "2b36cb", "g" * 40, "a" * 41])
def test_the_commit_must_be_set(
    env: dict[str, str], image_versions: Path, value: str | None
) -> None:
    if value is None:
        del env["EOA_GIT_SHA"]
    else:
        env["EOA_GIT_SHA"] = value
    with pytest.raises(HarnessError, match="EOA_GIT_SHA"):
        run.versions(env, image_versions)


def test_a_short_commit_is_a_commit(env: dict[str, str], image_versions: Path) -> None:
    assert run.versions({**env, "EOA_GIT_SHA": "2b36cbc"}, image_versions)["git_sha"] == "2b36cbc"


def test_the_launcher_must_be_set(env: dict[str, str], image_versions: Path) -> None:
    del env["EOA_LAUNCHER"]
    with pytest.raises(HarnessError, match="EOA_LAUNCHER"):
        run.versions(env, image_versions)


def test_the_images_versions_must_be_readable(env: dict[str, str], tmp_path: Path) -> None:
    with pytest.raises(HarnessError, match=r"no-such\.json"):
        run.versions(env, tmp_path / "no-such.json")
    damaged = tmp_path / "damaged.json"
    damaged.write_text("[1]", encoding="utf-8")
    with pytest.raises(HarnessError, match=r"damaged\.json"):
        run.versions(env, damaged)
    damaged.write_text("{", encoding="utf-8")
    with pytest.raises(HarnessError, match=r"damaged\.json"):
        run.versions(env, damaged)
