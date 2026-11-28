"""Persistent, atomic admission control. All amounts are integer millionths of a USD."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

MICROS = 1_000_000
PROTOTYPE_LIMIT = 20 * MICROS
PITCH_LIMIT = 10 * MICROS
WARNING = 16 * MICROS


def ceil_micros(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_CEILING))


class Budget:
    def __init__(self, path: Path, phase: str, opening_usd: str, minimum_turn: int):
        self.path = path
        self.phase = phase
        self.limit = PITCH_LIMIT if phase == "pitch" else PROTOTYPE_LIMIT
        self.opening = ceil_micros(Decimal(opening_usd) * MICROS)
        self.minimum_turn = minimum_turn

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS budget_charge (
                    phase TEXT, id TEXT, reserved INTEGER NOT NULL, charged INTEGER, usage TEXT,
                    PRIMARY KEY (phase, id)
                )""")
                db.execute("BEGIN IMMEDIATE")
                db.execute("""INSERT INTO budget_charge VALUES (?, 'opening', 0, ?, NULL)
                    ON CONFLICT (phase, id) DO UPDATE SET charged = max(charged, excluded.charged)
                    WHERE charged < excluded.charged""", (self.phase, self.opening))
                yield db
        finally:
            db.close()

    def _totals(self, db):
        return db.execute("""SELECT coalesce(sum(charged), 0),
            coalesce(sum(CASE WHEN charged IS NULL THEN reserved END), 0)
            FROM budget_charge WHERE phase = ?""", (self.phase,)).fetchone()

    def snapshot(self) -> dict:
        with self._db() as db:
            spent, held = self._totals(db)
            inputs, outputs, stt_spent, stt_seconds, stt_inputs, stt_outputs = db.execute("""
                WITH usage_rows AS (
                    SELECT charged, (substr(id, -4) = ':stt' OR instr(id, ':stt:') > 0) AS stt,
                        json_extract(usage, '$.input_tokens') AS inputs,
                        json_extract(usage, '$.output_tokens') AS outputs,
                        coalesce(json_extract(usage, '$.audio_seconds'), json_extract(usage, '$.seconds')) AS seconds
                    FROM budget_charge WHERE phase = ? AND charged IS NOT NULL
                )
                SELECT coalesce(sum(inputs), 0), coalesce(sum(outputs), 0),
                    coalesce(sum(charged) FILTER (WHERE stt), 0),
                    coalesce(sum(seconds) FILTER (WHERE stt), 0),
                    sum(inputs) FILTER (WHERE stt), sum(outputs) FILTER (WHERE stt)
                FROM usage_rows
            """, (self.phase,)).fetchone()
        return {
            "phase": self.phase,
            "spent_usd": spent / MICROS,
            "input_tokens": inputs,
            "output_tokens": outputs,
            "transcription": {
                "spent_usd": stt_spent / MICROS,
                "audio_seconds": stt_seconds,
                "input_tokens": stt_inputs,
                "output_tokens": stt_outputs,
            },
            "pending_usd": held / MICROS,
            "limit_usd": self.limit / MICROS,
            "pitch_reserve_usd": PITCH_LIMIT / MICROS,
            "warning": self.phase == "prototype" and spent >= WARNING,
            "cutoff": self.limit - spent < self.minimum_turn,
            "can_start": self.limit - spent - held >= self.minimum_turn,
        }

    def reserve_turn(self, turn: str, stt: int, replies: dict[str, int]) -> str:
        """Atomically reserve the transcription and every reply step (name -> worst case) before any provider call."""
        return self._reserve({turn + ":stt": stt, **{f"{turn}:{name}": amount for name, amount in replies.items()}})

    def reserve_charge(self, charge: str, amount: int) -> str:
        return self._reserve({charge: amount})

    def _reserve(self, charges: dict[str, int]) -> str:
        with self._db() as db:
            if any(db.execute("SELECT 1 FROM budget_charge WHERE phase = ? AND id = ?", (self.phase, charge)).fetchone()
                   for charge in charges):
                return "duplicate"
            spent, held = self._totals(db)
            if spent + held + sum(charges.values()) > self.limit:
                return "cutoff"
            db.executemany("INSERT INTO budget_charge VALUES (?, ?, ?, NULL, NULL)", [
                (self.phase, charge, amount) for charge, amount in charges.items()
            ])
        return "accepted"

    def record(self, charge: str, amount: int, usage: dict | None = None) -> None:
        """Book money that is already spent (a live call's reply). It counts even past the cap,
        so the cutoff sees it; the same id twice is booked once."""
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO budget_charge VALUES (?, ?, ?, ?, ?)",
                       (self.phase, charge, amount, amount, json.dumps(usage) if usage is not None else None))

    def settle(self, charge: str, amount: int, usage: dict | None = None) -> None:
        with self._db() as db:
            db.execute("UPDATE budget_charge SET charged = ?, usage = ? WHERE phase = ? AND id = ? AND charged IS NULL",
                       (amount, json.dumps(usage) if usage is not None else None, self.phase, charge))
