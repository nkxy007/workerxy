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
