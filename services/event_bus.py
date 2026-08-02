"""
WorkerXY — Shared Async Event Bus
Lives at services/event_bus.py (shared layer) so it can serve both the TUI
and, in the future, the Streamlit dashboard or any other consumer.

Usage:
    bus = EventBus()
    await bus.subscribe(AgentStarted, my_handler)
    await bus.publish(AgentStarted(node_id="abc", label="reader:1"))
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any, Awaitable, Callable, Type, TypeVar

logger = logging.getLogger("workerxy.event_bus")

T = TypeVar("T")
EventHandler = Callable[[Any], Awaitable[None]]


class EventBus:
    """
    Async fan-out event bus.  Subscribers receive a copy of each published
    event that matches their registered type.  Handlers run as Tasks so a
    slow subscriber never blocks the publisher.
    """

    def __init__(self) -> None:
        # type → list of async callables
        self._subscribers: dict[Type, list[EventHandler]] = defaultdict(list)
        self._lock = asyncio.Lock()

    # ──────────────────────────────────────────────────────────────────────────
    # Public API
    # ──────────────────────────────────────────────────────────────────────────

    async def subscribe(self, event_type: Type[T], handler: EventHandler) -> None:
        """Register an async handler for a specific event type."""
        async with self._lock:
            self._subscribers[event_type].append(handler)
        logger.debug("Subscribed %s → %s", event_type.__name__, handler)

    def subscribe_sync(self, event_type: Type[T], handler: EventHandler) -> None:
        """
        Synchronous registration (safe to call before the event loop starts).
        Should not be called concurrently with publish().
        """
        self._subscribers[event_type].append(handler)

    async def unsubscribe(self, event_type: Type[T], handler: EventHandler) -> None:
        """Remove a previously registered handler."""
        async with self._lock:
            handlers = self._subscribers.get(event_type, [])
            try:
                handlers.remove(handler)
            except ValueError:
                pass

    async def publish(self, event: Any) -> None:
        """
        Publish an event to all registered subscribers.
        Each handler runs as an asyncio Task — publish() returns immediately.
        """
        handlers = self._subscribers.get(type(event), [])
        if not handlers:
            return
        loop = asyncio.get_running_loop()
        for handler in handlers:
            loop.create_task(
                self._safe_call(handler, event),
                name=f"event_bus/{type(event).__name__}",
            )

    async def publish_and_wait(self, event: Any) -> None:
        """
        Publish and wait for all handlers to complete.
        Use for testing or when ordering matters.
        """
        handlers = self._subscribers.get(type(event), [])
        if handlers:
            await asyncio.gather(*(self._safe_call(h, event) for h in handlers))

    # ──────────────────────────────────────────────────────────────────────────
    # Internal
    # ──────────────────────────────────────────────────────────────────────────

    async def _safe_call(self, handler: EventHandler, event: Any) -> None:
        try:
            await handler(event)
        except Exception:
            logger.exception(
                "Unhandled exception in event handler %s for event %s",
                handler,
                type(event).__name__,
            )


# ─── Module-level singleton ───────────────────────────────────────────────────
# Shared instance.  Import and use this directly:
#     from services.event_bus import event_bus
_bus: EventBus | None = None


def get_event_bus() -> EventBus:
    """Return the process-level EventBus singleton, creating it on first call."""
    global _bus
    if _bus is None:
        _bus = EventBus()
    return _bus


# Convenient alias
event_bus = get_event_bus()
