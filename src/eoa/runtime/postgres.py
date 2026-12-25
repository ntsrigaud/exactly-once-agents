"""The runtime's Postgres checkpointer: the one runtime module that imports psycopg.

psycopg needs libpq, which the native CI runners lack, so the worker and the agent host import
this module only when they reach Postgres (`tests/unit/runtime/test_runtime_no_libpq.py`).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import Connection
from psycopg.rows import DictRow, dict_row

from eoa.runtime.crashpoints import CrashPointSaver
from eoa.runtime.worker import holds_checkpoint


class PostgresCrashSaver(CrashPointSaver, PostgresSaver):
    """LangGraph's Postgres checkpointer with the crash points' hooks."""


def setup(dsn: str) -> None:
    """Create or migrate the checkpointer's tables: once, before any worker runs."""
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()


@contextmanager
def open_saver(dsn: str) -> Iterator[PostgresCrashSaver]:
    """The worker's checkpointer, on its own connection, as `PostgresSaver.from_conn_string`."""
    conn: Connection[DictRow]
    with Connection.connect(
        dsn, autocommit=True, prepare_threshold=0, row_factory=dict_row
    ) as conn:
        yield PostgresCrashSaver(conn)


def thread_holds_checkpoint(dsn: str, run_id: str) -> bool:
    """Whether the run's thread holds a checkpoint now: the supervisor's question at a restart.

    It is the worker's own test (`worker.holds_checkpoint`), asked of the worker's own kind of
    checkpointer, on a connection of its own that is closed before the next worker starts.
    """
    with open_saver(dsn) as saver:
        return holds_checkpoint(saver, run_id)
