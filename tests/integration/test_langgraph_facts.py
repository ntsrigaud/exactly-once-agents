"""LangGraph facts the logical-step key and the crash points rest on (ticket 1.2, ADR 0002).

Pinned versions: `langgraph` 1.3.4 and `langgraph-checkpoint-postgres` 3.3.0, on Postgres.

Each scenario runs a graph in a child process (this file run as a script) that kills itself
with SIGKILL at a chosen crash point, then resumes the same thread in a fresh child process.
Every node execution records what it saw in `eoa_spike_obs` on its own autocommit connection:
that row is both the observation (AC1) and the side effect whose count says whether the node
re-ran (AC2, AC3).

Graph: START -> {a, b} -> c. `a` is the node under test, `b` its sibling in the same super-step,
`c` the join. Crash points:

- `t4`: inside `a`, after its effect, before it returns.
- `t5`: `a` returned and its pending writes are saved (and, outside `exit`, the checkpoint its
  super-step started from is saved); `b` then crashes before the super-step's own checkpoint.
  Under `exit` nothing is saved during the run, so `b` crashes once `a` has returned.
- `race`: `a` returned, the saver is about to store its writes; the process dies before the
  write reaches Postgres (the T5-to-T4 race, forced at the saver's `put_writes`).
- `gap`: the save of the step 0 checkpoint (the one `a`'s super-step starts from) is slowed;
  `a` runs, records, and crashes. Under `async` `a` runs before that checkpoint is durable.

The module skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` names a Postgres
database (for example `postgresql://postgres:<pw>@127.0.0.1:55432/postgres`).
"""

from __future__ import annotations

import ast
import importlib.metadata
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import tokenize
import tomllib
import uuid
from pathlib import Path
from typing import Any, TypedDict

# Skip only when the packages are absent (the host gates run without them); once they are
# installed, a renamed API below must fail the module, not skip it, so a pin move is guarded.
HAVE_LANGGRAPH = all(
    importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg")
)

if HAVE_LANGGRAPH:
    import psycopg
    from langchain_core.runnables import RunnableConfig
    from langgraph.checkpoint.postgres import PostgresSaver
    from langgraph.errors import EmptyInputError
    from langgraph.graph import START, StateGraph
    from langgraph.runtime import Runtime

DSN_ENV = "EOA_PG_DSN"
CHILD_TIMEOUT_S = 60
T5_WAIT_S = 10.0
GAP_DELAY_S = 3.0

OBS_DDL = """
CREATE TABLE IF NOT EXISTS eoa_spike_obs (
    id BIGSERIAL PRIMARY KEY,
    thread_id TEXT NOT NULL,
    phase TEXT NOT NULL,
    node TEXT NOT NULL,
    data JSONB NOT NULL
)
"""

# --------------------------------------------------------------------------------------------
# Child process: build the graph, run one phase, crash where the scenario says.
# --------------------------------------------------------------------------------------------

if HAVE_LANGGRAPH:

    class State(TypedDict, total=False):
        x_in: str  # the input; only `a` writes `a_out`, so a write to it is `a`'s
        a_out: str
        b_out: str
        c_out: str

    class SpikeSaver(PostgresSaver):
        """A PostgresSaver with crash and delay hooks; the stored data is untouched."""

        scenario: str = "none"

        def put(self, config, checkpoint, metadata, new_versions):  # type: ignore[override]
            if self.scenario == "gap" and metadata.get("step") == 0:
                time.sleep(GAP_DELAY_S)
            return super().put(config, checkpoint, metadata, new_versions)

        def put_writes(self, config, writes, task_id, task_path=""):  # type: ignore[override]
            if self.scenario == "race" and any(chan == "a_out" for chan, _ in writes):
                if not A_RETURNED.is_set():
                    raise RuntimeError("a's writes reached the saver before a returned")
                _crash()
            return super().put_writes(config, writes, task_id, task_path)


A_RETURNED = threading.Event()


def _crash() -> None:
    sys.stdout.flush()
    os.kill(os.getpid(), signal.SIGKILL)


