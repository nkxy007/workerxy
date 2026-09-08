from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_fgs_campaign_page_uses_owner_scope_and_bounds_page():
    from services.agent_service import AgentService

    authz = MagicMock()
    authz.username = "alice"
    authz.is_admin = False
    authz.capability_ids = {"cap_fgs_results_viewer"}
    database = AsyncMock()
    database.get_campaign_history.return_value = [{"run_id": "run-1", "owner": "alice"}]
    with patch("evaluator.fgs_db.get_fgs_db", new=AsyncMock(return_value=database)):
        result = await object.__new__(AgentService).fgs_list_campaigns(
            authz, limit=500, offset=-2
        )

    assert result["scope"] == "owner"
    database.get_campaign_history.assert_awaited_once_with(
        owner="alice", is_admin=False, include_all_attributed=False,
        limit=101, offset=0,
    )


@pytest.mark.asyncio
async def test_fgs_all_results_capability_excludes_unattributed_by_contract():
    from services.agent_service import AgentService

    authz = MagicMock()
    authz.username = "lead"
    authz.is_admin = False
    authz.capability_ids = {"cap_fgs_results_viewer_all"}
    database = AsyncMock()
    database.get_campaign_history.return_value = []
    with patch("evaluator.fgs_db.get_fgs_db", new=AsyncMock(return_value=database)):
        result = await object.__new__(AgentService).fgs_list_campaigns(authz)

    assert result["scope"] == "all_attributed"
    assert database.get_campaign_history.await_args.kwargs["include_all_attributed"] is True


@pytest.mark.asyncio
async def test_fgs_results_are_denied_without_view_capability():
    from services.agent_service import AgentService

    authz = MagicMock()
    authz.username = "operator"
    authz.is_admin = False
    authz.capability_ids = {"cap_tools_search"}
    with pytest.raises(PermissionError, match="cap_fgs_results_viewer"):
        await object.__new__(AgentService).fgs_list_campaigns(authz)


@pytest.mark.asyncio
async def test_fgs_preparation_requires_creator_and_returns_persisted_proposal():
    from services.agent_service import AgentService

    authz = MagicMock()
    authz.username = "alice"
    authz.is_admin = False
    authz.capability_ids = {"cap_fgs_campaign_creator"}
    scenario = MagicMock()
    scenario.scenario_id = "scenario-1"
    scenario.to_dict.return_value = {
        "scenario_id": "scenario-1", "device": "R1",
        "injection_intent": "Change OSPF area",
    }
    runner = MagicMock()
    runner.prepare_campaign = AsyncMock(return_value=scenario)
    with (
        patch("evaluator.orchestrator.campaign_runner.CampaignRunner", return_value=runner),
        patch.object(AgentService, "get_llm_for_model", return_value=MagicMock()),
    ):
        result = await object.__new__(AgentService).fgs_prepare_campaign(
            "campaign-1", authz, lab_path="/Lab.unl", model_key="model-a"
        )
    assert result["scenario_id"] == "scenario-1"
    runner.prepare_campaign.assert_awaited_once_with(
        "campaign-1", lab_path="/Lab.unl", fault_hint=None,
        additional_context=None,
    )


@pytest.mark.asyncio
async def test_fgs_execution_requires_approver_and_forwards_scoped_context():
    from services.agent_service import AgentService

    authz = MagicMock()
    authz.username = "alice"
    authz.is_admin = False
    authz.capability_ids = {"cap_fgs_injection_approver"}
    result = MagicMock(
        campaign_id="campaign-1", scenario_id="scenario-1", run_id="run-1",
        eval_id="eval-1", overall_score=0.9, grade="A", verdict="success",
        rollback_succeeded=True, rollback_transcript="restored",
    )
    runner = MagicMock()
    runner.execute_prepared_campaign = AsyncMock(return_value=result)
    service = object.__new__(AgentService)
    with (
        patch("evaluator.orchestrator.campaign_runner.CampaignRunner", return_value=runner),
        patch.object(AgentService, "get_llm_for_model", return_value=MagicMock()),
    ):
        value = await service.fgs_execute_prepared_campaign(
            "campaign-1", "scenario-1", authz,
            session_id="session-a", campaign_owner="alice", model_key="model-a",
        )
    assert value["rollback_succeeded"] is True
    runner.execute_prepared_campaign.assert_awaited_once_with(
        "campaign-1", "scenario-1", agent_service=service,
            session_id="session-a", authz=authz, campaign_owner="alice", additional_context=None,
            auto_rollback=True, model_key="model-a", pause_after_injection=False,
            resume_after_injection=False,
        )

    authz.capability_ids = {"cap_fgs_campaign_creator"}
    with pytest.raises(PermissionError, match="cap_fgs_injection_approver"):
        await service.fgs_execute_prepared_campaign(
            "campaign-1", "scenario-1", authz,
            session_id="session-a", campaign_owner="alice", model_key="model-a",
        )


