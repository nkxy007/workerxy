"""
Unit Tests for RBAC & Multi-User System (Phase 1).
"""

import json
import pytest
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from rbac.models import AuthorizedResourceSet, current_authz
from rbac.schemas import RoleConfigModel, UserConfigModel, UsersFileModel, RolesFileModel
from rbac.repository import JSONRBACRepository, DEFAULT_ROLES_DATA, DEFAULT_USERS_DATA
from rbac.resolver import resolve_permissions, get_admin_resource_set
from rbac.discovery import discover_capabilities
from rbac.audit import log_audit_resolution
from utils.session_persistence import SessionPersistence


@pytest.fixture
def temp_rbac_dir():
    with TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        repo = JSONRBACRepository(config_dir=tmp_path)
        yield tmp_path, repo


def test_seed_initialization(temp_rbac_dir):
    tmp_path, repo = temp_rbac_dir
    assert (tmp_path / "users.json").exists()
    assert (tmp_path / "roles.json").exists()
    
    # Check default roles present
    admin_role = repo.get_role("admin")
    assert admin_role is not None
    assert "*" in admin_role.capabilities

    noc_role = repo.get_role("noc_engineer")
    assert noc_role is not None
    assert "cap_tools_lan" in noc_role.capabilities
    assert "dc-a-*" in noc_role.device_scopes


def test_permission_resolution_admin(temp_rbac_dir):
    tmp_path, repo = temp_rbac_dir
    # Resolve permissions for admin set
    authz = get_admin_resource_set("custom_admin")
    assert authz.is_admin is True
    assert "*" in authz.capability_ids
    assert authz.username == "custom_admin"


def test_permission_resolution_noc_engineer(temp_rbac_dir):
    tmp_path, repo = temp_rbac_dir
    authz = resolve_permissions("xtf", repo=repo)
    assert authz.username == "xtf"
    assert authz.is_admin is False
    assert "noc_engineer" in authz.roles
    assert "lab_admin" in authz.roles
    assert "lan" in authz.allowed_tool_categories
    assert "lab" in authz.allowed_tool_categories
    assert "network_tools_server" in authz.allowed_mcp_servers
    assert "eve-ng" in authz.allowed_mcp_servers
    assert "LAN_subagent" in authz.allowed_subagents
    assert "net_lab_agent" in authz.allowed_subagents
    assert "datacentre" in authz.allowed_compiled_subagents


def test_permission_resolution_viewer_unrecognized(temp_rbac_dir):
    tmp_path, repo = temp_rbac_dir
    authz = resolve_permissions("unknown_user_123", repo=repo)
    assert authz.username == "unknown_user_123"
    assert authz.is_admin is False
    assert authz.roles == ["viewer"]
    assert "search" in authz.allowed_local_tools
    assert "clarification" in authz.allowed_local_tools
    assert len(authz.allowed_tool_categories) == 0
    assert len(authz.allowed_mcp_servers) == 0


def test_discover_capabilities():
    caps = discover_capabilities()
    assert "*" in caps
    assert "cap_tools_lan" in caps
    assert "cap_tools_datacenter" in caps
    assert "cap_tools_search" in caps
    assert "cap_mcp_network_tools_server" in caps


def test_audit_logging(temp_rbac_dir):
    tmp_path, repo = temp_rbac_dir
    authz = resolve_permissions("xtf", repo=repo)
    audit_record = log_audit_resolution(authz, event_type="TEST_EVENT")
    assert audit_record["username"] == "xtf"
    assert audit_record["event_type"] == "TEST_EVENT"
    assert audit_record["is_admin"] is False


def test_pydantic_schema_validation(temp_rbac_dir):
    tmp_path, repo = temp_rbac_dir
    # Write invalid JSON to users.json and verify graceful fail-closed behavior
    users_file = tmp_path / "users.json"
    users_file.write_text("INVALID_JSON_CORRUPTED")
    
    # Reload repo -> falls back to seed defaults safely
    repo_fallback = JSONRBACRepository(config_dir=tmp_path)
    authz = resolve_permissions("non_existent_user", repo=repo_fallback)
    # Failed closed to viewer default role
    assert authz.roles == ["viewer"]


