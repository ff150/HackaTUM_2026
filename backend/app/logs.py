"""One JSON-lines file per session: logs/<session_id>.jsonl.

Record kinds and fields are documented in docs/m0-plan.md ("Log format") with an example
in logs/example.jsonl. Every record gets `session_id`, `kind` and `ts` (unix seconds).
"""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def new_session_id() -> str:
    return uuid.uuid4().hex


class SessionLog:
    def __init__(self, log_dir: Path, session_id: str):
        if not SESSION_ID_RE.match(session_id):
            raise ValueError("invalid session id")
        self.session_id = session_id
        self.path = log_dir / f"{session_id}.jsonl"

    def write(self, kind: str, /, **fields: Any) -> dict[str, Any]:
        record: dict[str, Any] = {"session_id": self.session_id, "kind": kind, "ts": round(time.time(), 3)}
        record.update({k: v for k, v in fields.items() if k not in record})  # can't overwrite the header
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record


def existing_log(log_dir: Path, session_id: str) -> SessionLog | None:
    """The log of a session this server started, or None (unknown or malformed id)."""
    if not isinstance(session_id, str) or not SESSION_ID_RE.match(session_id):
        return None
    log = SessionLog(log_dir, session_id)
    return log if log.path.is_file() else None
