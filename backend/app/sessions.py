"""In-memory registry of live sessions (lost on restart, like the calls themselves)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from .cases import Case, Persona
from .logs import SessionLog


@dataclass
class Session:
    id: str
    case: Case
    persona: Persona
    mode: str
    log: SessionLog
    call_id: str | None = None
    transcribe_model: str = ""
    controller: Any = None  # controller.ControllerSession in controller mode
    sideband_task: asyncio.Task | None = None
    ended: bool = False
    info: dict[str, Any] = field(default_factory=dict)
    created: float = field(default_factory=time.monotonic)
    turn_active: bool = False
    history: list[tuple[str, str]] = field(default_factory=list)

    def stop(self) -> None:
        self.ended = True
        if self.sideband_task and not self.sideband_task.done():
            self.sideband_task.cancel()


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}

    def add(self, session: Session) -> None:
        self._sessions[session.id] = session

    def sweep(self, max_age_s: float) -> list[Session]:
        """Drop sessions nobody ended (tab closed without the beacon getting through)."""
        now = time.monotonic()
        old = [s for s in self._sessions.values() if now - s.created > max_age_s]
        for s in old:
            s.stop()
            s.log.write("session_ended", reason="expired")
            del self._sessions[s.id]
        return old

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    def pop(self, session_id: str) -> Session | None:
        return self._sessions.pop(session_id, None)

    def all(self) -> list[Session]:
        return list(self._sessions.values())