def test_session_persistence_owner_isolation():
    with TemporaryDirectory() as tmpdir:
        sess_dir = Path(tmpdir)
        sp = SessionPersistence(base_dir=sess_dir)
        
        # Save session 1 for Alice
        sp.save_session(
            session_id="sess_alice_01",
            session_data={"messages": [{"role": "user", "content": "Hello from Alice"}]},
            metadata={"owner": "alice"}
        )
        
        # Save session 2 for Bob
        sp.save_session(
            session_id="sess_bob_01",
            session_data={"messages": [{"role": "user", "content": "Hello from Bob"}]},
            metadata={"owner": "bob"}
        )
        
        # Alice lists sessions -> should only see her session
        alice_sessions = sp.list_sessions(owner="alice", is_admin=False)
        assert len(alice_sessions) == 1
        assert alice_sessions[0]["session_id"] == "sess_alice_01"
        assert alice_sessions[0]["owner"] == "alice"
        
        # Bob lists sessions -> should only see his session
        bob_sessions = sp.list_sessions(owner="bob", is_admin=False)
        assert len(bob_sessions) == 1
        assert bob_sessions[0]["session_id"] == "sess_bob_01"
        assert bob_sessions[0]["owner"] == "bob"
        
        # Admin lists sessions -> sees both
        admin_sessions = sp.list_sessions(owner="alice", is_admin=True)
        assert len(admin_sessions) == 2

        # Voice past-session search must obey the same owner boundary.
        alice_search = sp.search_sessions("Hello", owner="alice", is_admin=False)
        assert "Hello from Alice" in alice_search
        assert "Hello from Bob" not in alice_search
        admin_search = sp.search_sessions("Hello", owner="alice", is_admin=True)
        assert "Hello from Alice" in admin_search
        assert "Hello from Bob" in admin_search


@pytest.mark.asyncio
async def test_agent_service_session_isolation():
    from services.agent_service import AgentService
    from rbac.models import AuthorizedResourceSet, current_authz
    
    with TemporaryDirectory() as tmpdir:
        sp = SessionPersistence(base_dir=Path(tmpdir))
        sp.save_session("s_alice", {"messages": []}, metadata={"owner": "alice"})
        sp.save_session("s_bob", {"messages": []}, metadata={"owner": "bob"})
        
        service = AgentService()
        service.session_persistence = sp
        
        # When context is alice
        alice_authz = AuthorizedResourceSet("alice", ["noc_engineer"], set(), [], set(), set(), set(), set(), set(), False)
        current_authz.set(alice_authz)
        alice_res = await service.list_saved_sessions(owner="alice", is_admin=False)
        assert len(alice_res) == 1
        assert alice_res[0]["owner"] == "alice"

        # When context is admin
        admin_res = await service.list_saved_sessions(is_admin=True)
        assert len(admin_res) == 2


@pytest.mark.asyncio
async def test_create_network_agent_rbac_filtering():
    from rbac.resolver import AuthorizedResourceSet
    from net_deepagent import create_network_agent

    # Restricted viewer authz
    viewer_authz = AuthorizedResourceSet(
        username="viewer_user",
        roles=["viewer"],
        capability_ids={"cap_tools_search", "cap_tools_clarification"},
        device_scopes=[],
        allowed_tool_categories=set(),
        allowed_mcp_servers=set(),
        allowed_subagents=set(),
        allowed_compiled_subagents=set(),
        allowed_local_tools={"search", "clarification"},
        is_admin=False
    )

    # Mock load_mcp_tools to return fake tools
    mock_tool_lan = MagicMock()
    mock_tool_lan.name = "network_tools_server__net_ping"
    
    mock_tool_search = MagicMock()
    mock_tool_search.name = "search_internet"

    with patch("net_deepagent.load_mcp_tools") as mock_load_mcp, \
         patch("utils.third_party_subagent_loader.load_third_party_subagents") as mock_tp, \
         patch("net_deepagent.create_deep_agent") as mock_create_deep:
        
        mock_load_mcp.return_value = [mock_tool_lan, mock_tool_search]
        mock_tp.return_value = []
        
        agent = await create_network_agent(authz=viewer_authz)
        
        assert mock_create_deep.called
        call_kwargs = mock_create_deep.call_args.kwargs
        bound_subagents = call_kwargs.get("subagents", [])

        # Subagents excluded for viewer
        assert len(bound_subagents) == 0