def _record(dsn: str, phase: str, node: str, config: Any, runtime: Any) -> None:
    conf = config["configurable"]
    meta = config["metadata"]
    info = runtime.execution_info
    data = {
        "thread_id": conf.get("thread_id"),
        "langgraph_step": meta.get("langgraph_step"),
        "langgraph_node": meta.get("langgraph_node"),
        "langgraph_path": list(meta.get("langgraph_path", ())),
        "langgraph_triggers": list(meta.get("langgraph_triggers", ())),
        "checkpoint_ns": conf.get("checkpoint_ns"),
        "langgraph_checkpoint_ns": meta.get("langgraph_checkpoint_ns"),
        "configurable_has_checkpoint_id": "checkpoint_id" in conf,
        "configurable_checkpoint_id": conf.get("checkpoint_id"),
        "checkpoint_map_root": conf.get("checkpoint_map", {}).get(""),
        "exec_checkpoint_id": info.checkpoint_id,
        "exec_task_id": info.task_id,
        "pregel_task_id": conf.get("__pregel_task_id"),
        "exec_thread_id": info.thread_id,
        "node_attempt": info.node_attempt,
    }
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO eoa_spike_obs (thread_id, phase, node, data) VALUES (%s, %s, %s, %s)",
            (conf.get("thread_id"), phase, node, json.dumps(data)),
        )


def _wait_for_t5(dsn: str, thread_id: str, durability: str) -> None:
    """Block until `a` is at T5: returned, writes saved, start checkpoint saved."""
    if not A_RETURNED.wait(T5_WAIT_S):
        raise RuntimeError("a never returned")
    if durability == "exit":
        time.sleep(0.3)  # nothing is saved during an exit run; let a's commit callback finish
        return
    deadline = time.monotonic() + T5_WAIT_S
    with psycopg.connect(dsn, autocommit=True) as conn:
        while time.monotonic() < deadline:
            writes = conn.execute(
                "SELECT count(*) FROM checkpoint_writes WHERE thread_id = %s AND channel = 'a_out'",
                (thread_id,),
            ).fetchone()[0]
            start = conn.execute(
                "SELECT count(*) FROM checkpoints WHERE thread_id = %s"
                " AND (metadata->>'step')::int = 0",
                (thread_id,),
            ).fetchone()[0]
            if writes and start:
                return
            time.sleep(0.05)
    raise RuntimeError("a's writes or the step 0 checkpoint never reached Postgres")


def build_graph(dsn: str, thread_id: str, durability: str, scenario: str, phase: str):
    crashing = phase == "run"

    def node_a(state: State, config: RunnableConfig, runtime: Runtime) -> State:
        _record(dsn, phase, "a", config, runtime)
        if crashing and scenario in ("t4", "gap"):
            _crash()
        A_RETURNED.set()
        return {"a_out": "a"}

    def node_b(state: State, config: RunnableConfig, runtime: Runtime) -> State:
        _record(dsn, phase, "b", config, runtime)
        if crashing and scenario == "t5":
            _wait_for_t5(dsn, thread_id, durability)
            _crash()
        return {"b_out": "b"}

    def node_c(state: State, config: RunnableConfig, runtime: Runtime) -> State:
        _record(dsn, phase, "c", config, runtime)
        return {"c_out": state.get("a_out", "") + state.get("b_out", "")}

    builder = StateGraph(State)
    builder.add_node("a", node_a)
    builder.add_node("b", node_b)
    builder.add_node("c", node_c)
    builder.add_edge(START, "a")
    builder.add_edge(START, "b")
    builder.add_edge(["a", "b"], "c")
    return builder


def child_main(argv: list[str]) -> int:
    dsn, thread_id, durability, scenario, phase = argv
    with SpikeSaver.from_conn_string(dsn) as saver:
        saver.scenario = scenario if phase == "run" else "none"
        graph = build_graph(dsn, thread_id, durability, scenario, phase).compile(checkpointer=saver)
        config = {"configurable": {"thread_id": thread_id}}
        graph_input = None if phase == "resume" else {"x_in": "go"}
        try:
            result = graph.invoke(graph_input, config, durability=durability)
        except EmptyInputError as exc:
            print(json.dumps({"empty_input": True, "error": repr(exc)}))
            return 0
        print(json.dumps({"empty_input": False, "result": result}))
    return 0


# --------------------------------------------------------------------------------------------
# Parent: pytest tests.
# --------------------------------------------------------------------------------------------

if __name__ == "__main__":
    sys.exit(child_main(sys.argv[1:]))

import pytest  # noqa: E402  (the child process above never needs pytest)

