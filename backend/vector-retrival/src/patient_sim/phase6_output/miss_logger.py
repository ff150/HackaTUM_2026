import queue
import threading
from datetime import datetime, timezone
from pathlib import Path

import orjson


class JsonlMissLogger:
    """Async miss queue for educator review (one JSON object per line). Logging never blocks or fails the response;
    nothing is ever promoted into the vector DB automatically."""

    def __init__(self, path: str):
        self.path, self.q = Path(path), queue.Queue(maxsize=1000)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._drain, daemon=True).start()

    def log(self, patient_id: str, resolved_question: str, reply_text: str) -> None:
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "patient_id": patient_id,
               "resolved_question": resolved_question, "reply_text": reply_text}
        try:
            self.q.put_nowait(row)
        except queue.Full:  # shortcut: drop on overflow rather than block the live conversation
            pass

    def flush(self) -> None:
        """Wait until everything queued so far is written (tests, graceful shutdown)."""
        self.q.join()

    def _drain(self) -> None:
        while True:
            row = self.q.get()
            try:
                with self.path.open("ab") as f:
                    f.write(orjson.dumps(row) + b"\n")
            except OSError:
                pass
            finally:
                self.q.task_done()
