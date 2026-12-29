"""Shared verdict recording for runtime policy adapters (template ADR 0014, 0063).

A verdict posted by a session that re-ran a denied command does not count (#1638; agent-delivery
Section 3): when the adapter passes the hook's `payload`, the recorder reads the subagent's
transcript (turn_budget.identity and transcript_of, the PostToolUse hook's reading) and runs
the stop hook's deny-redo check on it (gate_on_stop.transcript_redos). A finding records the
verdict with a `void` field naming each denied command, its reason, and the re-run, which
scripts/agent_merge.py refuses. The check reads the transcript as it stands before the post
runs, with the post itself as its last run (#1793), so a post that re-runs a denied command
is void even for a Reviewer whose stop hook never runs; the stop hook checks the post too,
and its `deny_redo` record voids the verdict as well.
Under Grok Build a Reviewer launched through scripts/agent_launch.py has no subagent
transcript and no stop record: the recorder reads its session's own transcript instead
(grok_session_transcript, #1734).
"""
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import policy  # noqa: E402

try:
    import session_records  # noqa: E402
except BaseException:  # noqa: BLE001
    session_records = None

# The length each command and reason is cut to in a void record (session_records.bounded).
VOID_PART_LIMIT = 300


def grok_session_transcript(payload):
    """The Grok Build session's own transcript, `<id>/<id>.jsonl`, when the hook `payload` is
    Grok's and its `transcript_path` names its `sessionId` so (#1734); else None. A Reviewer
    launched through scripts/agent_launch.py runs as its headless session's main agent, so it
    has no subagent transcript for turn_budget.identity: its PreToolUse names the session's
    own transcript, as the capture's main-session payload does (tests/fixtures/grok/
    subagent_payloads.json). Only a review agent's post reaches the recorder, and the main
    session of a spawned run is none, so the path read is a launched role's."""
    if "hookEventName" not in payload:
        return None
    session, given = payload.get("sessionId"), payload.get("transcript_path")
    if (not isinstance(session, str) or not session or session in (".", "..") or "/" in session
            or payload.get("session_id", session) != session
            or not isinstance(given, str) or payload.get("transcriptPath", given) != given):
        return None
    path = Path(given)
    if (path.name, path.parent.name) != (f"{session}.jsonl", session):
        return None
    return path


def redo_void(payload, checkout, command=None):
    """The `void` text of a verdict whose session re-ran a denied command, or None: the
    deny-redo findings of the subagent transcript the hook `payload` names, or of a Grok
    session's own (grok_session_transcript), judged from `checkout`, with the post `command`
    read as its last run, so a post that is itself the re-run is found (#1793). None without
    a payload or a transcript; a transcript the check cannot read counts as no match, as at
    the stop."""
    if not isinstance(payload, dict):
        return None
    import gate_on_stop  # noqa: E402 - only a verdict post pays for the import
    import turn_budget  # noqa: E402
    who = turn_budget.identity(payload)
    if who is None:
        transcript = grok_session_transcript(payload)
    else:
        transcript = turn_budget.transcript_of(payload, who[0], who[2])
    if transcript is None:
        return None
    found = gate_on_stop.transcript_redos(str(transcript), checkout or ".", then=command)
    if not found:
        return None

    def cut(text):
        return session_records.bounded(text or "", VOID_PART_LIMIT)

    parts = [f"denied: {cut(item['command'])} (reason: {cut(item['reason'])}); "
             + (f"then ran: {cut(item.get('redo'))}" if item.get("route") == "command"
                else f"then {item['tool']}: {cut(item.get('path'))}") for item in found]
    return ("the session re-ran a denied command before this verdict, so it does not count "
            "and a fresh Reviewer reviews the head (agent-delivery Section 3, #1638): "
            + " | ".join(parts))


def record_verdicts(*, checkout, command, read_file, config, agent_type, agent_id, runtime,
                    payload=None):
    """Append verdicts a reviewer posts; block the post when the record cannot be written.
    With the hook's `payload`, a verdict from a session that re-ran a denied command is
    recorded void (redo_void, #1638)."""
    if (config.get("verdict_provenance", True) is False
            or agent_type not in config.get("review_agents", ["reviewer"])):
        return
    records = policy.verdict_records(command, read_file)
    if not records:
        return
    common = subprocess.run(
        ["git", "-C", checkout or ".", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, check=True, timeout=5).stdout.strip()
    if session_records is None:
        raise RuntimeError("session_records is missing: the verdict cannot be recorded")
    void = redo_void(payload, checkout, command)
    record = Path(policy.VERDICT_RECORD)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    entries = []
    for verdict, head in records:
        entry = {"verdict": verdict, "head": head, "agent_type": agent_type,
                 "agent_id": agent_id, "time": now, "runtime": runtime}
        if void:
            entry["void"] = void
        entries.append(json.dumps(entry) + "\n")
    data = "".join(entries).encode("utf-8")
    path = Path(common, record)
    try:
        written = session_records.append_line(common, record.parent.parts, record.name, data)
    except OSError as exc:
        raise RuntimeError(f"the verdict record {path} cannot be written: "
                           f"{exc.strerror or exc}") from exc
    if not written:
        raise RuntimeError(f"the verdict record is not a regular file with one link: {path}")
