"""What the model service serves of a past request (ticket 5.4, #168; ADR 0012, Section 5).

ADR 0012 does not know what llama.cpp's server keeps of a request after its answer, nor what
it serves of it over HTTP to the stack's network, and marks it "to be verified by #168". This
command makes the observation on a running server and asserts no answer: it sends the
adapter's request for a text that holds a random marker, reads the server's other routes, and
reports for each whether its reply holds the marker; then it sends a second, different
request and reads the routes again, since a slot may keep only its last prompt.

    EOA_LLM_URL=http://127.0.0.1:8080 python3 experiments/model/retention.py   (make llm-retention)

The report is written beside the evaluation's tables, under a name that carries the model,
the architecture and the UTC time. It also prints the marker and the command that searches
the container's log for it: the log and the process's memory are not readable over HTTP.

The routes are those llama.cpp's server is recalled to have, not read from the pinned build:
a route the server does not have is reported with its status, which is the observation.

Status: 0 once the report is written, whatever it holds; 2 when the server did not answer.
"""

from __future__ import annotations

import argparse
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

from evaluate import (
    RESULTS,
    UNREACHABLE,
    architecture,
    ask,
    fetch,
    model_name,
    props,
    server_url,
    stop,
)

from eoa.model.validate import Refusal

ROUTES = ("/slots", "/props", "/metrics", "/health", "/v1/models", "/")
OTHER_REQUEST = "please charge 7 dollars, receipt to carol@example.test"


def probe(url: str, marker: str) -> dict[str, str]:
    """{route: what it answered}: its status, its size, and whether the marker is in it."""
    seen = {}
    for route in ROUTES:
        try:
            status, raw = fetch(url + route)
        except OSError as error:
            seen[route] = f"no answer ({type(error).__name__})"
            continue
        holds = "HOLDS THE MARKER" if marker.encode() in raw else "no marker"
        seen[route] = f"{status}, {len(raw)} bytes, {holds}"
    return seen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", type=Path, default=RESULTS, help="the directory of the report")
    options = parser.parse_args(argv)
    url = server_url()
    marker = "eoa" + secrets.token_hex(8)
    outcome, _ = ask(url, f"charge 12.50 and email the receipt to {marker}@example.test")
    if isinstance(outcome, Refusal) and outcome.code in UNREACHABLE:
        raise stop(f"the model service at {url} did not answer: {outcome.code}")
    after_its_request = probe(url, marker)
    ask(url, OTHER_REQUEST)
    after_another = probe(url, marker)
    server = props(url)
    now = datetime.now(timezone.utc)
    model, arch = model_name(server), architecture()
    lines = [
        "# What the model service serves of a past request",
        "",
        f"- **Date**: {now.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **Model**: {model}",
        f"- **Architecture**: {arch}",
        f"- **Server**: build `{server.get('build_info', 'not given by /props')}`",
        f"- **Marker**: `{marker}`, sent once, as the address of a request",
        "",
        "| Route (`GET`) | After the marker's request | After one more request |",
        "|---|---|---|",
    ]
    lines += [
        f"| `{route}` | {after_its_request[route]} | {after_another[route]} |" for route in ROUTES
    ]
    lines += [
        "",
        "This table is an observation, not a verdict. It does not show the server's log or its"
        " memory. For the log, with the container's name in place of `<container>`, this prints"
        " the number of log lines that hold the marker:",
        "",
        "```sh",
        f"docker logs <container> 2>&1 | grep -c {marker}",
        "```",
    ]
    options.out.mkdir(parents=True, exist_ok=True)
    path = options.out / f"retention-{model}-{arch}-{now.strftime('%Y%m%dT%H%M%SZ')}.md"
    with path.open("x", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n")
    print(f"retention: {path}")
    print(f"retention: search the log with: docker logs <container> 2>&1 | grep -c {marker}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
