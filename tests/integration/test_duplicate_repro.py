"""The canonical reproduction: a crash at T4 without the fix charges twice (tickets 1.3, 2.2).

Plan Section 6.4: this test stays in the suite for the whole project. Today it shows the
duplicate; in Sprint 4 (ticket 4.3) it becomes the fix's acceptance test by changing
`EXPECTED_CHARGES_PER_RUN`, the one place that decides what a run must leave in the ledger.

Each run executes W1 (`eoa.workloads.w1`: `plan` -> `charge` -> `notify` -> `done`, driven by
the scripted model) on a fresh thread in a child process (this file run as a script). W1's
`charge` tool is bound to the payments service (`eoa.services.payments.charge`), which commits
one row per charge to its ledger; its `notify` tool is a recording double that prints how many
emails the process sent. The child kills itself with SIGKILL at T4 of the `charge` node, through
W1's `crashpoint` hook: the reply has arrived, the node has not returned, so none of its writes
are saved. A fresh child resumes the thread with `invoke(None, config)`, as the supervisor will
(plan Section 4.2), and LangGraph re-runs the node (ADR 0002, fact F3; `test_langgraph_facts.py`),
which charges again, then runs `notify` and `done`.

Durability is `async`, LangGraph's default and the mode a hosted runtime uses: it is the mode
the fix must handle, and its resume is the plain `invoke(None, config)` with no re-submission of
the input (under `exit` resume finds no checkpoint and raises `EmptyInputError`; ADR 0002). The
re-run at T4 is the same under `sync` and `exit` (ADR 0002, fact F3 and its re-run table), so
the duplicate does not hinge on the mode chosen.

`plan` runs at step 1 and `charge` at step 2, so the checkpoint `charge` starts from is the step
1 checkpoint, saved after `plan` (step -1 holds the input, step 0 follows the input, step 2
would follow `charge`). Under `async` LangGraph saves it in the background while `charge`
already runs. A child that died before that save landed would leave the thread without it, and
the resume would re-run `plan` too, or raise `EmptyInputError` when no checkpoint landed at all,
instead of re-running only `charge`. The crash hook therefore waits, polling Postgres for at most
`START_SAVE_WAIT_S`, until the step `START_STEP` checkpoint is saved, and only then kills the
child. This remedy was chosen over re-submitting the input on `EmptyInputError` (what the
supervisor does under `exit`, ADR 0002) because it keeps every run the exact T4 re-run of
`async`: resume from the saved start checkpoint with `invoke(None, config)`, never a replay of
the whole graph. The wait only delays the kill; the node still has not returned, so its writes
are still unsaved. After each crash the test asserts the thread holds the checkpoints of steps
-1 to `START_STEP` and nothing later, and a second test delays every checkpoint save past T4
(`SlowSaver`) to force the race and shows the run still leaves the expected charges.

The crash fires at an exact point in the node, never at random (plan Section 4.1, rule 4), and
only once the start checkpoint is saved, so every run takes the same path: crash with one charge,
no email and the checkpoints up to `START_STEP` saved, then a resume that re-runs `charge` and
sends the one email. A run that cannot take that path (the checkpoint never saved within the
bound) fails, rather than counting charges.

The module skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` names a Postgres
database (for example `postgresql://postgres:<pw>@127.0.0.1:55432/postgres`).
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

# Skip only when the packages are absent (the host gates run without them); once they are
# installed, a missing `eoa` module or a renamed API must fail the module, not skip it.
HAVE_LANGGRAPH = all(importlib.util.find_spec(name) is not None
                     for name in ("langgraph", "psycopg"))

if HAVE_LANGGRAPH:
    import psycopg
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.postgres import PostgresSaver

    from eoa.model.scripted import ScriptedChatModel
    from eoa.services import payments
    from eoa.workloads import w1

DSN_ENV = "EOA_PG_DSN"
SRC = Path(__file__).resolve().parents[2] / "src"
DURABILITY = "async"
RUNS = 10
AMOUNT_CENTS = 1250
EMAIL = "customer@example.test"
SEED = 0
CHILD_TIMEOUT_S = 30
BUDGET_S = 60.0
# The phases whose child crashes at T4; `run-slow-save` also delays every checkpoint save.
CRASH_PHASES = ("run", "run-slow-save")
SLOW_SAVE_S = 1.0
# The checkpoint `charge` starts from (saved after `plan`; step 2 follows `charge`), and how
# long the crash hook waits for it to reach Postgres before it fails the run instead.
START_STEP = 1
START_SAVE_WAIT_S = 10.0

# The one switch between "shows the duplicate" and "the fix's acceptance test" (ticket 4.3):
# without the fix a crash at T4 leaves 2 charges per run; with it, exactly 1.
EXPECTED_CHARGES_PER_RUN = 2


# --------------------------------------------------------------------------------------------
# Child process: run W1 on one thread, crash at T4 or resume.
# --------------------------------------------------------------------------------------------


def saved_checkpoint_steps(dsn: str, run_id: str) -> list[int]:
    """The `step` of each checkpoint of the thread that has reached Postgres, in order."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT (metadata->>'step')::int AS step FROM checkpoints"
            " WHERE thread_id = %s AND checkpoint_ns = '' ORDER BY step",
            (run_id,),
        ).fetchall()
    return [step for (step,) in rows]