def test_episodic_memory_author_scoping():
    """Episodes are stored per-user and filtered by author on search."""
    from tools_helpers.episodic_memory_store import (
        EpisodicMemoryStore, EpisodeTrigger, TriggerSource, EpisodeEntity
    )

    with TemporaryDirectory() as tmpdir:
        # Open an episode as alice
        store_alice = EpisodicMemoryStore(storage_root=tmpdir, username="alice")
        trigger = EpisodeTrigger(source=TriggerSource.human, description="test")
        ep_id_alice = store_alice.open_episode(trigger=trigger, entities=[], agent_id="test-agent")

        # Open an episode as bob
        store_bob = EpisodicMemoryStore(storage_root=tmpdir, username="bob")
        ep_id_bob = store_bob.open_episode(trigger=trigger, entities=[], agent_id="test-agent")

        # alice searches — should only see her own episode
        alice_results = store_alice.search_episodes(author="alice", is_admin=False)
        alice_ids = [r["_id"] for r in alice_results]
        assert ep_id_alice in alice_ids
        assert ep_id_bob not in alice_ids

        # bob searches — should only see his own episode
        bob_results = store_bob.search_episodes(author="bob", is_admin=False)
        bob_ids = [r["_id"] for r in bob_results]
        assert ep_id_bob in bob_ids
        assert ep_id_alice not in bob_ids

        # admin search — sees all episodes
        store_admin = EpisodicMemoryStore(storage_root=tmpdir, username="admin")
        admin_results = store_admin.search_episodes(is_admin=True)
        admin_ids = [r["_id"] for r in admin_results]
        assert ep_id_alice in admin_ids
        assert ep_id_bob in admin_ids


@pytest.mark.asyncio
async def test_flight_recorder_username_attribution():
    """FlightRecorder.record() tags username and role from current_authz."""
    from monitorability.accuracy_recorder import AccuracyDB, FlightRecorder

    with TemporaryDirectory() as tmpdir:
        db = AccuracyDB(db_path=Path(tmpdir) / "test_accuracy.db")
        await db.initialise()
        recorder = FlightRecorder(db)

        # Set alice as current_authz
        alice_authz = AuthorizedResourceSet(
            "alice", ["noc_engineer"], set(), [], set(), set(), set(), set(), set(), False
        )
        current_authz.set(alice_authz)

        await recorder.record(
            session_id="sess_test_001",
            full_response="Device is up.",
            tool_names=["net_ping"],
            severity="normal",
        )

        tasks = await db.get_recent_tasks(limit=5)
        assert len(tasks) >= 1
        row = tasks[0]
        assert row.get("username") == "alice"
        assert "noc_engineer" in (row.get("role") or "")


@pytest.mark.asyncio
async def test_efficiency_recorder_username_attribution():
    """EfficiencyRecorder.record_event() tags username and role from current_authz."""
    from monitorability.efficiency_recorder import EfficiencyDB, EfficiencyRecorder

    with TemporaryDirectory() as tmpdir:
        db = EfficiencyDB(db_path=Path(tmpdir) / "test_efficiency.db")
        await db.initialise()
        recorder = EfficiencyRecorder(db)

        # Set bob as current_authz
        bob_authz = AuthorizedResourceSet(
            "bob", ["viewer"], set(), [], set(), set(), set(), set(), set(), False
        )
        current_authz.set(bob_authz)

        await recorder.record_event(
            task_id="task_bob_001",
            session_id="sess_bob_001",
            tool_call_count=2,
            duration_seconds=3.14,
            task_status="success",
        )

        metrics = await db.get_metrics()
        assert metrics["total_events"] >= 1
        # Verify row directly
        import aiosqlite
        async with aiosqlite.connect(Path(tmpdir) / "test_efficiency.db") as conn:
            conn.row_factory = aiosqlite.Row
            cursor = await conn.execute("SELECT * FROM efficiency_events ORDER BY timestamp DESC LIMIT 1")
            row = dict(await cursor.fetchone())
        assert row.get("username") == "bob"
        assert "viewer" in (row.get("role") or "")


