"""The matrix file: its matrices, cells, run ids and shards (plan Section 4.5; ticket 3.2).

`experiments/matrix.yaml` names every cell actually run:

    matrices:
      <name>:
        runs: <runs per cell>
        shards: <how many shards the matrix workflow runs it in>
        cells:
          - <durability>/<fix>/<fault>
        expect:                         # optional
          <durability>/<fix>/<fault>:
            duplicates:                 # required: the duplicate rows per ledger tool
              payments.charge: 1        # a tool of `contract.TOOLS` it does not name: 0
            restarts: 1                 # optional
            belief_mismatch: true       # optional

A cell is `<durability>/<fix>/<fault>` on the frozen axes (`contract.DURABILITIES`, `FIXES` and
`FAULTS`, ADR 0005), of workload W1. A matrix runs each of its cells `runs` times, with the seeds
0 to `runs` - 1. `expect` states what every run of a cell must show (`Expectation`): the
duplicates of each tool, so that a duplicate of another tool never meets it, and the restarts
and the verdict's `belief_mismatch` where it states them. The harness ends with status 1 when a
run shows something else (`eoa.harness.shard`).

**Run ids.** A run's id is `<prefix>-<workload>-<durability>-<fix>-<fault>-s<seed>`: derived
from its cell and seed, under a prefix that names one execution. A re-run of a cell under a new
prefix gets the same ids apart from the prefix, and one cell run alone keeps the ids it has in
its matrix. The ledgers and the agent host keep runs apart by their id, so a prefix is used once.

**Shards.** Shard `i/n` of a list of runs takes every n-th run from the i-th on, so the n shards
are pairwise disjoint, their union is the list, and their sizes differ by at most one. A shard
count above the number of runs is refused: no shard is ever empty, and so `eoa.checker
aggregate`, which refuses a directory without a run, always has a run to aggregate.

**The file's form.** The file is YAML, read here with the standard library alone, so the harness
needs no YAML package at run time: `read_yaml_subset` reads block mappings, block sequences of
scalars, plain scalars (a name, or a decimal integer; `true` and `false` as the value of a key)
and comments, and refuses everything else, naming the line. `tests/unit/harness/test_matrix.py`
checks that it reads the forms the file uses as PyYAML does. This module imports the standard
library and `contract` only.

**Which file.** The image holds the committed file at `/app/experiments/matrix.yaml`, the
harness's default, so an image fixes the matrices its results come from; `--file` and
`EOA_MATRIX_FILE` name another one. `read` gives a file's matrices with its absolute path and
the SHA-256 of the bytes it parsed, which the harness records in each run's `versions.json`
(`eoa.harness.__main__`): a result whose matrix is not its image's shows it.

**Refusals.** Input this module refuses raises `MatrixError`, a `ValueError` of its own, and
nothing else does: a matrix file that is not one, a matrix the file lacks, a cell off the axes or
off the matrix, a shard that is not `i/n` or would be empty, and a prefix that is no plain name.
That holds where Python would refuse first: an integer of more digits than `int` reads, and a
file nested deeper than the reader recurses (`RecursionError`). A file that is missing or cannot
be read stays the `OSError` the system raised, which names its path only when the system's
error carries one: a missing file or a refused open does, a read that fails once the file is
open does not. So the command line tells a
refusal, status 2, from any other exception out of this module, a plain `ValueError` included,
which is a defect of the reader: status 70 (#117; `eoa.checker.files.InputError` is the model).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Self

from eoa.services.contract import DURABILITIES, FAULTS, FIXES, TOOLS, WORKLOADS, RunConfig

# The matrix file, from the directory above `src/` (`/app` in the image, the checkout elsewhere).
MATRIX_FILE = "experiments/matrix.yaml"
WORKLOAD = WORKLOADS[0]
# The ledger tools an expectation counts duplicates of, in the order of the services.
LEDGER_TOOLS = tuple(TOOLS.values())

_MATRIX_KEYS = ("runs", "shards", "cells", "expect")
_EXPECT_KEYS = ("duplicates", "restarts", "belief_mismatch")
_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
# A prefix leaves room for the longest suffix in the 64 characters of a run id.
_PREFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
_SHARD = re.compile(r"([1-9][0-9]*)/([1-9][0-9]*)")


class MatrixError(ValueError):
    """Input this module refuses: a matrix file, a matrix name, a cell, a shard or a prefix.

    Its message says what is wrong, and names the file and the line for a matrix file. It is a
    `ValueError`, so a caller that catches `ValueError` still catches it.
    """


def _integer(digits: str, what: str) -> int:
    """The integer the decimal `digits` spell; `what` names it in the refusal.

    `int` reads at most 4300 digits from a string, and raises a plain `ValueError` beyond.
    """
    try:
        return int(digits)
    except ValueError as error:
        raise MatrixError(
            f"{what}... is an integer of {len(digits)} digits, more than can be read"
        ) from error


@dataclass(frozen=True)
class Cell:
    """One cell of the matrix: its values on the axes of plan Section 4.5."""

    durability: str
    fix: str
    fault: str
    workload: str = WORKLOAD

    @classmethod
    def parse(cls, label: str) -> Self:
        """The cell `<durability>/<fix>/<fault>` names; a `MatrixError` off the axes."""
        parts = label.split("/")
        if len(parts) != 3:
            raise MatrixError(f"cell {label!r} is not <durability>/<fix>/<fault>")
        for name, value, axis in zip(
            ("durability", "fix", "fault"), parts, (DURABILITIES, FIXES, FAULTS), strict=True
        ):
            if value not in axis:
                raise MatrixError(f"cell {label!r}: {name} {value!r} is not one of {axis}")
        return cls(durability=parts[0], fix=parts[1], fault=parts[2])

    @property
    def label(self) -> str:
        return f"{self.durability}/{self.fix}/{self.fault}"


def run_id(prefix: str, cell: Cell, seed: int) -> str:
    """The id of the run of `cell` with `seed`, under `prefix`."""
    if not _PREFIX.fullmatch(prefix):
        raise MatrixError(f"prefix {prefix!r} must match {_PREFIX.pattern}")
    return f"{prefix}-{cell.workload}-{cell.durability}-{cell.fix}-{cell.fault}-s{seed:03d}"


def _flag(value: bool) -> str:
    return "true" if value else "false"


@dataclass(frozen=True)
class Expectation:
    """What every run of a cell must show, beside ending with `run_complete` and missing nothing.

    `duplicates` maps a ledger tool to its duplicate rows in a run; a tool it does not name must
    show none. `restarts` and `belief_mismatch` are compared only when stated (not `None`).
    """

    duplicates: Mapping[str, int]
    restarts: int | None = None
    belief_mismatch: bool | None = None

    def of_each_tool(self) -> dict[str, int]:
        """The duplicates expected of every ledger tool, those not named included."""
        return {tool: self.duplicates.get(tool, 0) for tool in LEDGER_TOOLS}

    def to_json(self) -> dict[str, Any]:
        """The expectation as the matrix file states it."""
        data: dict[str, Any] = {"duplicates": dict(self.duplicates)}
        if self.restarts is not None:
            data["restarts"] = self.restarts
        if self.belief_mismatch is not None:
            data["belief_mismatch"] = self.belief_mismatch
        return data

    def text(self) -> str:
        """One line: the duplicates of every tool, then what else is stated."""
        parts = [f"{tool}: {count}" for tool, count in self.of_each_tool().items()]
        if self.restarts is not None:
            parts.append(f"restarts: {self.restarts}")
        if self.belief_mismatch is not None:
            parts.append(f"belief_mismatch: {_flag(self.belief_mismatch)}")
        return "duplicates " + ", ".join(parts)


@dataclass(frozen=True)
class Matrix:
    """One matrix of the file: its cells, each run `runs` times."""

    name: str
    runs: int
    shards: int
    cells: tuple[Cell, ...]
    expect: Mapping[Cell, Expectation] = field(default_factory=dict)

    def configs(self, prefix: str, cell: Cell | None = None) -> list[RunConfig]:
        """The runs of the matrix, or of its one cell `cell`: cell by cell, seed by seed."""
        if cell is not None and cell not in self.cells:
            raise MatrixError(
                f"matrix {self.name!r} has no cell {cell.label}; it has"
                f" {', '.join(each.label for each in self.cells)}"
            )
        return [
            RunConfig.from_json(
                {
                    "run_id": run_id(prefix, each, seed),
                    "workload": each.workload,
                    "durability": each.durability,
                    "fault": each.fault,
                    "fix": each.fix,
                    "seed": seed,
                }
            )
            for each in self.cells
            if cell is None or each == cell
            for seed in range(self.runs)
        ]


@dataclass(frozen=True)
class Shard:
    """Shard `index` of `count`, written `i/n`: `1/1` is everything."""

    index: int
    count: int

    def __post_init__(self) -> None:
        if not 1 <= self.index <= self.count:
            raise MatrixError(f"shard {self.index}/{self.count} must be i/n with 1 <= i <= n")

    @classmethod
    def parse(cls, text: str) -> Self:
        found = _SHARD.fullmatch(text)
        if found is None:
            raise MatrixError(f"shard {text!r} must be i/n with 1 <= i <= n, such as 3/8")
        index, count = (_integer(digits, f"shard {text[:40]!r}") for digits in found.groups())
        return cls(index, count)

    @property
    def label(self) -> str:
        """The shard as part of a file or project name: `3of8`."""
        return f"{self.index}of{self.count}"

    def take[T](self, runs: Sequence[T]) -> list[T]:
        """This shard's share of `runs`: every `count`-th one, from the `index`-th on."""
        if self.count > len(runs):
            raise MatrixError(
                f"{self.count} shards for {len(runs)} runs: a shard would be empty; use at most"
                f" {len(runs)} shards"
            )
        return list(runs[self.index - 1 :: self.count])


