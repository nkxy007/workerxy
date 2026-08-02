"""
Tests for the shared EventBus — async fan-out, ordering, error isolation.
"""
import asyncio
import pytest
from services.event_bus import EventBus
from net_deepagent_cli.tui.events.event_types import AgentStarted, AgentFinished, ToolStarted


@pytest.fixture
def bus():
    return EventBus()


@pytest.mark.asyncio
async def test_subscribe_and_receive(bus):
    received = []
    async def handler(event):
        received.append(event)
    await bus.subscribe(AgentStarted, handler)
    await bus.publish_and_wait(AgentStarted(node_id="n1", label="reader:1"))
    assert len(received) == 1
    assert received[0].node_id == "n1"


@pytest.mark.asyncio
async def test_fan_out_multiple_subscribers(bus):
    results = []
    async def h1(e): results.append(("h1", e.node_id))
    async def h2(e): results.append(("h2", e.node_id))
    await bus.subscribe(AgentStarted, h1)
    await bus.subscribe(AgentStarted, h2)
    await bus.publish_and_wait(AgentStarted(node_id="n2", label="planner"))
    assert ("h1", "n2") in results
    assert ("h2", "n2") in results


@pytest.mark.asyncio
async def test_event_type_isolation(bus):
    """Handler for AgentStarted should NOT receive ToolStarted events."""
    received = []
    async def handler(event): received.append(event)
    await bus.subscribe(AgentStarted, handler)
    await bus.publish_and_wait(ToolStarted(node_id="t1", tool_name="ssh"))
    assert len(received) == 0


@pytest.mark.asyncio
async def test_error_in_handler_does_not_crash_bus(bus):
    """A broken handler must not prevent other handlers from receiving events."""
    ok_received = []
    async def broken(e): raise RuntimeError("boom")
    async def ok(e): ok_received.append(e)
    await bus.subscribe(AgentStarted, broken)
    await bus.subscribe(AgentStarted, ok)
    await bus.publish_and_wait(AgentStarted(node_id="n3", label="eval"))
    assert len(ok_received) == 1


@pytest.mark.asyncio
async def test_unsubscribe(bus):
    received = []
    async def handler(e): received.append(e)
    await bus.subscribe(AgentStarted, handler)
    await bus.unsubscribe(AgentStarted, handler)
    await bus.publish_and_wait(AgentStarted(node_id="n4", label="x"))
    assert len(received) == 0


@pytest.mark.asyncio
async def test_sync_subscribe(bus):
    received = []
    async def handler(e): received.append(e)
    bus.subscribe_sync(AgentFinished, handler)
    await bus.publish_and_wait(AgentFinished(node_id="n5"))
    assert len(received) == 1