@pytest.mark.asyncio
async def test_security_manager_rbac_pre_check():
    """SecurityManager auto-denies tool calls outside user's authz without calling ui_callback."""
    from net_deepagent_cli.security import SecurityManager

    callback_called = False

    async def mock_callback(tool_name, args):
        nonlocal callback_called
        callback_called = True
        return "allow_once"

    viewer_authz = AuthorizedResourceSet(
        "viewer_user", ["viewer"], {"cap_tools_search"}, [], set(), set(), set(), set(), {"search"}, False
    )

    sm = SecurityManager(ui_callback=mock_callback, authz=viewer_authz)

    # 1. Allowed tool -> calls callback / checks approval
    res_allowed = await sm.check_approval("search_internet", {})
    assert res_allowed is True
    assert callback_called is True

    # Reset callback flag
    callback_called = False

    # 2. Disallowed tool (e.g. net_execute_cmd) -> fails closed before callback
    res_denied = await sm.check_approval("net_execute_cmd", {})
    assert res_denied is False
    assert callback_called is False


@pytest.mark.asyncio
async def test_it_task_db_owner_isolation():
    """ITTaskDB filters tasks by owner for non-admins, admin sees all."""
    from monitorability.it_task_db import ITTaskDB, ITTaskEvaluationRecorder

    with TemporaryDirectory() as tmpdir:
        db = ITTaskDB(db_path=Path(tmpdir) / "test_it_tasks.db")
        await db.initialise()
        recorder = ITTaskEvaluationRecorder(db)

        # Record task for alice
        task_alice = await recorder.record_task(
            session_id="sess_alice",
            task_category="fault_diagnosis_and_resolution",
            objective="Fix OSPF",
            owner="alice",
        )

        # Record task for bob
        task_bob = await recorder.record_task(
            session_id="sess_bob",
            task_category="configuration_change",
            objective="Add VLAN",
            owner="bob",
        )
        task_legacy = await recorder.record_task(
            session_id="sess_legacy",
            task_category="configuration_change",
            objective="Legacy task",
            owner="",
        )

        # Alice lists tasks
        alice_pending = await db.get_pending_evaluations(owner="alice", is_admin=False)
        alice_ids = [t["task_id"] for t in alice_pending]
        assert task_alice in alice_ids
        assert task_bob not in alice_ids

        attributed_pending = await db.get_pending_evaluations(
            owner="lead", is_admin=False, include_all_attributed=True
        )
        attributed_ids = [task["task_id"] for task in attributed_pending]
        assert task_alice in attributed_ids
        assert task_bob in attributed_ids
        assert task_legacy not in attributed_ids

        # Admin lists tasks
        admin_pending = await db.get_pending_evaluations(owner="alice", is_admin=True)
        admin_ids = [t["task_id"] for t in admin_pending]
        assert task_alice in admin_ids
        assert task_bob in admin_ids


def test_skill_rbac_filtering():
    """get_network_skills filters skills according to authz capabilities."""
    from net_deepagent import get_network_skills

    # Viewer authz with no skill capabilities
    viewer_authz = AuthorizedResourceSet(
        "viewer", ["viewer"], set(), [], set(), set(), set(), set(), set(), False
    )

    skills_viewer = get_network_skills(authz=viewer_authz)
    assert len(skills_viewer) == 0

    # NOC engineer authz with cap_skill_* wildcard
    noc_authz = AuthorizedResourceSet(
        "noc", ["noc_engineer"], {"cap_skill_*"}, [], set(), set(), set(), set(), set(), False
    )

    skills_noc = get_network_skills(authz=noc_authz)
    assert len(skills_noc) > 0


def test_discover_capabilities_skills():
    """discover_capabilities includes cap_skill_* entries."""
    caps = discover_capabilities()
    skill_caps = [c for c in caps if c.startswith("cap_skill_")]
    assert len(skill_caps) > 0