# --- The file ---------------------------------------------------------------------------------

_KEY = re.compile(r"([A-Za-z0-9_][A-Za-z0-9_./-]*):(?:[ ]+(.*))?")
_ITEM = re.compile(r"-[ ]+(.*)")
_INTEGER = re.compile(r"0|[1-9][0-9]*")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_./-]*")
# Plain scalars YAML reads as something other than the string they spell.
_NOT_STRINGS = frozenset({"true", "false", "null", "yes", "no", "on", "off", "y", "n"})

# One content line: its number in the file, its indentation, and its text without the comment.
_Line = tuple[int, int, str]


def _lines(text: str, source: str) -> list[_Line]:
    lines: list[_Line] = []
    for number, raw in enumerate(text.split("\n"), start=1):
        content = re.sub(r"(^|[ ]+)#.*$", "", raw).rstrip(" ")
        if not content:
            continue
        stripped = content.lstrip(" ")
        indent = len(content) - len(stripped)
        if stripped[0] == "\t" or "\t" in content[:indent]:
            raise MatrixError(f"{source} line {number} is indented with a tab")
        lines.append((number, indent, stripped))
    return lines


def _scalar(text: str, source: str, number: int, *, of_key: bool = False) -> int | str | bool:
    if _INTEGER.fullmatch(text):
        return _integer(text, f"{source} line {number}: {text[:40]!r}")
    if of_key and text in ("true", "false"):
        return text == "true"
    if _WORD.fullmatch(text) and text.lower() not in _NOT_STRINGS:
        return text
    raise MatrixError(
        f"{source} line {number}: {text!r} is not a plain name or a decimal integer, the only"
        " values this file takes beside true and false as the value of a key"
    )


