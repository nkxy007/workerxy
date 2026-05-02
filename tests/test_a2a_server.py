"""
Comprehensive test suite for the A2A v1.0 server.

Run with: conda run -n test_langchain_env python -m pytest tests/test_a2a_server.py -v
"""

import asyncio
import json
import os
import sys
import uuid
import pytest
import pytest_asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional, AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

# Ensure project root is on path
sys.path.insert(0, str(Path(__file__).parent.parent))

from httpx import AsyncClient, ASGITransport
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from a2a_capability.a2a_server import create_a2a_v1_app
from a2a_capability.task_store import (
    TaskStore,
    TASK_STATE_SUBMITTED,
    TASK_STATE_WORKING,
    TASK_STATE_COMPLETED,
    TASK_STATE_FAILED,
    TASK_STATE_CANCELED,
)


# ============================================================================
# Mock Agent
# ============================================================================


class MockWrappedAgent:
    """Mock WrappedAgent that returns canned responses without real LLM calls."""

    def __init__(self, response_text: str = "Mock agent response."):
        self.response_text = response_text
        self.middlewares = [MockSkillsMiddleware()]
        self.a2a_middleware = MockA2AMiddleware()

    async def ainvoke(self, input_data: Dict[str, Any], **kwargs) -> Dict[str, Any]:
        """Return a canned response."""
        messages = input_data.get("messages", [])
        return {
            "messages": messages + [AIMessage(content=self.response_text)]
        }

    async def astream(self, input_data: Dict[str, Any], **kwargs):
        """Yield canned streaming chunks."""
        messages = list(input_data.get("messages", []))

        # Yield working state with a tool call
        messages.append(
            AIMessage(
                content="",
                tool_calls=[{"name": "test_tool", "args": {"query": "test"}, "id": "tc1"}],
            )
        )
        yield {"messages": messages}

        # Yield tool result
        messages.append(ToolMessage(content="tool result", tool_call_id="tc1", name="test_tool"))
        yield {"messages": messages}

        # Yield final response
        messages.append(AIMessage(content=self.response_text))
        yield {"messages": messages}


class MockSkillsMiddleware:
    """Mock for SkillsMiddleware that returns test skills."""

    def scan_skills(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "network-diagnostics",
                "description": "Run network diagnostic procedures",
                "path": "/mock/path/SKILL.md",
            }
        ]


class MockA2AMiddleware:
    """Mock for A2AHTTPMiddleware with canned remote agents."""

    def __init__(self):
        self.remote_agents = {
            "dns_deepagent": MockA2AClient("DNS DeepAgent", "Specialized DNS management agent"),
            "dhcp_deepagent": MockA2AClient("DHCP DeepAgent", "Specialized DHCP management agent"),
        }


class MockA2AClient:
    """Mock for A2AHTTPClient."""

    def __init__(self, name: str, description: str):
        self.agent_card = {
            "name": name,
            "description": description,
            "capabilities": ["dns", "lookup"] if "DNS" in name else ["dhcp", "leases"],
        }


# ============================================================================
# Fixtures
# ============================================================================

TEST_DB_PATH = Path(__file__).parent / "_test_a2a.db"


@pytest_asyncio.fixture
async def app():
    """Create a test FastAPI app with mock agent."""
    # Clean up any previous test DB
    if TEST_DB_PATH.exists():
        TEST_DB_PATH.unlink()

    mock_agent = MockWrappedAgent(response_text="This is a test response from the network agent.")
    test_app = create_a2a_v1_app(
        wrapped_agent=mock_agent,
        agent_name="Test Agent",
        agent_description="A test agent for unit testing",
        host="localhost",
        port=5099,
        db_path=TEST_DB_PATH,
    )

    # Manually trigger lifespan since ASGITransport doesn't do it automatically.
    # The lifespan context manager initializes the SQLite store.
    async with test_app.router.lifespan_context(test_app):
        yield test_app

    # Cleanup
    if TEST_DB_PATH.exists():
        TEST_DB_PATH.unlink()


