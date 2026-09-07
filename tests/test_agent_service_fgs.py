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
        auto_rollback=True,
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
        "campaign-1", "scenario-1", agent_service=service
    )
    with pytest.raises(PermissionError, match="owner scope"):
        await service.fgs_rollback_prepared_campaign(
            "campaign-1", "scenario-1", authz,
            campaign_owner="bob", model_key="model-a",
        )
