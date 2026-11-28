"""Sideband: the server attaches to the browser's live call over WebSocket. It books every
reply's real cost against the budget (all live calls), and in controller mode with
CONTROLLER_TRANSPORT=sideband it also runs the disclosure controller there, so facts that are
still locked never leave the server.
Guide: https://developers.openai.com/api/docs/guides/voice-server-controls

Not verified against the live API yet (no key at the time of writing): whether the sideband
receives events caused by the browser's audio, and whether it may send response.create.
If it doesn't, the browser watchdog keeps the patient talking and the team switches
CONTROLLER_TRANSPORT=relay. Test this first at the Saturday gating spike.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, ConnectionClosedOK, InvalidStatus, WebSocketException

from .config import Settings
from .sessions import Session

log = logging.getLogger("vip.sideband")

RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0)  # then give up
STABLE_AFTER_S = 10.0  # a connection that lasted this long resets the retry budget
MAX_CONNECTIONS = 12  # per session, whatever happens
TICK_S = 0.5  # how often the controller gets a tick (transcript timeouts) while idle
RETRYABLE_FIRST = {404, 409, 425, 429, 500, 502, 503, 504}  # the call may not be attachable yet


def _safe(session: Session, fn: Callable[..., list[dict[str, Any]]], *args: Any) -> list[dict[str, Any]]:
    """A controller bug must not end the session's controller: log it and carry on."""
    try:
        return fn(*args)
    except Exception as e:
        log.exception("controller failed")
        what = args[0].get("type") if args and isinstance(args[0], dict) else fn.__name__
        session.log.write("controller_error", event_type=what, error=repr(e)[:300])
        return []


async def _send_all(ws: ClientConnection, events: list[dict[str, Any]], outbox: list[dict[str, Any]]) -> None:
    """Send in order. If the connection breaks midway, keep the unsent notes for the next
    connection (the controller already counts those facts as unlocked)."""
    for i, ev in enumerate(events):
        try:
            await ws.send(json.dumps(ev))
        except BaseException:
            outbox.extend(e for e in events[i:] if e.get("type") == "conversation.item.create")
            raise


def _no_events(session: Session, fn: Callable[..., list[dict[str, Any]]], *args: Any) -> list[dict[str, Any]]:
    return []


async def run_sideband(
    session: Session,
    s: Settings,
    on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    run_controller: bool = True,
) -> None:
    """Attach to the call and pump events until the call ends: every event goes to on_event
    (budget accounting), and through the controller if there is one and run_controller."""
    url = f"{s.openai_ws_url}?call_id={session.call_id}"
    headers = {"Authorization": f"Bearer {s.budget_api_key}"}
    controller = session.controller if run_controller else None
    pump = _safe if controller is not None else _no_events
    loop = asyncio.get_running_loop()
    outbox: list[dict[str, Any]] = []
    failures = 0
    connections = 0
    was_connected = False
    try:
        while not session.ended:
            if connections >= MAX_CONNECTIONS:
                session.info["sideband"] = "gave_up"
                session.log.write("sideband", state="gave_up", reason="too many connections")
                return
            connections += 1
            up_since: float | None = None
            try:
                async with connect(url, additional_headers=headers, ping_interval=15, ping_timeout=20, max_size=2**24) as ws:
                    up_since = loop.time()
                    session.log.write("sideband", state="connected", connection=connections)
                    session.info["sideband"] = "connected"
                    resend = [*outbox, *(controller.after_reconnect() if controller and was_connected else [])]
                    outbox.clear()
                    was_connected = True
                    await _send_all(ws, resend, outbox)
                    while True:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), TICK_S)
                        except TimeoutError:
                            if controller is not None:
                                await _send_all(ws, _safe(session, controller.tick), outbox)
                            continue
                        try:
                            event: dict[str, Any] = json.loads(raw)
                        except ValueError:
                            continue
                        if event.get("type") == "error":
                            session.log.write("sideband_error", error=event.get("error"))
                        if on_event is not None:
                            try:
                                await on_event(event)
                            except Exception as e:  # accounting must not end the call's sideband
                                log.exception("sideband on_event failed")
                                session.log.write("budget_error", event_type=event.get("type"), error=repr(e)[:300])
                        if session.ended:
                            return
                        await _send_all(ws, pump(session, controller.handle if controller else None, event), outbox)
            except ConnectionClosedOK:
                session.log.write("sideband", state="closed")  # usually: the call ended
            except InvalidStatus as e:
                status = e.response.status_code
                if was_connected and status == 404:
                    session.info["sideband"] = "ended"
                    session.log.write("sideband", state="call_ended")
                    return
                if was_connected or status not in RETRYABLE_FIRST or failures >= len(RETRY_DELAYS):
                    session.info["sideband"] = "failed"
                    session.log.write("sideband", state="rejected", status=status)
                    log.warning("sideband rejected for %s: %s", session.id, e)
                    return
                session.log.write("sideband", state="not_ready", status=status)
            except (OSError, TimeoutError, ConnectionClosed, WebSocketException) as e:
                session.log.write("sideband", state="dropped", error=f"{type(e).__name__}: {e}"[:300])
                log.warning("sideband dropped for %s: %r", session.id, e)
            if session.ended:
                return
            if up_since is not None and loop.time() - up_since >= STABLE_AFTER_S:
                failures = 0  # it worked for a while: a fresh budget
            if failures >= len(RETRY_DELAYS):
                session.info["sideband"] = "gave_up"
                session.log.write("sideband", state="gave_up", reason="kept failing")
                return
            await asyncio.sleep(RETRY_DELAYS[failures])
            failures += 1
    except asyncio.CancelledError:
        session.log.write("sideband", state="cancelled")
        raise
    except Exception as e:  # never die silently
        log.exception("sideband crashed for %s", session.id)
        session.log.write("sideband", state="crashed", error=repr(e)[:300])
    finally:
        if session.info.get("sideband") == "connected" or "sideband" not in session.info:
            session.info["sideband"] = "ended" if session.ended else "failed"
