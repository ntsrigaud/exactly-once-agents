# 0002: Logical-Step Key Fields and the LangGraph Facts They Rest On

**Date**: 2026-12-21
**Status**: Accepted

## Context

The fix (plan Section 4.4) derives an idempotency key for every effect a node performs: `key = blake2b(thread_id, step, node, task_path, call_index)`. The key works only if each field it hashes is visible inside a node and keeps its value when a crashed run resumes. The crash points of the matrix (plan Section 4.3) also rest on LangGraph behaviour: T4 predicts that resume re-runs a node that crashed before its writes were saved, T5 that resume reuses the pending writes of a node that finished. Plan Section 2.3 lists these facts from the October 18 review and a source read with an SQLite probe on 2026-12-18; ticket 1.2 (#6) re-checks them on the pinned versions against Postgres, with SIGKILL, before any code depends on them.

Everything below was observed or read on these versions, installed with pip in a scratch virtualenv on 2026-12-21 (Python 3.12.3, Linux aarch64), against `postgres:17` (PostgreSQL 17.12, Debian 17.12-1.pgdg13+1):

```text
langgraph==1.3.4
langgraph-checkpoint==4.4.1
langgraph-checkpoint-postgres==3.3.0
langgraph-prebuilt==1.1.3
langgraph-sdk==0.4.17
meteorjson==3.13.0
psycopg==3.3.10
psycopg-binary==3.3.10
psycopg-pool==3.3.4
```

The evidence is `tests/integration/test_langgraph_facts.py`. Each scenario runs the graph `START -> {a, b} -> c` with `PostgresSaver` in a child process that kills itself with `SIGKILL` at the crash point, then resumes the same thread in a fresh process with `graph.invoke(None, config, durability=...)`. Every node execution records what it saw, on its own autocommit connection; that row is also the side effect whose count shows whether the node re-ran. The module skips when `langgraph` or `psycopg` is not importable or `EOA_PG_DSN` is unset. Source references are paths inside the installed wheels.

The maintainer accepted this decision on 2026-12-21, after PR #38 merged with the approving review https://github.com/ntsrigaud/exactly-once-agents/pull/38#issuecomment-7912181505.

## Decision

We will build the logical-step key from these fields, read inside the node, and from nothing else:

| Key field | Read from | Example (node `a`) |
|---|---|---|
| `thread_id` | `config["configurable"]["thread_id"]` | the caller's thread id |
| step | `config["metadata"]["langgraph_step"]` | `1` |
| node | `config["metadata"]["langgraph_node"]` | `"a"` |
| task path | `config["metadata"]["langgraph_path"]` | `("__pregel_pull", "a")` |
| call index | counted by the `@effectful` decorator per node execution (0, 1, ... in call order) | `0` |

The key never reads the task id (`runtime.execution_info.task_id`, `config["configurable"]["__pregel_task_id"]`), the checkpoint id (`runtime.execution_info.checkpoint_id`, `config["configurable"]["checkpoint_map"]`), `config["configurable"]["checkpoint_ns"]` or `config["metadata"]["langgraph_checkpoint_ns"]`, `node_attempt`, or `run_id`. The task id and every id derived from it change when the checkpoint a super-step started from was not durable at the crash (observed under `async`, fact N1); `config["configurable"]["checkpoint_id"]` is `None` inside a node; `node_attempt` restarts at 1 in a new process, so it is 1 for both runs of a re-run node (N3); `run_id` is absent unless the caller sets it. A key on the task id remains the baseline the report compares against: it happens to stay stable under `sync`.

The crash points keep their plan definitions, with the observed behaviour below: T5 exists only under `async` and `sync`, and a crash in the window between a node's return and the commit of its writes is a T4, in both modes (fact N2).

### Facts of plan Section 2.3, re-checked

Each fact quotes plan Section 2.3; "Observed" names the test that shows it on the versions above.

| # | Plan Section 2.3 says | Result on the pinned versions | Source |
|---|---|---|---|
| F1 | "LangGraph saves a checkpoint per super-step and has three durability modes (`exit`, `async`, `sync`). The default is `async`." | Confirmed. `Durability = Literal["sync", "async", "exit"]`; default `durability = config.get(CONF, {}).get(CONFIG_KEY_DURABILITY, "async")`. Under `sync` the loop waits for each checkpoint: `if durability_ == "sync": loop._put_checkpoint_fut.result()`. | `langgraph/types.py:100`, `langgraph/pregel/main.py:2752` and `:3146` @ 1.3.4 |
| F2 | "When a node finishes, its writes are stored as *pending writes* for that task (per node, not at the end of the super-step), before the super-step's checkpoint is committed" | Confirmed, with a caveat (N2): the writes are submitted to a background executor when the task finishes (`# save task writes to checkpointer` / `self.put_writes()(task.id, task.writes)`; `fut = self.submit(self.checkpointer_put_writes, ...)`), so they are stored shortly after the node returns, not at its return. Observed: in the `t5` scenario `a`'s row is in `checkpoint_writes` while its sibling `b` still runs and the super-step's checkpoint does not exist. Not under `exit` (F4). | `langgraph/pregel/_runner.py:627`, `langgraph/pregel/_loop.py:559` @ 1.3.4; `test_ac3_rerun_after_crash[async-t5]`, `[sync-t5]` |
| F3 | "on resume a node with saved writes is skipped and one without is re-run" | Confirmed under `async` and `sync`: after a crash at T5, `a` ran once in total; after a crash at T4, `a` ran twice (`_reapply_writes_to_succeeded_nodes`, "Unfinished (failed or interrupted) tasks keep empty writes, so the runner re-executes them"). Matching is by task id, so a node with saved writes is skipped only when its start checkpoint was durable too (N1). | `langgraph/pregel/_loop.py:875` @ 1.3.4; `test_ac3_rerun_after_crash[async-t4]`, `[async-t5]`, `[sync-t4]`, `[sync-t5]` |
| F4 | "Under `exit`, a hard crash leaves nothing in the checkpointer, so `invoke(None, config)` raises `EmptyInputError`: the supervisor re-submits the original input on the same thread instead." | Confirmed: after SIGKILL at T4 or T5 under `exit`, the thread has 0 rows in `checkpoints` and in `checkpoint_writes`, `invoke(None, config)` raises `EmptyInputError` ("Received no input for ..."), and re-submitting the input runs the whole graph again, so `a` ran twice in both cases. The exit-time save (`self._put_checkpoint(...)`, `self._put_pending_writes()`) runs only when Python unwinds the loop, which SIGKILL skips. | `langgraph/pregel/_loop.py:1267`, `:1595` @ 1.3.4; `test_ac3_rerun_after_crash[exit-t4]`, `[exit-t5]` |
| F5 | The functional API documentation says: "A **task** that started but did not finish may run again, so use idempotency keys or check existing results before writing." | Not re-checked in this ticket (no web access). The sentence was quoted from https://docs.langchain.com/oss/python/langgraph/functional-api#idempotency on 2026-12-18 (research report `research/langgraph-1.3.4-facts.md`, Section 6). F3 and N2 show the behaviour it describes. | docs, 2026-12-18 |
| F6 | "`langgraph` 1.3.4 and `langgraph-checkpoint-postgres` 3.3.0 (psycopg ≥ 3.2, same schema as 3.2.0)" | Versions confirmed as installed and run. Wheel METADATA @ 3.3.0: `Requires-Dist: psycopg>=3.2.0`, `psycopg-pool>=3.2.0`, `langgraph-checkpoint<5.0.0,>=4.3.0`; `setup()` created `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` and `checkpoint_migrations`. Schema identity with 3.2.0 is not re-checked here (3.2.0 not installed); the 2026-12-18 source diff found `base.py` byte-identical. | `langgraph_checkpoint_postgres-3.3.0.dist-info/METADATA` |
| F7 | "3.3.0 replaces `orjson` with `meteorjson`, a package released the day before it; ticket 1.1 vets it before `uv.lock` pins it." | Confirmed as a dependency: `Requires-Dist: meteorjson>=3.13.0`, resolved to `meteorjson==3.13.0`. Its supply-chain check belongs to ticket 1.1; the Lead's check passed before this ticket installed it. | same METADATA |
| F8 | MCP (specification 2026-07-28) and Temporal's LangGraph plugin bullets | Out of scope: not LangGraph runtime behaviour, and not checkable without web access. | — |

### New facts

| # | Fact | Source |
|---|---|---|
| N0 | A node sees, in `config["configurable"]`: `thread_id`, `checkpoint_ns` (`"a:<task id>"`), `checkpoint_id` (present, `None`), `checkpoint_map` (`{"": <start checkpoint id>}`), `__pregel_task_id`; in `config["metadata"]`: `langgraph_step` (1 for the first user super-step), `langgraph_node`, `langgraph_path` (`("__pregel_pull", "a")`), `langgraph_triggers` (`("branch:to:a",)`), `langgraph_checkpoint_ns` (equal to `checkpoint_ns`); in `runtime.execution_info`: `checkpoint_id` (equal to `checkpoint_map[""]`), `task_id` (equal to `__pregel_task_id`), `thread_id`, `node_attempt` (1). | `test_ac1_fields_a_node_sees`; `langgraph/pregel/_algo.py:615`, `:653`, `:744` @ 1.3.4 |
| N1 | Under `sync`, after SIGKILL inside `a` and resume, every field of N0 is stable, the ids included. Under `async`, when `a` runs before its start checkpoint (step 0) is durable, `thread_id`, `langgraph_step`, `langgraph_node`, `langgraph_path` and `langgraph_triggers` are stable, and the task id, the checkpoint id, `checkpoint_map[""]`, `checkpoint_ns` and `langgraph_checkpoint_ns` all change. The test forces the window by slowing the saver's `put` of the step 0 checkpoint by 3 s: `async` does not wait for it, `sync` does. | `test_ac1_ids_stable_under_sync_after_sigkill`, `test_ac1_ids_change_under_async_when_start_checkpoint_unsaved` |
| N2 | T5 can turn into T4 under both `async` and `sync`. `sync` waits only for the checkpoint future, not for the per-task write futures, so between a node's return and the commit of its writes there is a window in every non-`exit` mode. A crash forced in that window (in the saver's `put_writes`, after `a` returned, before the write reaches Postgres) makes resume re-run `a`: `a` ran twice, with the same step, node and path. Without instrumentation the window lasts from the task's commit callback to the end of the `INSERT`, so it is narrow; the matrix should still expect it. | `test_ac2_t5_turns_into_t4_when_writes_not_yet_saved[async]`, `[sync]`; `langgraph/pregel/main.py:3146`, `langgraph/pregel/_loop.py:559` @ 1.3.4 |
| N3 | In every cell of the table below where `a` ran twice (T4 under `exit`, `async` and `sync`, and T5 under `exit`), its second run sees the same `thread_id`, `langgraph_step` (1), `langgraph_node`, `langgraph_path` and `langgraph_triggers` as the crashed run, and `node_attempt` is 1 in both. Under `exit` this holds for the re-submission too: nothing was saved, so the re-submitted input starts the thread again from step -1 and the step counter does not advance (open question 6 of the research report does not occur on these versions). | `test_ac3_rerun_after_crash[exit-t4]`, `[exit-t5]`, `[async-t4]`, `[sync-t4]` |

