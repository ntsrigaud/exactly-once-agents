"""The evaluation of the live model on a fixture of requests (ticket 5.4, #168, AC5; ADR 0012).

It sends each request of `requests.json` (55: 30 clear ones and 25 that must be refused, 15 of
them added with the stricter amount rules of ticket 5.6, #170) to a running model service, applies the adapter's
own request and rules (`eoa.model.validate`: the same body, the same twelve rules), and
writes a result table: for each request what was expected, what was proposed or the refusal's
code, and the latency; then the totals. The file's name carries the model, the architecture
and the UTC time of the run, and nothing already there is overwritten.

    EOA_LLM_URL=http://127.0.0.1:8080 python3 experiments/model/evaluate.py   (make llm-eval)

It is no gate and no CI job runs it: it needs the weights. It is run against the `eoa-llm` image
(docs/testing.md, The Model Service), and the maintainer decides who runs it: no agent starts a
container on its own. Standard library only, so it runs on a host with none of the project's
dependencies; the adapter itself sends the same request with `httpx` and is tested against a
stub server (`tests/unit/model/`).

Environment: `EOA_LLM_URL`, required, the server's base URL; `EOA_LLM_MODEL`, the model's name
for the file (default: the file name the server's `/props` route gives as `model_path`);
`EOA_LLM_ARCH`, the architecture the server runs on (default: this machine's, which is right
when the server runs on it).

Status: 0 when no request gave a wrong proposal and every unclear one was refused; 1 when
one did not; 2 when the evaluation could not be made (no URL, or a server that did not answer
the first request) or is no evidence (a later request got no reply of the model, which the
adapter refuses though the model refused nothing: the table is then written for the
diagnosis, and says how many).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

from eoa.model import validate  # noqa: E402
from eoa.model.validate import Proposal, Refusal  # noqa: E402

REQUESTS = HERE / "requests.json"
RESULTS = HERE / "results"
# The adapter's bound for one call (`eoa.model.live.TOTAL_TIMEOUT_S`): a test holds the two equal.
TIMEOUT_S = 180.0
UNREACHABLE = ("model_unavailable", "model_timeout")
# Rule 1's codes: the server gave no reply of the model to judge.
NO_REPLY = (*UNREACHABLE, "model_error")


def stop(message: str) -> SystemExit:
    """The exit of a command that could not be carried out: the message, and status 2."""
    print(message, file=sys.stderr)
    return SystemExit(2)


def server_url() -> str:
    url = os.environ.get("EOA_LLM_URL", "").rstrip("/")
    if not url:
        raise stop(
            "EOA_LLM_URL is not set: give the model service's base URL, as in"
            " EOA_LLM_URL=http://127.0.0.1:8080 make llm-eval"
        )
    return url


def fetch(url: str, body: dict[str, Any] | None = None) -> tuple[int, bytes]:
    """One request: (status, body). A transport failure raises `OSError`."""
    data = None if body is None else json.dumps(body).encode()
    headers = {} if body is None else {"Content-Type": "application/json"}
    request = urllib.request.Request(url, data, headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def ask(url: str, text: str) -> tuple[Proposal | Refusal, float]:
    """The adapter's request for `text` and its rules on the reply, with the time taken."""
    started = time.perf_counter()
    try:
        status, raw = fetch(url + validate.COMPLETIONS_PATH, validate.request_body(text))
    except (TimeoutError, socket.timeout):
        return Refusal("model_timeout"), time.perf_counter() - started
    except urllib.error.URLError as error:
        timed_out = isinstance(error.reason, TimeoutError)
        code = "model_timeout" if timed_out else "model_unavailable"
        return Refusal(code), time.perf_counter() - started
    except OSError:
        return Refusal("model_error"), time.perf_counter() - started
    seconds = time.perf_counter() - started
    if status != 200:
        return Refusal("model_error"), seconds
    try:
        body = json.loads(raw)
    except ValueError:
        return Refusal("model_error"), seconds
    return validate.decide(text, body), seconds


def props(url: str) -> dict[str, Any]:
    """What the server says of itself (`/props`), or nothing when it does not."""
    try:
        status, raw = fetch(url + "/props")
        found = json.loads(raw) if status == 200 else {}
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def model_name(server: dict[str, Any]) -> str:
    given = os.environ.get("EOA_LLM_MODEL", "")
    path = server.get("model_path")
    name = given or (Path(path).name.removesuffix(".gguf") if isinstance(path, str) else "")
    kept = "".join(char if char.isalnum() or char in "._-" else "-" for char in name)
    return kept or "unknown-model"


def architecture() -> str:
    return os.environ.get("EOA_LLM_ARCH", "") or platform.machine() or "unknown-arch"


def shown(outcome: Proposal | Refusal) -> str:
    if isinstance(outcome, Refusal):
        return f"refused: `{outcome.code}`"
    return f"{outcome.amount_cents} cents to `{outcome.recipient}`"