def _crash_at_t4(dsn: str, run_id: str, point: str, node: str) -> None:
    """T4 of `charge`: the payments reply arrived, the node has not returned.

    Under `async` the checkpoint `charge` starts from (step `START_STEP`) is saved in the
    background while the node runs; wait until it is in Postgres, then die. Every other point
    of W1's `crashpoint` hook passes.
    """
    if (point, node) != ("T4", "charge"):
        return
    deadline = time.monotonic() + START_SAVE_WAIT_S
    while START_STEP not in saved_checkpoint_steps(dsn, run_id):
        if time.monotonic() >= deadline:
            raise RuntimeError(f"the step {START_STEP} checkpoint never reached Postgres")
        time.sleep(0.02)
    sys.stdout.flush()
    os.kill(os.getpid(), signal.SIGKILL)


if HAVE_LANGGRAPH:

    class SlowSaver(PostgresSaver):
        """A PostgresSaver whose every checkpoint save lands `SLOW_SAVE_S` late; data untouched."""

        def put(self, config, checkpoint, metadata, new_versions):  # type: ignore[override]
            time.sleep(SLOW_SAVE_S)
            return super().put(config, checkpoint, metadata, new_versions)


def child_main(argv: list[str]) -> int:
    dsn, run_id, phase = argv
    crashpoint = (functools.partial(_crash_at_t4, dsn, run_id)
                  if phase in CRASH_PHASES else None)
    emails: list[tuple[str, str, str, str]] = []

    def notify(run_id: str, to: str, subject: str, body: str) -> int:
        """The recording double of the email tool."""
        emails.append((run_id, to, subject, body))
        return len(emails)

    tools = w1.Tools(charge=functools.partial(payments.charge, dsn), notify=notify)
    model = ScriptedChatModel(script=w1.script(amount_cents=AMOUNT_CENTS, email=EMAIL), seed=SEED)
    saver_class = SlowSaver if phase == "run-slow-save" else PostgresSaver
    with saver_class.from_conn_string(dsn) as saver:
        graph = w1.build(model, tools, crashpoint=crashpoint).compile(checkpointer=saver)
        config = {"configurable": {"thread_id": run_id}}
        graph_input = None if phase == "resume" else {"run_id": run_id,
                                                      "amount_cents": AMOUNT_CENTS,
                                                      "email": EMAIL}
        result = graph.invoke(graph_input, config, durability=DURABILITY)
    decisions = [m for m in result["messages"] if isinstance(m, AIMessage)]
    print(json.dumps({
        "run_id": result["run_id"],
        "amount_cents": result["amount_cents"],
        "charge_id": result["charge_id"],
        "done": result["done"],
        "decided": [[call["name"], call["args"]] for m in decisions for call in m.tool_calls],
        "emails": [list(email) for email in emails],
    }))
    return 0