### Re-run after a crash (AC3)

Runs of node `a` in total, the crashed run included:

| Crash point | `exit` | `async` | `sync` |
|---|---|---|---|
| T4 (inside `a`, after its effect) | 2 (resume raises `EmptyInputError`; re-submit) | 2 | 2 |
| T5 (`a`'s writes saved, sibling crashes) | 2 (nothing saved; re-submit) | 1 | 1 |
| T5 window (`a` returned, writes not yet saved) | n/a (no writes saved during the run) | 2 | 2 |

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Key on the task id (`runtime.execution_info.task_id`) | Changes on resume under `async` when the start checkpoint was not durable (N1), the default mode and the window the project measures. Kept as the report's baseline. |
| Key on the checkpoint id or `checkpoint_ns` | Same derivation as the task id (N1); `config["configurable"]["checkpoint_id"]` is `None` inside a node (N0). |
| Add `langgraph_triggers` to the key | Stable (N1) but redundant with node and path for pull tasks; one more field to freeze in ADR 0005 for no added distinction. |
| Rely on the pending writes of T5 alone, no key | N2: a finished node can still re-run, under `sync` too, and under `exit` every node re-runs (F4). |

## Consequences

**Positive**:
- The key reads only fields that stayed stable in every re-run the tests observe: resume under `async` and `sync` after T4, in the T5 window (N2) and in the slowed start-checkpoint case (N1), and re-submission under `exit` after T4 and T5 (N3). In those cases the same logical step yields the same key.
- The matrix's expectations for T4 and T5 rest on runs against the pinned versions and Postgres, not on documentation.

**Negative / Trade-offs**:
- `langgraph_path` and `langgraph_step` are runtime metadata, not a documented stable API; an upgrade of `langgraph` must re-run `tests/integration/test_langgraph_facts.py` before the pin moves.
- Under `exit`, a re-submitted input replays the whole graph, so the key must deduplicate every effect of the run, not only the crashed node's. The tests show it for the crashed node only: the re-submitted run starts again at step 1 and `a` keeps its key (N3). The key fields of the other nodes across a re-submission, and a crash in a later super-step under `exit`, are not tested here.
- Not tested here: subgraphs (their `checkpoint_ns` embeds task ids; the key would need the parent namespace without the `:<task id>` parts), `Send` tasks (their path carries a send index), several super-step boundaries lost under `async`, time travel and forks, and the async API (`AsyncPostgresSaver`).

## Validation

`tests/integration/test_langgraph_facts.py` passes on the pinned versions against Postgres (12 tests: 11 on Postgres, and one that checks this ADR keys only on the fields those tests found stable). We expect ticket 1.3's reproduction to show two charges at T4 without the fix, and the fix's acceptance test in Sprint 4 to show one charge with this key under `exit`, `async` and `sync`; neither has run yet.
