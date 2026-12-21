"""Shared verdict recording for runtime policy adapters (template ADR 0014, 0063)."""
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import policy  # noqa: E402

try:
    import session_records  # noqa: E402
except BaseException:  # noqa: BLE001
    session_records = None


def record_verdicts(*, checkout, command, read_file, config, agent_type, agent_id, runtime):
    """Append verdicts a reviewer posts; block the post when the record cannot be written."""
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
    record = Path(policy.VERDICT_RECORD)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    data = "".join(
        json.dumps({"verdict": verdict, "head": head, "agent_type": agent_type,
                    "agent_id": agent_id, "time": now, "runtime": runtime}) + "\n"
        for verdict, head in records).encode("utf-8")
    path = Path(common, record)
    try:
        written = session_records.append_line(common, record.parent.parts, record.name, data)
    except OSError as exc:
        raise RuntimeError(f"the verdict record {path} cannot be written: "
                           f"{exc.strerror or exc}") from exc
    if not written:
        raise RuntimeError(f"the verdict record is not a regular file with one link: {path}")