ADR_0002 = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "adr"
    / ("0002-logical-step-key-and-langgraph-facts.md")
)
KEY_FIELDS = ("thread_id", "langgraph_step", "langgraph_node", "langgraph_path")
NEVER_KEY_FIELDS = (
    "task_id",
    "checkpoint_id",
    "checkpoint_ns",
    "langgraph_checkpoint_ns",
    "node_attempt",
    "run_id",
)

STABLE_FIELDS = (
    "thread_id",
    "langgraph_step",
    "langgraph_node",
    "langgraph_path",
    "langgraph_triggers",
)
ID_FIELDS = (
    "exec_task_id",
    "pregel_task_id",
    "exec_checkpoint_id",
    "checkpoint_map_root",
    "checkpoint_ns",
    "langgraph_checkpoint_ns",
)


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_LANGGRAPH:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    with PostgresSaver.from_conn_string(url) as saver:
        saver.setup()
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(OBS_DDL)
    return url


def run_phase(dsn: str, thread_id: str, durability: str, scenario: str, phase: str):
    proc = subprocess.run(
        [sys.executable, __file__, dsn, thread_id, durability, scenario, phase],
        capture_output=True,
        text=True,
        timeout=CHILD_TIMEOUT_S,
        check=False,
    )
    return proc


def observations(dsn: str, thread_id: str, node: str) -> list[tuple[str, dict]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT phase, data FROM eoa_spike_obs WHERE thread_id = %s AND node = %s ORDER BY id",
            (thread_id, node),
        ).fetchall()
    return [(phase, data) for phase, data in rows]


def saved_rows(dsn: str, thread_id: str) -> tuple[int, int]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        checkpoints = conn.execute(
            "SELECT count(*) FROM checkpoints WHERE thread_id = %s", (thread_id,)
        ).fetchone()[0]
        writes = conn.execute(
            "SELECT count(*) FROM checkpoint_writes WHERE thread_id = %s", (thread_id,)
        ).fetchone()[0]
    return checkpoints, writes


def crash_then_resume(dsn: str, durability: str, scenario: str) -> dict:
    """Run until the crash, resume; under `exit` re-submit the input when resume finds nothing."""
    thread_id = f"spike-{scenario}-{durability}-{uuid.uuid4().hex[:8]}"
    run = run_phase(dsn, thread_id, durability, scenario, "run")
    assert run.returncode == -signal.SIGKILL, (run.returncode, run.stdout, run.stderr)
    rows_after_crash = saved_rows(dsn, thread_id)
    resume = run_phase(dsn, thread_id, durability, scenario, "resume")
    assert resume.returncode == 0, resume.stderr
    resumed = json.loads(resume.stdout.strip().splitlines()[-1])
    outcome = {
        "thread_id": thread_id,
        "rows_after_crash": rows_after_crash,
        "empty_input": resumed["empty_input"],
        "resubmitted": False,
    }
    final = resumed.get("result")
    if resumed["empty_input"]:
        again = run_phase(dsn, thread_id, durability, scenario, "resubmit")
        assert again.returncode == 0, again.stderr
        final = json.loads(again.stdout.strip().splitlines()[-1])["result"]
        outcome["resubmitted"] = True
    assert final == {"x_in": "go", "a_out": "a", "b_out": "b", "c_out": "ab"}, final
    outcome["runs"] = {node: len(observations(dsn, thread_id, node)) for node in "abc"}
    outcome["a"] = observations(dsn, thread_id, "a")
    return outcome


def _first_and_last(obs: list[tuple[str, dict]]) -> tuple[dict, dict]:
    assert len(obs) >= 2, obs
    return obs[0][1], obs[-1][1]


# AC1 ----------------------------------------------------------------------------------------


def test_ac1_fields_a_node_sees(dsn: str) -> None:
    """Which identity fields a node can read, and their shape, on the pinned versions."""
    thread_id = f"spike-fields-{uuid.uuid4().hex[:8]}"
    proc = run_phase(dsn, thread_id, "sync", "none", "run")
    assert proc.returncode == 0, proc.stderr
    ((_, a),) = observations(dsn, thread_id, "a")
    assert a["thread_id"] == thread_id == a["exec_thread_id"]
    assert a["langgraph_step"] == 1
    assert a["langgraph_node"] == "a"
    assert a["langgraph_path"] == ["__pregel_pull", "a"]
    assert a["langgraph_triggers"] == ["branch:to:a"]
    # The task id is readable twice, and the namespace embeds it.
    assert a["exec_task_id"] and a["exec_task_id"] == a["pregel_task_id"]
    assert a["checkpoint_ns"] == f"a:{a['exec_task_id']}" == a["langgraph_checkpoint_ns"]
    # `configurable.checkpoint_id` is present but None inside a node; the id of the checkpoint
    # the super-step started from is in the runtime and in `checkpoint_map[""]`.
    assert a["configurable_has_checkpoint_id"] is True
    assert a["configurable_checkpoint_id"] is None
    assert a["exec_checkpoint_id"] and a["exec_checkpoint_id"] == a["checkpoint_map_root"]
    assert a["node_attempt"] == 1


