"""
Tests for UIState — trace mutation, task tracking, log buffering.
Uses publish_and_wait for synchronous event delivery in tests.
"""
import asyncio
import pytest
from services.event_bus import EventBus
from net_deepagent_cli.tui.models.ui_models import NodeStatus


# We create a fresh UIState with a fresh EventBus for each test to avoid
# cross-test state contamination.
def make_state():
    """Create an isolated UIState wired to a fresh EventBus."""
    import services.event_bus as eb_module
    bus = EventBus()
    # Temporarily replace the singleton so UIState picks up our test bus
    original = eb_module._bus
    eb_module._bus = bus

    import importlib
    import net_deepagent_cli.tui.services.ui_state as us_module
    us_module._state = None  # reset singleton
    state = us_module.get_ui_state()

    # Restore
    eb_module._bus = original
    return state, bus


@pytest.fixture
def ctx():
    state, bus = make_state()
    return state, bus


@pytest.mark.asyncio
async def test_agent_started_creates_node(ctx):
    state, bus = ctx
    from net_deepagent_cli.tui.events.event_types import AgentStarted
    await bus.publish_and_wait(AgentStarted(node_id="a1", label="reader:1", parent_id=None))
    assert "a1" in state.nodes
    assert state.nodes["a1"].status == NodeStatus.RUNNING
    assert state.nodes["a1"].label == "reader:1"


@pytest.mark.asyncio
async def test_agent_finished_updates_status(ctx):
    state, bus = ctx
    from net_deepagent_cli.tui.events.event_types import AgentStarted, AgentFinished
    await bus.publish_and_wait(AgentStarted(node_id="a2", label="planner"))
    await bus.publish_and_wait(AgentFinished(node_id="a2", prompt_tokens=100, completion_tokens=50))
    node = state.nodes["a2"]
    assert node.status == NodeStatus.DONE
    assert node.prompt_tokens == 100
    assert node.completion_tokens == 50


@pytest.mark.asyncio
async def test_agent_failed_sets_error(ctx):
    state, bus = ctx
    from net_deepagent_cli.tui.events.event_types import AgentStarted, AgentFailed
    await bus.publish_and_wait(AgentStarted(node_id="a3", label="eval"))
    await bus.publish_and_wait(AgentFailed(node_id="a3", error="Timeout"))
    assert state.nodes["a3"].status == NodeStatus.ERROR
    assert state.nodes["a3"].error_message == "Timeout"
    assert state.total_error_count == 1


@pytest.mark.asyncio
async def test_parent_child_relationship(ctx):
    state, bus = ctx
    from net_deepagent_cli.tui.events.event_types import AgentStarted
    await bus.publish_and_wait(AgentStarted(node_id="root", label="main", parent_id=None))
    await bus.publish_and_wait(AgentStarted(node_id="child1", label="reader:1", parent_id="root"))
    await bus.publish_and_wait(AgentStarted(node_id="child2", label="reader:2", parent_id="root"))
    children = state.children_of("root")
    assert len(children) == 2
    assert state.root_nodes() == [state.nodes["root"]]


@pytest.mark.asyncio
async def test_program_lifecycle(ctx):
    state, bus = ctx
    from net_deepagent_cli.tui.events.event_types import TaskStarted, TaskCompleted
    await bus.publish_and_wait(TaskStarted(task_id="p1", task_name="deep-network-analysis"))
    assert "p1" in state.tasks
    assert state.tasks["p1"].status == NodeStatus.RUNNING
    await bus.publish_and_wait(TaskCompleted(task_id="p1", total_tokens=500))
    assert state.tasks["p1"].status == NodeStatus.DONE


@pytest.mark.asyncio
async def test_log_entries_appended(ctx):
    state, bus = ctx
    from net_deepagent_cli.tui.events.event_types import AgentStarted
    await bus.publish_and_wait(AgentStarted(node_id="x1", label="summarizer"))
    assert any("summarizer" in e.source for e in state.log_entries)


@pytest.mark.asyncio
async def test_conversation_populated(ctx):
    state, bus = ctx
    from net_deepagent_cli.tui.events.event_types import UserMessageReceived, AssistantMessageReceived
    await bus.publish_and_wait(UserMessageReceived(content="Investigate OSPF"))
    await bus.publish_and_wait(AssistantMessageReceived(content="Planning network analysis…"))
    roles = [m["role"] for m in state.conversation]
    assert "user" in roles
    assert "assistant" in roles


def test_normalize_content():
    from net_deepagent_cli.tui.services.ui_state import normalize_content

    # Plain string
    assert normalize_content("hello world") == "hello world"
    assert normalize_content("") == ""
    assert normalize_content(None) == ""

    # OpenAI Responses API content block structure
    openai_blocks = [
        {"type": "text", "text": "RESULT\n-------\nHello! I'm workerXY.", "phase": "final_answer"}
    ]
    assert normalize_content(openai_blocks) == "RESULT\n-------\nHello! I'm workerXY."

    # Multi-block list
    multi_blocks = [
        {"type": "text", "text": "First paragraph."},
        {"type": "text", "text": "Second paragraph."}
    ]
    assert normalize_content(multi_blocks) == "First paragraph.\nSecond paragraph."

    # Dict with text
    assert normalize_content({"text": "sample text"}) == "sample text"


@pytest.mark.asyncio
async def test_assistant_message_content_block_normalized(ctx):
    state, bus = ctx
    from net_deepagent_cli.tui.events.event_types import AssistantMessageReceived
    openai_blocks = [
        {"type": "text", "text": "OSPF adjacency is UP.", "phase": "final_answer"}
    ]
    await bus.publish_and_wait(AssistantMessageReceived(content=openai_blocks))
    assert state.conversation[-1]["content"] == "OSPF adjacency is UP."