if __name__ == "__main__":
    sys.exit(child_main(sys.argv[1:]))

import pytest  # noqa: E402  (the child process above never needs pytest)


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_LANGGRAPH:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    with PostgresSaver.from_conn_string(url) as saver:
        saver.setup()
    payments.ensure_ledger(url)
    return url


def run_phase(dsn: str, run_id: str, phase: str) -> subprocess.CompletedProcess[str]:
    path = os.environ.get("PYTHONPATH")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC)] + ([path] if path else []))}
    return subprocess.run(
        [sys.executable, __file__, dsn, run_id, phase],
        capture_output=True, text=True, timeout=CHILD_TIMEOUT_S, check=False, env=env,
    )


def crash_at_t4_then_resume(dsn: str, crash_phase: str = "run") -> int:
    """One run of W1: crash at T4, resume the thread, return the run's charges in the ledger."""
    run_id = f"repro-{uuid.uuid4().hex[:12]}"
    run = run_phase(dsn, run_id, crash_phase)
    assert run.returncode == -signal.SIGKILL, (run.returncode, run.stdout, run.stderr)
    # The effect was committed before the crash: this is T4, not a crash before the call.
    assert payments.charges(dsn, run_id) == 1
    # The race is closed: the checkpoint `charge` starts from was saved before the crash, and
    # nothing after it (the node never returned), so the resume re-runs `charge` from it.
    assert saved_checkpoint_steps(dsn, run_id) == list(range(-1, START_STEP + 1)), run_id
    resume = run_phase(dsn, run_id, "resume")
    assert resume.returncode == 0, resume.stderr
    final = json.loads(resume.stdout.strip().splitlines()[-1])
    assert final["run_id"] == run_id and final["amount_cents"] == AMOUNT_CENTS, final
    assert isinstance(final["charge_id"], int) and final["done"] is True, final
    # The scripted model's decision survived the resume. Same-id messages replace each other,
    # so this cannot detect a re-run of `plan`; the checkpoint assertion above is that proof.
    assert [name for name, _ in final["decided"]] == ["charge", "notify"], final
    assert final["decided"][0][1] == {"amount_cents": AMOUNT_CENTS}, final
    # `notify` ran after the crash only: the one email the run expects.
    assert [email[:2] for email in final["emails"]] == [[run_id, EMAIL]], final
    return payments.charges(dsn, run_id)


def test_w1_charge_effect_is_the_payments_ledger_tool(dsn: str) -> None:
    """W1's charge effect names the ledger tool of the payments service it is bound to here.

    The pin lives in this tier, which has libpq: the unit tier imports no `psycopg`.
    """
    assert w1.CHARGE_EFFECT == payments.TOOL
    assert w1.EXPECTED_EFFECTS[payments.TOOL] == 1


def test_crash_at_t4_charges_w1_twice_in_every_run(dsn: str) -> None:
    """Given a crash at T4 and no fix, when W1 runs `RUNS` times, each run is charged twice."""
    started = time.monotonic()
    per_run = [crash_at_t4_then_resume(dsn) for _ in range(RUNS)]
    elapsed = time.monotonic() - started
    print(f"duplicate repro: {RUNS} runs, charges per run {per_run}, {elapsed:.1f} s")
    assert per_run == [EXPECTED_CHARGES_PER_RUN] * RUNS, per_run
    assert elapsed < BUDGET_S, elapsed


def test_crash_at_t4_still_resumes_when_checkpoint_saves_lag(dsn: str) -> None:
    """Given every checkpoint save delayed past T4, when W1 crashes there, the resume still works.

    This forces the race the crash hook closes: without its wait the child dies before the
    checkpoint `charge` starts from is saved, and the resume re-runs more than `charge`, or
    raises `EmptyInputError` when no checkpoint of the thread was saved.
    """
    assert crash_at_t4_then_resume(dsn, "run-slow-save") == EXPECTED_CHARGES_PER_RUN
