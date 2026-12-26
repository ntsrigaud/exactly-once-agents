"""The matrix reader's refusal has a type of its own, `MatrixError` (#117, AC1).

`eoa.harness.matrix` raises `MatrixError` for input it refuses: a matrix file that is not one, a
cell, a shard, a prefix or a matrix name. The command line reports that type as bad input, with
status 2, and nothing else of the reader: a plain `ValueError` out of it is a defect, status 70
(`test_cli.py`). So every refusal must be a `MatrixError`, also where another exception would
come first: an integer of more digits than Python reads, and a file nested deeper than the
reader recurses. `eoa.checker.files.InputError` is the model (PR #114).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from eoa.harness import matrix
from eoa.harness.matrix import Cell, Matrix, MatrixError, Shard

VALID = "matrices:\n  m:\n    runs: 2\n    shards: 1\n    cells:\n      - sync/none/T4\n"
# More digits than `int` reads from a string (4300 by default): a `ValueError` of Python's own.
HUGE = "9" * 5000


def only() -> Matrix:
    return matrix.parse(VALID, "matrix.yaml")["m"]


def test_the_refusal_is_a_value_error_of_its_own() -> None:
    # A `ValueError`, as the checker's `InputError` is, so a caller that catches it still does.
    assert issubclass(MatrixError, ValueError)
    assert MatrixError is not ValueError


@pytest.mark.parametrize(
    "text",
    [
        "",
        "other:\n",
        "matrices:\n\tm:\n",
        "matrices:\n  m:\n    runs: '2'\n",
        "matrices:\n  m:\n    runs: 2\n    runs: 3\n",
        "matrices:\n  m: 5\n",
        VALID.replace("runs: 2", "runs: 0"),
        VALID.replace("T4", "T9"),
        VALID + "      - sync/none/T4\n",
        VALID + "    expect:\n      sync/none/T9:\n        duplicates:\n          email.send: 0\n",
        VALID + "    expect:\n      sync/none/T4:\n        restarts: 1\n",
    ],
)
def test_a_file_that_is_no_matrix_file_is_refused_with_the_readers_own_type(text: str) -> None:
    with pytest.raises(MatrixError, match=r"matrix\.yaml"):
        matrix.parse(text, "matrix.yaml")


def test_what_the_arguments_name_is_refused_with_the_readers_own_type() -> None:
    with pytest.raises(MatrixError, match="cell"):
        Cell.parse("sync/none/T9")
    with pytest.raises(MatrixError, match="shard"):
        Shard.parse("3/2")
    with pytest.raises(MatrixError, match="shard"):
        Shard(0, 2)
    with pytest.raises(MatrixError, match="3 shards"):
        Shard(1, 3).take(only().configs("p1"))
    with pytest.raises(MatrixError, match="prefix"):
        only().configs("a/b")
    with pytest.raises(MatrixError, match="exit/both/T2"):
        only().configs("p1", cell=Cell.parse("exit/both/T2"))
    with pytest.raises(MatrixError, match="no matrix 'full'"):
        matrix.get({"m": only()}, "full")


def test_bytes_that_are_not_utf_8_are_refused_with_the_readers_own_type(tmp_path: Path) -> None:
    damaged = tmp_path / "matrix.yaml"
    damaged.write_bytes(b"\xff\xfe matrices:\n")
    with pytest.raises(MatrixError, match="not UTF-8"):
        matrix.read(damaged)


def test_a_file_that_is_missing_stays_the_systems_error(tmp_path: Path) -> None:
    # As in the checker: the `OSError` names its path, and the command line reports it with 2.
    with pytest.raises(OSError, match=r"missing\.yaml") as caught:
        matrix.read(tmp_path / "missing.yaml")
    assert not isinstance(caught.value, ValueError)


def test_an_integer_of_too_many_digits_is_a_refusal_not_pythons_value_error() -> None:
    # `int` refuses a string of more than 4300 digits with a plain `ValueError`, which the
    # command line would take for a defect of the reader.
    with pytest.raises(MatrixError, match=r"matrix\.yaml line 3"):
        matrix.parse(VALID.replace("runs: 2", f"runs: {HUGE}"), "matrix.yaml")
    with pytest.raises(MatrixError, match="shard"):
        Shard.parse(f"1/{HUGE}")
    with pytest.raises(MatrixError, match="shard"):
        Shard.parse(f"{HUGE}/{HUGE}")


def test_a_file_nested_deeper_than_the_reader_recurses_is_a_refusal() -> None:
    # Each level is one call of the reader: more levels than Python's recursion limit (1000)
    # raise `RecursionError`, which is no `ValueError` at all.
    text = "".join(" " * level + "k:\n" for level in range(1200)) + " " * 1200 + "k: 1\n"
    with pytest.raises(MatrixError, match=r"matrix\.yaml.*nested"):
        matrix.read_yaml_subset(text, "matrix.yaml")


def test_the_reader_raises_no_plain_value_error() -> None:
    # Every `raise` of the module names `MatrixError`: a plain `ValueError` raised there would be
    # a refusal the command line reports as a defect.
    tree = ast.parse(Path(matrix.__file__).read_text(encoding="utf-8"))
    raised = [
        ast.unparse(node.exc.func if isinstance(node.exc, ast.Call) else node.exc)
        for node in ast.walk(tree)
        if isinstance(node, ast.Raise) and node.exc is not None
    ]
    assert raised
    assert set(raised) == {"MatrixError"}