def test_ac1_ids_stable_under_sync_after_sigkill(dsn: str) -> None:
    """Under `sync`, the start checkpoint is durable before `a` runs: every field is stable."""
    outcome = crash_then_resume(dsn, "sync", "gap")
    before, after = _first_and_last(outcome["a"])
    for field in STABLE_FIELDS + ID_FIELDS:
        assert before[field] == after[field], field


def test_ac1_ids_change_under_async_when_start_checkpoint_unsaved(dsn: str) -> None:
    """Under `async`, `a` runs before its start checkpoint is durable: ids change on resume."""
    outcome = crash_then_resume(dsn, "async", "gap")
    before, after = _first_and_last(outcome["a"])
    for field in STABLE_FIELDS:
        assert before[field] == after[field], field
    for field in ID_FIELDS:
        assert before[field] != after[field], field


# AC2 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("durability", ["async", "sync"])
def test_ac2_t5_turns_into_t4_when_writes_not_yet_saved(dsn: str, durability: str) -> None:
    """`a` returned, the process dies before its writes reach Postgres: resume re-runs `a`."""
    outcome = crash_then_resume(dsn, durability, "race")
    assert outcome["empty_input"] is False
    assert outcome["runs"]["a"] == 2, outcome["runs"]
    before, after = _first_and_last(outcome["a"])
    for field in STABLE_FIELDS:
        assert before[field] == after[field], field


# AC3 ----------------------------------------------------------------------------------------

# (durability, crash point) -> (runs of `a` in total, resume finds no thread and re-submits)
RERUN_TABLE = {
    ("exit", "t4"): (2, True),
    ("exit", "t5"): (2, True),
    ("async", "t4"): (2, False),
    ("async", "t5"): (1, False),
    ("sync", "t4"): (2, False),
    ("sync", "t5"): (1, False),
}


@pytest.mark.parametrize(("durability", "point"), sorted(RERUN_TABLE))
def test_ac3_rerun_after_crash(dsn: str, durability: str, point: str) -> None:
    runs_of_a, resubmitted = RERUN_TABLE[(durability, point)]
    outcome = crash_then_resume(dsn, durability, point)
    assert outcome["resubmitted"] is resubmitted, outcome
    if durability == "exit":
        assert outcome["rows_after_crash"] == (0, 0)
    assert outcome["runs"]["a"] == runs_of_a, outcome["runs"]
    assert outcome["runs"]["c"] == 1, outcome["runs"]
    if runs_of_a == 2:
        # The re-run of `a`, by resume or by re-submission, sees the same key fields: under
        # `exit` the re-submitted input starts a thread with nothing saved, so the step counter
        # does not advance. `node_attempt` starts again at 1 in the new process.
        before, after = _first_and_last(outcome["a"])
        for field in STABLE_FIELDS:
            assert before[field] == after[field], (field, before[field], after[field])
        assert after["langgraph_step"] == 1
        assert before["node_attempt"] == after["node_attempt"] == 1


# AC4 ----------------------------------------------------------------------------------------


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    end = text.find("\n## ", start + len(heading))
    return text[start:] if end == -1 else text[start:end]


def test_ac4_adr_0002_names_the_key_fields_and_quotes_each_fact() -> None:
    """ADR 0002 keys on the fields the tests above found stable, and sources each fact."""
    assert set(KEY_FIELDS) <= set(STABLE_FIELDS)
    text = ADR_0002.read_text(encoding="utf-8")
    assert "**Status**: " in text
    decision = _section(text, "## Decision")
    key_table, _, never = decision.partition("The key never reads")
    for field in KEY_FIELDS:
        assert f"`{field}`" in key_table or f'["{field}"]' in key_table, field
    never = never.split("\n\n", 1)[0]
    for field in NEVER_KEY_FIELDS:
        assert field in never, field
    for field in NEVER_KEY_FIELDS:
        assert f"`{field}`" not in key_table.split("|---|", 1)[1].split("\n\n", 1)[0], field
    # Every fact of plan Section 2.3 has a row with a result and a source; the versions are named.
    for version in ("langgraph==1.3.4", "langgraph-checkpoint-postgres==3.3.0"):
        assert version in text, version
    for fact in ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8"):
        row = next(line for line in decision.splitlines() if line.startswith(f"| {fact} |"))
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        assert len(cells) == 4 and all(cells), row