def _block(lines: Sequence[_Line], start: int, source: str) -> tuple[Any, int]:
    """The mapping or sequence that starts at line `start`, and the index after its last line."""
    number, indent, first = lines[start]
    index = start
    if _ITEM.fullmatch(first):
        items: list[int | str | bool] = []
        while index < len(lines) and lines[index][1] == indent:
            number, _, content = lines[index]
            item = _ITEM.fullmatch(content)
            if item is None:
                raise MatrixError(f"{source} line {number}: a key inside a list")
            items.append(_scalar(item.group(1), source, number))
            index += 1
        value: Any = items
    else:
        mapping: dict[str, Any] = {}
        while index < len(lines) and lines[index][1] == indent:
            number, _, content = lines[index]
            entry = _KEY.fullmatch(content)
            if entry is None:
                raise MatrixError(f"{source} line {number}: {content!r} is no `key:` or `key: x`")
            key, text = entry.group(1), entry.group(2)
            if key in mapping:
                raise MatrixError(f"{source} line {number} names the key {key!r} a second time")
            index += 1
            if text is not None:
                mapping[key] = _scalar(text, source, number, of_key=True)
            elif index < len(lines) and lines[index][1] > indent:
                mapping[key], index = _block(lines, index, source)
            else:
                raise MatrixError(f"{source} line {number}: the key {key!r} has no value")
        value = mapping
    if index < len(lines) and lines[index][1] > indent:
        raise MatrixError(f"{source} line {lines[index][0]} is indented deeper than its block")
    return value, index


