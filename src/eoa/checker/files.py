"""Reading the checker's input files: every way a file can be damaged is one error (ADR 0008).

The checker's command line ends with status 2 and the reason for input it cannot read, and
keeps status 1 for a difference `compare` printed, so a damaged file must never surface as
anything but the `InputError` or `OSError` its `main` reports as such. `InputError` is the
`ValueError` of a file that cannot be read or judged: every reader of `eoa.checker` raises it,
and nothing else does, so `main` tells it from a `ValueError` of the checker's own logic, which
is a defect and never a finding about a file (status 70). The readers go through the functions
below, which turn each error of another kind into an `InputError` naming the file:

- bytes that are not UTF-8 (`UnicodeDecodeError` carries no file name);
- text that is not JSON, including JSON nested deeper than the decoder recurses
  (`RecursionError`, which is not a `ValueError`). A value nested just under that depth
  parses, and its `repr` may then recurse deeper than the parse did: the readers that hand a
  parsed value to `contract` catch that `RecursionError` too (`verdict.read_config`,
  `aggregate.read_run`), and the others show a value no deeper in the stack than they parsed it;
- text the csv module refuses, such as a field over its size limit (`csv.Error`, which is not
  a `ValueError`), and a row with a value too few or too many, which `csv.DictReader` would
  pass on as `None` values or under a `None` key.

A missing or unreadable file stays the `OSError` the system raised, which names its path only
when the system's error carries one: a missing file or a refused open does, a read that fails
once the file is open does not.
`decimal` reads a number as the harness writes it and as nothing else. This module imports no
psycopg.
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any

# A row of a CSV file: the line it ends on, and its value under each column of the header.
Row = tuple[int, dict[str, str]]

# A decimal integer as `str(int)` writes one from 0 to 10**18 - 1: ASCII digits, at most 18 of
# them, no sign, no space, no underscore, no leading zero. The bound is the checker's own (ADR
# 0008), not the column's: a BIGSERIAL id goes up to 2**63 - 1, which has 19 digits, so the ids
# from 10**18 on are refused. No run reaches them: a serial starts at 1 and counts by one.
_DECIMAL = re.compile(r"0|[1-9][0-9]{0,17}")


class InputError(ValueError):
    """A file the checker cannot read or judge; its message names the file and what is wrong.

    It is a `ValueError`, so a caller of the readers that catches `ValueError` still catches it.
    """


def read_text(path: Path) -> str:
    """The text of the file `path`, which must be UTF-8."""
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise InputError(f"{path} is not UTF-8 text: {error}") from error


def parse_json(path: Path, text: str, where: str = "") -> Any:
    """The JSON value `text` holds; `where` says which part of `path` it is, for the error."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as error:
        raise InputError(f"{path}{where} is not JSON: {error}") from error


def read_object(path: Path, what: str) -> dict[str, Any]:
    """The one JSON object the file `path` holds; `what` names it in the error."""
    data = parse_json(path, read_text(path))
    if not isinstance(data, dict):
        raise InputError(f"{path} must hold one JSON object, {what}")
    return data


def read_table(path: Path) -> tuple[tuple[str, ...], list[Row]]:
    """The header and the rows of the CSV file `path`; an empty file has the header `()`.

    Every row holds exactly one value per column of the header, and no column is named twice.
    A blank line is no row.
    """
    reader = csv.reader(io.StringIO(read_text(path), newline=""))
    rows: list[Row] = []
    try:
        header = tuple(next(reader, ()))
        twice = sorted({name for name in header if header.count(name) > 1})
        if twice:
            raise InputError(f"{path} names the column {', '.join(twice)} twice in its header")
        for values in reader:
            if not values:
                continue
            if len(values) != len(header):
                raise InputError(
                    f"{path} line {reader.line_num} ({','.join(values)}) holds {len(values)}"
                    f" values, not one for each of the {len(header)} columns"
                )
            rows.append((reader.line_num, dict(zip(header, values, strict=True))))
    except csv.Error as error:
        raise InputError(f"{path} is not CSV: {error}") from error
    return header, rows


def decimal(text: str, minimum: int = 0) -> int | None:
    """The integer `text` spells as the harness writes one, at least `minimum`; else `None`."""
    if not _DECIMAL.fullmatch(text):
        return None
    value = int(text)
    return value if value >= minimum else None
