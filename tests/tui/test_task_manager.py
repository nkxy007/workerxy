"""
Tests for TaskManager — async execution, lifecycle events, concurrency, cancellation.
Uses a fresh EventBus + UIState for each test to avoid cross-test contamination.
"""
import asyncio
import pytest
from services.event_bus import EventBus
from net_deepagent_cli.tui.models.ui_models import NodeStatus


# ── Helpers ──────────────────────────────────────────────────────────────────


def make_isolated_context():
    """Create an isolated (TaskManager, UIState, EventBus) triple for testing."""
    import services.event_bus as eb_module
    import net_deepagent_cli.tui.services.ui_state as us_module
    import net_deepagent_cli.tui.services.task_manager as tm_module

    bus = EventBus()
    original_bus = eb_module._bus
    original_state = us_module._state

    eb_module._bus = bus
    us_module._state = None
    state = us_module.get_ui_state()

    # TaskManager must be constructed *after* the singleton bus is replaced
    manager = tm_module.TaskManager()

    # Restore singletons so other tests are unaffected
    eb_module._bus = original_bus
    us_module._state = original_state

    return manager, state, bus


class EchoAgent:
    """Returns a fixed message immediately."""
    def __init__(self, reply: str = "Hello from test agent"):
        self.reply = reply

    async def astream_events(self, args, version, **kwargs):
        from types import SimpleNamespace
        msg = SimpleNamespace(content=self.reply, response_metadata={})
        yield {
            "event": "on_chain_start",
            "run_id": "root-123",
            "name": "echo",
            "parent_ids": []
        }
        yield {
            "event": "on_chain_end",
            "run_id": "root-123",
            "name": "echo",
            "data": {"output": {"messages": [msg]}},
            "parent_ids": []
        }


class SlowAgent:
    """Takes 'delay' seconds before responding."""
    def __init__(self, delay: float = 0.2, reply: str = "Done"):
        self.delay = delay
        self.reply = reply

    async def astream_events(self, args, version, **kwargs):
        from types import SimpleNamespace
        msg = SimpleNamespace(content=self.reply, response_metadata={})
        yield {
            "event": "on_chain_start",
            "run_id": "root-slow",
            "name": "slow",
            "parent_ids": []
        }
        await asyncio.sleep(self.delay)
        yield {
            "event": "on_chain_end",
            "run_id": "root-slow",
            "name": "slow",
            "data": {"output": {"messages": [msg]}},
            "parent_ids": []
        }


class BrokenAgent:
    """Always raises an exception."""
    async def astream_events(self, args, version, **kwargs):
        yield {
            "event": "on_chain_start",
            "run_id": "root-broken",
            "name": "broken",
            "parent_ids": []
        }
        raise ValueError("Something went wrong inside the agent")


class VerySlowAgent:
    """Sleeps for a very long time — used for cancellation tests."""
    async def astream_events(self, args, version, **kwargs):
        yield {
            "event": "on_chain_start",
            "run_id": "root-veryslow",
            "name": "veryslow",
            "parent_ids": []
        }
        await asyncio.sleep(60)



# ── Tests ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_happy_path_single_task():
    """A submitted task emits TaskStarted then TaskCompleted and populates conversation."""
    manager, state, bus = make_isolated_context()

    task_id = await manager.submit_task(EchoAgent(), "say hello")

    # Wait for background coroutine to complete
    await asyncio.sleep(0.2)

    # Task row in the Tasks panel should exist and be DONE
    assert task_id in state.tasks, "Task was never registered in UIState"
    assert state.tasks[task_id].status == NodeStatus.DONE, (
        f"Expected DONE, got {state.tasks[task_id].status}"
    )

    # Conversation should contain an assistant reply
    roles = [m["role"] for m in state.conversation]
    assert "assistant" in roles, "No assistant message in conversation after task completed"


@pytest.mark.asyncio
async def test_concurrent_tasks():
    """Two tasks submitted concurrently run in parallel — the fast one finishes first."""
    manager, state, bus = make_isolated_context()

    completion_order = []

    class OrderedAgent:
        def __init__(self, name: str, delay: float):
            self.name = name
            self.delay = delay

        async def astream_events(self, args, version, **kwargs):
            yield {
                "event": "on_chain_start",
                "run_id": f"root-{self.name}",
                "name": self.name,
                "parent_ids": []
            }
            await asyncio.sleep(self.delay)
            completion_order.append(self.name)
            from types import SimpleNamespace
            msg = SimpleNamespace(content=f"Reply from {self.name}", response_metadata={})
            yield {
                "event": "on_chain_end",
                "run_id": f"root-{self.name}",
                "name": self.name,
                "data": {"output": {"messages": [msg]}},
                "parent_ids": []
            }

    # Submit slow task first, then fast task
    id_slow = await manager.submit_task(OrderedAgent("slow", 0.3), "slow prompt")
    id_fast = await manager.submit_task(OrderedAgent("fast", 0.05), "fast prompt")

    # Wait long enough for both to finish
    await asyncio.sleep(0.5)

    assert id_slow in state.tasks, "Slow task not found in UIState"
    assert id_fast in state.tasks, "Fast task not found in UIState"

    # Both should be done
    assert state.tasks[id_slow].status == NodeStatus.DONE
    assert state.tasks[id_fast].status == NodeStatus.DONE

    # Fast task should have completed before slow task despite being submitted second
    assert completion_order == ["fast", "slow"], (
        f"Expected ['fast', 'slow'], got {completion_order} — tasks may not be running concurrently"
    )


@pytest.mark.asyncio
async def test_task_failure():
    """An agent exception propagates to TaskFailed and marks the task as ERROR in UIState."""
    manager, state, bus = make_isolated_context()

    task_id = await manager.submit_task(BrokenAgent(), "trigger error")
    await asyncio.sleep(0.1)

    assert task_id in state.tasks, "Failed task was never registered in UIState"
    assert state.tasks[task_id].status == NodeStatus.ERROR, (
        f"Expected ERROR, got {state.tasks[task_id].status}"
    )


@pytest.mark.asyncio
async def test_task_cancellation():
    """Cancelling a running task transitions it to CANCELLED status in UIState."""
    manager, state, bus = make_isolated_context()

    task_id = await manager.submit_task(VerySlowAgent(), "do something very slow")

    # Let the task start before cancelling
    await asyncio.sleep(0.05)

    assert task_id in state.tasks, "Task was never registered before cancel"
    assert state.tasks[task_id].status == NodeStatus.RUNNING

    cancelled = await manager.cancel_task(task_id)
    await asyncio.sleep(0.1)

    assert cancelled is True, "cancel_task() returned False — task may not have been found"
    assert state.tasks[task_id].status in (NodeStatus.CANCELLED, NodeStatus.ERROR), (
        f"Expected CANCELLED/ERROR after cancel, got {state.tasks[task_id].status}"
    )