def read_yaml_subset(text: str, source: str) -> dict[str, Any]:
    """The mapping `text` holds, read as the subset of YAML the module docstring names.

    `source` names the file in an error. Text without content is the empty mapping.
    """
    lines = _lines(text, source)
    if not lines:
        return {}
    if lines[0][1] != 0:
        raise MatrixError(f"{source} line {lines[0][0]} is indented, at the top of the file")
    try:
        value, index = _block(lines, 0, source)
    except RecursionError as error:
        # One call of `_block` per level: no `ValueError`, and a refusal all the same.
        raise MatrixError(
            f"{source} is nested deeper than this reader goes; a matrix file needs 6 levels"
        ) from error
    if index < len(lines):
        raise MatrixError(f"{source} line {lines[index][0]} is indented less than its block")
    if not isinstance(value, dict):
        raise MatrixError(f"{source} line {lines[0][0]}: the file must hold a mapping")
    return value


def _count(source: str, name: str, key: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise MatrixError(f"{source}: matrix {name!r} needs {key}, an integer of at least 1")
    return value


def _matrix(source: str, name: str, data: object) -> Matrix:
    where = f"{source}: matrix {name!r}"
    if not _NAME.fullmatch(name):
        raise MatrixError(f"{where} must be named as {_NAME.pattern}")
    if not isinstance(data, dict):
        raise MatrixError(f"{where} must hold runs, shards and cells")
    unknown = sorted(set(data) - set(_MATRIX_KEYS))
    if unknown:
        raise MatrixError(f"{where} has the unknown key {', '.join(unknown)}")
    runs = _count(source, name, "runs", data.get("runs"))
    shards = _count(source, name, "shards", data.get("shards"))
    labels = data.get("cells")
    if not isinstance(labels, list) or not labels:
        raise MatrixError(f"{where} needs cells, a list of <durability>/<fix>/<fault>")
    cells: list[Cell] = []
    for label in labels:
        try:
            cell = Cell.parse(str(label))
        except MatrixError as error:
            raise MatrixError(f"{where}: {error}") from error
        if cell in cells:
            raise MatrixError(f"{where} lists the cell {cell.label} twice")
        cells.append(cell)
    if shards > runs * len(cells):
        raise MatrixError(f"{where} has {shards} shards for {runs * len(cells)} runs")
    expected = data.get("expect", {})
    if not isinstance(expected, dict):
        raise MatrixError(f"{where}: expect must map a cell to what its runs must show")
    expect: dict[Cell, Expectation] = {}
    for label, stated in expected.items():
        try:
            cell = Cell.parse(label)
        except MatrixError as error:
            raise MatrixError(f"{where}: expect: {error}") from error
        if cell not in cells:
            raise MatrixError(f"{where}: expect names {cell.label}, not one of its cells")
        expect[cell] = _expectation(f"{where}: expect of {cell.label}", stated)
    return Matrix(
        name=name,
        runs=runs,
        shards=shards,
        cells=tuple(cells),
        expect=MappingProxyType(expect),
    )


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _expectation(where: str, stated: object) -> Expectation:
    if not isinstance(stated, dict):
        raise MatrixError(f"{where} must hold duplicates, a mapping of each tool to its count")
    unknown = sorted(set(stated) - set(_EXPECT_KEYS))
    if unknown:
        raise MatrixError(
            f"{where} has the unknown key {', '.join(unknown)}; it takes {', '.join(_EXPECT_KEYS)}"
        )
    duplicates = stated.get("duplicates")
    if not isinstance(duplicates, dict) or not duplicates:
        raise MatrixError(
            f"{where} needs duplicates, a mapping of a ledger tool ({', '.join(LEDGER_TOOLS)}) to"
            " its duplicate rows in every run"
        )
    for tool, count in duplicates.items():
        if tool not in LEDGER_TOOLS:
            raise MatrixError(
                f"{where}: duplicates names {tool!r}, not one of {', '.join(LEDGER_TOOLS)}"
            )
        if not _whole(count):
            raise MatrixError(f"{where}: duplicates of {tool} must be an integer, not {count!r}")
    restarts = stated.get("restarts")
    if restarts is not None and not _whole(restarts):
        raise MatrixError(f"{where}: restarts must be an integer, not {restarts!r}")
    belief = stated.get("belief_mismatch")
    if belief is not None and not isinstance(belief, bool):
        raise MatrixError(f"{where}: belief_mismatch must be true or false, not {belief!r}")
    return Expectation(
        duplicates=MappingProxyType(dict(duplicates)), restarts=restarts, belief_mismatch=belief
    )


def parse(text: str, source: str) -> dict[str, Matrix]:
    """The matrices the text of a matrix file defines, by name; `source` names the file."""
    data = read_yaml_subset(text, source)
    unknown = sorted(set(data) - {"matrices"})
    if unknown:
        raise MatrixError(f"{source} has the unknown key {', '.join(unknown)}; it holds matrices")
    matrices = data.get("matrices")
    if not isinstance(matrices, dict) or not matrices:
        raise MatrixError(f"{source} must hold matrices, a mapping of each matrix by its name")
    return {name: _matrix(source, name, body) for name, body in matrices.items()}


@dataclass(frozen=True)
class MatrixSource:
    """A matrix file as it was read: its absolute path, its bytes' SHA-256, and its matrices."""

    file: str
    sha256: str
    matrices: Mapping[str, Matrix]


def read(path: Path) -> MatrixSource:
    """The matrix file `path`, which must be UTF-8, with the digest of the bytes parsed.

    The file is read once, so the digest is of exactly what was parsed, also for a stream such
    as `/dev/stdin`.
    """
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise MatrixError(f"{path} is not UTF-8 text: {error}") from error
    return MatrixSource(
        file=str(path.absolute()),
        sha256=hashlib.sha256(data).hexdigest(),
        matrices=parse(text, str(path)),
    )


def load(path: Path) -> dict[str, Matrix]:
    """The matrices of the matrix file `path`, which must be UTF-8."""
    return dict(read(path).matrices)


def get(matrices: Mapping[str, Matrix], name: str) -> Matrix:
    """The matrix `name`; a `MatrixError` naming those the file holds otherwise."""
    if name not in matrices:
        raise MatrixError(f"no matrix {name!r}; the file holds {', '.join(sorted(matrices))}")
    return matrices[name]