# Ticket 3.4: what this file imports and suppresses -------------------------------------------

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _distribution(name: str) -> str:
    """A module's or a requirement's name, as distribution names compare."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared() -> set[str]:
    """The distributions `pyproject.toml` declares: the dependencies and the `dev` group."""
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    requirements = [*project["project"]["dependencies"], *project["dependency-groups"]["dev"]]
    return {
        _distribution(name)
        for requirement in requirements
        for name in re.findall(r"^[A-Za-z0-9._-]+", requirement)
    }


def _imported_modules(source: str) -> set[str]:
    """The modules `source` imports, each by its full dotted path (`from a.b import c`: `a.b`)."""
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    return imported


def _providers() -> dict[str, str]:
    """Each installed module, by its full dotted path, with the distribution whose file it is.

    Read from the files each installed distribution records, so two distributions that share a
    namespace (`langgraph`, `langgraph-checkpoint`) each answer for their own modules.
    """
    found: dict[str, str] = {}
    for installed in importlib.metadata.distributions():
        for file in installed.files or ():
            if file.suffix != ".py":
                continue
            parts = file.with_suffix("").parts
            module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            found[module] = _distribution(installed.metadata["Name"])
    return found


def _undeclared(source: str, declared: set[str]) -> dict[str, str]:
    """Each module `source` imports from a distribution not in `declared`, with that one.

    A module of the standard library is left out; one no installed distribution holds comes
    with an empty name, since nothing shows it declared.
    """
    providers = _providers()
    return {
        module: providers.get(module, "")
        for module in _imported_modules(source)
        if module.split(".")[0] not in sys.stdlib_module_names
        and providers.get(module, "") not in declared
    }


def test_this_file_imports_only_the_standard_library_and_declared_dependencies() -> None:
    """AC2 (#49): an import that only arrives through another package is not declared."""
    if not HAVE_LANGGRAPH:
        pytest.skip("langgraph or psycopg is not installed")
    source = Path(__file__).read_text(encoding="utf-8")
    assert {
        "langgraph.checkpoint.postgres",
        "langgraph.graph",
        "psycopg",
        "pytest",
    } <= _imported_modules(source)
    assert _undeclared(source, _declared()) == {}


def test_the_import_check_compares_full_module_paths() -> None:
    """#99, AC3: a distribution that shares a declared one's namespace is not declared by it.

    `langgraph-checkpoint` and `langgraph-prebuilt` arrive through `langgraph` and put their
    modules under its name; `pyproject.toml` declares neither.
    """
    if not HAVE_LANGGRAPH:
        pytest.skip("langgraph or psycopg is not installed")
    source = (
        "import json\n"
        "import langgraph.prebuilt\n"
        "from langgraph.checkpoint.base import BaseCheckpointSaver\n"
        "from langgraph.checkpoint.postgres import PostgresSaver\n"
        "from langgraph.graph import START\n"
        "import no_such_distribution.module\n"
    )
    assert _undeclared(source, _declared()) == {
        "langgraph.checkpoint.base": "langgraph-checkpoint",
        "langgraph.prebuilt": "langgraph-prebuilt",
        "no_such_distribution.module": "",
    }


def test_every_suppression_in_this_file_gives_its_reason() -> None:
    """AC3 (#74): a suppression names its rule, then says why in parentheses."""
    with tokenize.open(__file__) as source:
        comments = [
            token.string
            for token in tokenize.generate_tokens(source.readline)
            if token.type == tokenize.COMMENT
        ]
    suppressions = [
        found.group() for comment in comments if (found := re.search(r"#\s*noqa\b.*", comment))
    ]
    with_reason = re.compile(r"#\s*noqa: [A-Z]+[0-9]+(, ?[A-Z]+[0-9]+)*\s+\(\S.*\)")
    assert [text for text in suppressions if not with_reason.fullmatch(text)] == []