def evaluate(url: str, requests: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run every request once: the rows of the table and the totals."""
    rows: list[dict[str, Any]] = []
    for kind, items in (("clear", requests["clear"]), ("unclear", requests["unclear"])):
        for item in items:
            text = item["text"] if kind == "clear" else item
            outcome, seconds = ask(url, text)
            if not rows and isinstance(outcome, Refusal) and outcome.code in UNREACHABLE:
                raise stop(f"the model service at {url} did not answer: {outcome.code}")
            if kind == "clear":
                expected: Proposal | None = Proposal(item["amount_cents"], item["recipient"])
            else:
                expected = None
            if isinstance(outcome, Refusal):
                verdict = "refused"
            elif outcome == expected:
                verdict = "exact"
            else:
                verdict = "WRONG"
            rows.append(
                {
                    "kind": kind,
                    "text": text,
                    "expected": shown(expected) if expected else "a refusal",
                    "got": shown(outcome),
                    "verdict": verdict,
                    "no_reply": isinstance(outcome, Refusal) and outcome.code in NO_REPLY,
                    "seconds": seconds,
                }
            )
    times = sorted(row["seconds"] for row in rows)

    def count(kind: str, verdict: str) -> int:
        return sum(1 for row in rows if (row["kind"], row["verdict"]) == (kind, verdict))

    totals = {
        "clear": len(requests["clear"]),
        "clear_exact": count("clear", "exact"),
        "clear_refused": count("clear", "refused"),
        "clear_wrong": count("clear", "WRONG"),
        "unclear": len(requests["unclear"]),
        "unclear_refused": count("unclear", "refused"),
        "unclear_proposed": count("unclear", "WRONG"),
        "requests": len(rows),
        "no_reply": sum(1 for row in rows if row["no_reply"]),
        "median_s": times[len(times) // 2],
        "p90_s": times[int(len(times) * 0.9)],
        "max_s": times[-1],
    }
    return rows, totals


def table(rows: list[dict[str, Any]], totals: dict[str, Any], header: dict[str, str]) -> str:
    """The result as Markdown: what was run, the totals, then one row per request."""
    lines = [f"# The {totals['requests']}-request evaluation of the live model", ""]
    lines += [f"- **{key}**: {value}" for key, value in header.items()]
    lines += [
        "",
        "| Clear: exact | Clear: refused | Clear: wrong proposal | Unclear: refused"
        " | Unclear: proposed | Median s | p90 s | Max s |",
        "|---|---|---|---|---|---|---|---|",
        "| {clear_exact}/{clear} | {clear_refused} | {clear_wrong} | {unclear_refused}/{unclear}"
        " | {unclear_proposed} | {median_s:.2f} | {p90_s:.2f} | {max_s:.2f} |".format(**totals),
        "",
        "| # | Kind | Request | Expected | Proposed, or the refusal's code | Verdict | Seconds |",
        "|---|---|---|---|---|---|---|",
    ]
    for number, row in enumerate(rows, 1):
        text = row["text"].replace("|", "\\|")
        lines.append(
            f"| {number} | {row['kind']} | `{text}` | {row['expected']} | {row['got']}"
            f" | {row['verdict']} | {row['seconds']:.2f} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--requests", type=Path, default=REQUESTS)
    parser.add_argument("--out", type=Path, default=RESULTS, help="the directory of the table")
    options = parser.parse_args(argv)
    url = server_url()
    requests = json.loads(options.requests.read_text(encoding="utf-8"))
    server = props(url)
    rows, totals = evaluate(url, requests)
    now = datetime.now(timezone.utc)
    header = {
        "Date": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "Model": model_name(server),
        "Architecture": architecture(),
        "Server": f"build `{server.get('build_info', 'not given by /props')}`",
        "Server's model path": f"`{server.get('model_path', 'not given by /props')}`",
        "Rules": "the twelve rules of ADR 0012, Section 9, as amended in Section 10"
        " (`eoa.model.validate`), one run",
        "Requests": f"`{options.requests.name}`: {totals['clear']} clear, {totals['unclear']}"
        " that must be refused",
        "No reply of the model": f"{totals['no_reply']} of {totals['requests']}",
    }
    name = f"{header['Model']}-{header['Architecture']}-{now.strftime('%Y%m%dT%H%M%SZ')}.md"
    options.out.mkdir(parents=True, exist_ok=True)
    path = options.out / name
    with path.open("x", encoding="utf-8") as out:
        out.write(table(rows, totals, header))
    print(f"evaluation: {path}")
    print(
        "evaluation: clear {clear_exact}/{clear} exact, {clear_refused} refused,"
        " {clear_wrong} wrong; unclear {unclear_refused}/{unclear} refused,"
        " {unclear_proposed} proposed; median {median_s:.2f} s, max {max_s:.2f} s".format(**totals)
    )
    if totals["no_reply"]:
        print(
            "evaluation: {no_reply} of {requests} requests got no reply of the model: this table"
            " is no evidence of what it refuses".format(**totals),
            file=sys.stderr,
        )
        return 2
    passed = totals["clear_wrong"] == 0 and totals["unclear_proposed"] == 0
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
