"""Spoken answers, kept on disk so an approved answer is paid for and synthesised once.

A bank answer is the same words every time, so its audio only depends on what the speech model is
told: model, voice, speaking style (persona + mood) and text. The first time it is spoken the WAV is
stored; later turns read it back (a few ms instead of 1-2 s, and no TTS charge).

Only approved wording is cached (a bank answer, a learned answer), never free text from the text model.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from decimal import Decimal
from pathlib import Path

log = logging.getLogger("vip")

WAV_HEADER = 44  # the header paid_voice writes: 24 kHz, 16-bit, mono
BYTES_PER_SECOND = 48_000


class TtsCache:
    def __init__(self, folder: Path):
        self.folder = folder

    def _file(self, model: str, voice: str, style: str, text: str) -> Path:
        key = hashlib.sha256("\x1f".join((model, voice, style, text)).encode("utf-8")).hexdigest()
        return self.folder / f"{key}.wav"

    def has(self, model: str, voice: str, style: str, text: str) -> bool:
        return self._file(model, voice, style, text).is_file()

    def get(self, model: str, voice: str, style: str, text: str) -> tuple[str, Decimal] | None:
        """(base64 WAV, seconds of audio) as speak() returns it, or None."""
        try:
            wav = self._file(model, voice, style, text).read_bytes()
        except OSError:
            return None
        if len(wav) <= WAV_HEADER or not wav.startswith(b"RIFF"):
            return None
        return base64.b64encode(wav).decode("ascii"), Decimal(len(wav) - WAV_HEADER) / BYTES_PER_SECOND

    def put(self, model: str, voice: str, style: str, text: str, audio_b64: str) -> None:
        """Best effort: a full disk or a read-only folder must never break a turn."""
        path = self._file(model, voice, style, text)
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_bytes(base64.b64decode(audio_b64))
            os.replace(tmp, path)  # atomic: a reader never sees half a file
        except (OSError, ValueError):
            log.warning("tts cache: could not store %s", path.name, exc_info=True)