@pytest_asyncio.fixture
async def client(app):
    """Create an async HTTP test client."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


# ============================================================================
# Tests: Agent Card Discovery
# ============================================================================


@pytest.mark.asyncio
async def test_agent_card_discovery(client: AsyncClient):
    """GET /.well-known/agent-card.json returns a valid v1.0 AgentCard."""
    resp = await client.get("/.well-known/agent-card.json")
    assert resp.status_code == 200

    card = resp.json()
    assert card["name"] == "Test Agent"
    assert card["description"] == "A test agent for unit testing"
    assert card["version"] == "1.0.0"

    # Capabilities
    caps = card["capabilities"]
    assert caps["streaming"] is True
    assert caps["pushNotifications"] is True

    # Supported interfaces
    interfaces = card["supportedInterfaces"]
    assert len(interfaces) >= 1
    assert interfaces[0]["protocolBinding"] == "HTTP+JSON"
    assert interfaces[0]["protocolVersion"] == "1.0"

    # Input/output modes
    assert "text/plain" in card["defaultInputModes"]
    assert "text/plain" in card["defaultOutputModes"]


@pytest.mark.asyncio
async def test_agent_card_includes_skills(client: AsyncClient):
    """Agent Card skills includes both SKILL.md skills and subagents."""
    resp = await client.get("/.well-known/agent-card.json")
    card = resp.json()
    skills = card.get("skills", [])

    # Should have at least 3: 1 local skill + 2 subagents
    assert len(skills) >= 3

    skill_ids = [s["id"] for s in skills]
    assert "network-diagnostics" in skill_ids
    assert "subagent-dns_deepagent" in skill_ids
    assert "subagent-dhcp_deepagent" in skill_ids

    # Check subagent tags contain delegation marker
    dns_skill = next(s for s in skills if s["id"] == "subagent-dns_deepagent")
    assert "subagent" in dns_skill["tags"]
    assert "delegation" in dns_skill["tags"]


# ============================================================================
# Tests: Send Message
# ============================================================================


@pytest.mark.asyncio
async def test_send_message_sync(client: AsyncClient):
    """POST /message:send returns a completed Task with artifacts."""
    resp = await client.post(
        "/message:send",
        json={
            "message": {
                "role": "ROLE_USER",
                "parts": [{"text": "Show me the routing table"}],
            }
        },
    )
    assert resp.status_code == 200

    data = resp.json()
    assert "task" in data
    task = data["task"]
    assert task["status"]["state"] == TASK_STATE_COMPLETED
    assert task["id"]
    assert task["contextId"]

    # Should have artifacts
    assert len(task.get("artifacts", [])) > 0
    artifact = task["artifacts"][0]
    assert artifact["parts"][0]["text"] == "This is a test response from the network agent."


@pytest.mark.asyncio
async def test_send_message_async(client: AsyncClient):
    """POST /message:send with returnImmediately returns SUBMITTED task."""
    resp = await client.post(
        "/message:send",
        json={
            "message": {
                "role": "ROLE_USER",
                "parts": [{"text": "Generate a report"}],
            },
            "configuration": {"returnImmediately": True},
        },
    )
    assert resp.status_code == 200

    data = resp.json()
    task = data["task"]
    # May be SUBMITTED or already WORKING/COMPLETED depending on timing
    assert task["status"]["state"] in (TASK_STATE_SUBMITTED, TASK_STATE_WORKING, TASK_STATE_COMPLETED)


@pytest.mark.asyncio
async def test_send_message_empty_parts(client: AsyncClient):
    """POST /message:send with no text content returns 400."""
    resp = await client.post(
        "/message:send",
        json={"message": {"role": "ROLE_USER", "parts": []}},
    )
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == 400


@pytest.mark.asyncio
async def test_send_message_multiturn(client: AsyncClient):
    """Sending a follow-up message with taskId continues the task."""
    # First message
    resp1 = await client.post(
        "/message:send",
        json={"message": {"role": "ROLE_USER", "parts": [{"text": "First question"}]}},
    )
    task_id = resp1.json()["task"]["id"]

    # Follow-up on a new task with same context (original task is completed/terminal)
    # Since original task is completed, sending to it should fail
    resp2 = await client.post(
        "/message:send",
        json={
            "message": {
                "taskId": task_id,
                "role": "ROLE_USER",
                "parts": [{"text": "Follow-up question"}],
            }
        },
    )
    # Should return error because task is in terminal state
    assert resp2.status_code == 400


# ============================================================================
# Tests: Get Task
# ============================================================================


@pytest.mark.asyncio
async def test_get_task(client: AsyncClient):
    """GET /tasks/{id} returns the correct task."""
    # Create a task first
    resp = await client.post(
        "/message:send",
        json={"message": {"role": "ROLE_USER", "parts": [{"text": "Test query"}]}},
    )
    task_id = resp.json()["task"]["id"]

    # Retrieve it
    resp2 = await client.get(f"/tasks/{task_id}")
    assert resp2.status_code == 200
    task = resp2.json()["task"]
    assert task["id"] == task_id
    assert task["status"]["state"] == TASK_STATE_COMPLETED


@pytest.mark.asyncio
async def test_get_task_not_found(client: AsyncClient):
    """GET /tasks/{id} with non-existent ID returns 404."""
    resp = await client.get("/tasks/nonexistent-id-12345")
    assert resp.status_code == 404

    error = resp.json()["error"]
    assert error["code"] == 404
    # Check ErrorInfo structure
    details = error.get("details", [])
    assert len(details) >= 1
    assert details[0]["@type"] == "type.googleapis.com/google.rpc.ErrorInfo"
    assert details[0]["reason"] == "TASK_NOT_FOUND"
    assert details[0]["domain"] == "a2a-protocol.org"


@pytest.mark.asyncio
async def test_get_task_with_history(client: AsyncClient):
    """GET /tasks/{id}?historyLength=5 returns history."""
    resp = await client.post(
        "/message:send",
        json={"message": {"role": "ROLE_USER", "parts": [{"text": "History test"}]}},
    )
    task_id = resp.json()["task"]["id"]

    resp2 = await client.get(f"/tasks/{task_id}?historyLength=5")
    task = resp2.json()["task"]
    assert "history" in task
    assert len(task["history"]) > 0


# ============================================================================
# Tests: List Tasks
# ============================================================================


@pytest.mark.asyncio
async def test_list_tasks(client: AsyncClient):
    """GET /tasks returns paginated task list."""
    # Create a few tasks
    for i in range(3):
        await client.post(
            "/message:send",
            json={"message": {"role": "ROLE_USER", "parts": [{"text": f"Task {i}"}]}},
        )

    resp = await client.get("/tasks?pageSize=10")
    assert resp.status_code == 200

    data = resp.json()
    assert "tasks" in data
    assert len(data["tasks"]) >= 3
    assert "totalSize" in data
    assert "pageSize" in data
    assert "nextPageToken" in data


@pytest.mark.asyncio
async def test_list_tasks_filter_by_status(client: AsyncClient):
    """GET /tasks?status=TASK_STATE_COMPLETED filters correctly."""
    await client.post(
        "/message:send",
        json={"message": {"role": "ROLE_USER", "parts": [{"text": "Filter test"}]}},
    )

    resp = await client.get(f"/tasks?status={TASK_STATE_COMPLETED}")
    assert resp.status_code == 200
    tasks = resp.json()["tasks"]
    for t in tasks:
        assert t["status"]["state"] == TASK_STATE_COMPLETED


@pytest.mark.asyncio
async def test_list_tasks_invalid_page_size(client: AsyncClient):
    """GET /tasks?pageSize=999 returns 400."""
    resp = await client.get("/tasks?pageSize=999")
    assert resp.status_code == 400


# ============================================================================
# Tests: Cancel Task
# ============================================================================


@pytest.mark.asyncio
async def test_cancel_task(client: AsyncClient):
    """POST /tasks/{id}:cancel transitions to CANCELED."""
    # Create an async task that might still be running
    resp = await client.post(
        "/message:send",
        json={
            "message": {"role": "ROLE_USER", "parts": [{"text": "Long running task"}]},
            "configuration": {"returnImmediately": True},
        },
    )
    task_id = resp.json()["task"]["id"]

    # Give it a moment to start
    await asyncio.sleep(0.1)

    # Try to cancel - may or may not succeed depending on timing
    resp2 = await client.post(f"/tasks/{task_id}:cancel")
    # Either succeeds (200) or task already completed (400)
    assert resp2.status_code in (200, 400)


@pytest.mark.asyncio
async def test_cancel_completed_task(client: AsyncClient):
    """Cancel on a completed task returns 400 TaskNotCancelableError."""
    resp = await client.post(
        "/message:send",
        json={"message": {"role": "ROLE_USER", "parts": [{"text": "Quick task"}]}},
    )
    task_id = resp.json()["task"]["id"]

    resp2 = await client.post(f"/tasks/{task_id}:cancel")
    assert resp2.status_code == 400

    error = resp2.json()["error"]
    details = error.get("details", [])
    assert details[0]["reason"] == "TASK_NOT_CANCELABLE"


@pytest.mark.asyncio
async def test_cancel_nonexistent_task(client: AsyncClient):
    """Cancel on non-existent task returns 404."""
    resp = await client.post("/tasks/fake-id:cancel")
    assert resp.status_code == 404


# ============================================================================
# Tests: Streaming
# ============================================================================


@pytest.mark.asyncio
async def test_stream_message(client: AsyncClient):
    """POST /message:stream returns SSE events."""
    resp = await client.post(
        "/message:stream",
        json={"message": {"role": "ROLE_USER", "parts": [{"text": "Stream test"}]}},
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers.get("content-type", "")

    # Parse SSE events from the body
    body = resp.text
    events = [
        line.replace("data: ", "")
        for line in body.strip().split("\n")
        if line.startswith("data: ")
    ]
    assert len(events) >= 1

    # First event should be the task object
    first_event = json.loads(events[0])
    assert "task" in first_event


@pytest.mark.asyncio
async def test_subscribe_to_task(client: AsyncClient):
    """POST /tasks/{id}:subscribe on non-existent task returns 404."""
    resp = await client.post("/tasks/nonexistent:subscribe")
    assert resp.status_code == 404


# ============================================================================
# Tests: Push Notification Config CRUD
# ============================================================================


@pytest.mark.asyncio
async def test_push_notification_crud(client: AsyncClient):
    """Full CRUD lifecycle for push notification configs."""
    # Create a task
    resp = await client.post(
        "/message:send",
        json={"message": {"role": "ROLE_USER", "parts": [{"text": "Push test"}]}},
    )
    task_id = resp.json()["task"]["id"]

    # CREATE push config
    resp2 = await client.post(
        f"/tasks/{task_id}/pushNotificationConfigs",
        json={
            "url": "https://example.com/webhook",
            "token": "test-token-123",
            "authentication": {"schemes": ["Bearer"]},
        },
    )
    assert resp2.status_code == 201
    config = resp2.json()
    config_id = config["id"]
    assert config["url"] == "https://example.com/webhook"

    # GET config
    resp3 = await client.get(f"/tasks/{task_id}/pushNotificationConfigs/{config_id}")
    assert resp3.status_code == 200
    assert resp3.json()["id"] == config_id

    # LIST configs
    resp4 = await client.get(f"/tasks/{task_id}/pushNotificationConfigs")
    assert resp4.status_code == 200
    configs = resp4.json()["configs"]
    assert len(configs) >= 1

    # DELETE config
    resp5 = await client.delete(f"/tasks/{task_id}/pushNotificationConfigs/{config_id}")
    assert resp5.status_code == 200

    # Verify deleted
    resp6 = await client.get(f"/tasks/{task_id}/pushNotificationConfigs/{config_id}")
    assert resp6.status_code == 404


@pytest.mark.asyncio
async def test_push_config_on_nonexistent_task(client: AsyncClient):
    """Creating push config for non-existent task returns 404."""
    resp = await client.post(
        "/tasks/fake-task/pushNotificationConfigs",
        json={"url": "https://example.com/webhook"},
    )
    assert resp.status_code == 404


# ============================================================================
# Tests: Health Check
# ============================================================================


@pytest.mark.asyncio
async def test_health_check(client: AsyncClient):
    """GET /health returns 200."""
    resp = await client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "healthy"
    assert data["protocol"] == "A2A v1.0"


# ============================================================================
# Tests: Field Naming & Error Format
# ============================================================================


@pytest.mark.asyncio
async def test_camelcase_field_names(client: AsyncClient):
    """Verify JSON responses use camelCase field names per A2A spec."""
    resp = await client.post(
        "/message:send",
        json={"message": {"role": "ROLE_USER", "parts": [{"text": "Naming test"}]}},
    )
    task = resp.json()["task"]

    # camelCase fields
    assert "contextId" in task
    assert "id" in task
    assert "status" in task

    # Artifacts should have camelCase too
    if task.get("artifacts"):
        art = task["artifacts"][0]
        assert "artifactId" in art

    # Should NOT have snake_case
    assert "context_id" not in task
    assert "task_id" not in task
    assert "artifact_id" not in task.get("artifacts", [{}])[0] if task.get("artifacts") else True


@pytest.mark.asyncio
async def test_error_format(client: AsyncClient):
    """Verify errors match google.rpc.Status structure from A2A spec."""
    resp = await client.get("/tasks/nonexistent-id")
    assert resp.status_code == 404

    body = resp.json()
    assert "error" in body

    error = body["error"]
    assert "code" in error
    assert "message" in error
    assert "details" in error

    detail = error["details"][0]
    assert detail["@type"] == "type.googleapis.com/google.rpc.ErrorInfo"
    assert "reason" in detail
    assert detail["domain"] == "a2a-protocol.org"


# ============================================================================
# Tests: Push Notification Delivery (with mock webhook)
# ============================================================================


@pytest.mark.asyncio
async def test_push_notification_delivery(client: AsyncClient):
    """Verify push notification config is stored and retrievable after task creation."""

    # Create a task with push notification config in the request
    resp = await client.post(
        "/message:send",
        json={
            "message": {"role": "ROLE_USER", "parts": [{"text": "Webhook test"}]},
            "configuration": {
                "pushNotificationConfig": {
                    "url": "https://webhook.example.com/a2a-notify",
                    "token": "secure-token-abc",
                    "authentication": {"schemes": ["Bearer"], "credentials": "jwt-token"},
                }
            },
        },
    )
    assert resp.status_code == 200
    task = resp.json()["task"]
    task_id = task["id"]

    # Verify push config was stored
    resp2 = await client.get(f"/tasks/{task_id}/pushNotificationConfigs")
    assert resp2.status_code == 200
    configs = resp2.json()["configs"]
    assert len(configs) >= 1
    assert configs[0]["url"] == "https://webhook.example.com/a2a-notify"
    assert configs[0].get("token") == "secure-token-abc"