@pytest.mark.asyncio
async def test_fgs_recovery_requires_dedicated_capability_and_owner_scope():
    from services.agent_service import AgentService

    authz = MagicMock()
    authz.username = "alice"
    authz.is_admin = False
    authz.capability_ids = {"cap_fgs_recovery_operator"}
    runner = MagicMock()
    runner.rollback_prepared_campaign = AsyncMock(return_value={
        "rollback_succeeded": True, "rollback_transcript": "restored"
    })
    service = object.__new__(AgentService)
    with (
        patch("evaluator.orchestrator.campaign_runner.CampaignRunner", return_value=runner),
        patch.object(AgentService, "get_llm_for_model", return_value=MagicMock()),
    ):
        result = await service.fgs_rollback_prepared_campaign(
            "campaign-1", "scenario-1", authz,
            campaign_owner="alice", model_key="model-a",
        )
    assert result["rollback_succeeded"] is True
    runner.rollback_prepared_campaign.assert_awaited_once_with(
        "campaign-1", "scenario-1", agent_service=service, authz=authz,
        model_key="model-a",
    )
    with pytest.raises(PermissionError, match="owner scope"):
        await service.fgs_rollback_prepared_campaign(
            "campaign-1", "scenario-1", authz,
            campaign_owner="bob", model_key="model-a",
        )


@pytest.mark.asyncio
async def test_fgs_lab_action_uses_only_net_lab_agent_and_requires_tool_evidence():
    from services.agent_service import AgentService

    calls = []

    async def fake_stream_response(*args, **kwargs):
        calls.append((args, kwargs))
        yield {"type": "tool", "content": "console verified", "metadata": {"tool_name": "task"}}
        yield {"type": "model", "content": "```json\n{\"success\":true,\"commands\":[\"shutdown\"],\"reason\":\"verified\"}\n```", "metadata": {}}

    service = object.__new__(AgentService)
    service.stream_response = fake_stream_response
    authz = MagicMock()
    authz.is_admin = False
    authz.allowed_subagents = {"net_lab_agent"}
    authz.allowed_tool_categories = {"lab"}
    authz.allowed_mcp_servers = {"eve-ng"}
    scenario = MagicMock(
        scenario_id="scenario-1", lab_path="/Lab.unl", device="R1",
        injection_intent="Shut Gi0/0", rollback_intent="Restore Gi0/0",
        injection_commands=[],
    )

    result = await service.fgs_run_lab_agent(
        campaign_id="campaign-1", scenario=scenario, authz=authz,
        action="inject", model_key="model-a",
    )

    assert result["success"] is True
    assert result["commands"] == ["shutdown"]
    assert calls[0][1]["enabled_subagents"] == {"net_lab_agent"}
    assert calls[0][1]["router_enabled"] is False
    assert calls[0][1]["mcp_server_config"] == []
    assert [tool.name for tool in calls[0][1]["extra_lab_tools"]] == [
        "eveng_server_status",
        "eveng_describe_lab",
        "eveng_list_nodes",
        "eveng_send_commands",
    ]


@pytest.mark.asyncio
async def test_fgs_rollback_accepts_verified_delegated_task_report_without_top_level_json():
    from services.agent_service import AgentService

    async def fake_stream_response(*args, **kwargs):
        yield {"type": "tool", "content": "R1# no shutdown\nLoopback1 up up", "metadata": {"tool_name": "eveng_send_commands"}}
        yield {
            "type": "tool",
            "content": """Report: approved rollback completed
Exact commands issued:
- configure terminal
- interface Loopback1
- no shutdown
- end

Verification outputs:
Loopback1 is up up and the running configuration no longer contains shutdown.
""",
            "metadata": {"tool_name": "task"},
        }

    service = object.__new__(AgentService)
    service.stream_response = fake_stream_response
    authz = MagicMock(is_admin=True)
    scenario = MagicMock(
        scenario_id="scenario-1", lab_path="/Lab.unl", device="R1",
        injection_intent="Shut Loopback1", rollback_intent="Restore Loopback1",
        injection_commands=["shutdown"],
    )

    result = await service.fgs_run_lab_agent(
        campaign_id="campaign-1", scenario=scenario, authz=authz,
        action="rollback", model_key="model-a",
    )

    assert result["success"] is True
    assert result["commands"] == ["configure terminal", "interface Loopback1", "no shutdown", "end"]
