"""
tests/test_routing_history.py

Tests for RoutingHistory: record, query escalation rate, penalty thresholds.
"""
import pytest
import tempfile
from pathlib import Path
from unittest.mock import patch


@pytest.fixture
def fresh_history(tmp_path):
    """Return a fresh RoutingHistory backed by a temp SQLite DB."""
    from utils.routing_history import RoutingHistory
    db_path = tmp_path / "test_router_history.db"
    # Bypass singleton for isolated tests
    history = RoutingHistory(db_path=db_path)
    return history


class TestRecord:

    def test_record_and_retrieve(self, fresh_history):
        fresh_history.record(
            request_id="req-1",
            agent_name="test-agent",
            detected_domain="network",
            selected_model="gpt-5.6-terra-medium",
            selected_tier="fast",
            escalated=False,
            cost_usd=0.001,
        )
        # Should have 1 row for gpt-5.6-terra-medium / network, no escalations
        rate = fresh_history.get_escalation_rate("gpt-5.6-terra-medium", "network", min_samples=1)
        assert rate == 0.0

    def test_escalated_true_counts(self, fresh_history):
        for i in range(6):
            fresh_history.record(
                request_id=f"req-{i}",
                agent_name="test-agent",
                detected_domain="network",
                selected_model="gpt-5.6-terra-medium",
                selected_tier="fast",
                escalated=(i < 4),  # 4 escalations out of 6
                cost_usd=0.001,
            )
        rate = fresh_history.get_escalation_rate("gpt-5.6-terra-medium", "network", min_samples=5)
        assert abs(rate - 4/6) < 0.01

    def test_minimum_samples_returns_none(self, fresh_history):
        for i in range(3):
            fresh_history.record(
                request_id=f"req-{i}",
                agent_name="test-agent",
                detected_domain="network",
                selected_model="gpt-5.6-terra-medium",
                selected_tier="fast",
                escalated=True,
                cost_usd=0.001,
            )
        # Only 3 records, min_samples=5 → None
        rate = fresh_history.get_escalation_rate("gpt-5.6-terra-medium", "network", min_samples=5)
        assert rate is None

    def test_domain_isolation(self, fresh_history):
        # 6 escalations on network domain
        for i in range(6):
            fresh_history.record(
                request_id=f"net-{i}",
                agent_name="agent",
                detected_domain="network",
                selected_model="fast-model",
                selected_tier="fast",
                escalated=True,
                cost_usd=0.0,
            )
        # 6 non-escalations on coding domain
        for i in range(6):
            fresh_history.record(
                request_id=f"code-{i}",
                agent_name="agent",
                detected_domain="coding",
                selected_model="fast-model",
                selected_tier="fast",
                escalated=False,
                cost_usd=0.0,
            )
        net_rate = fresh_history.get_escalation_rate("fast-model", "network", min_samples=5)
        code_rate = fresh_history.get_escalation_rate("fast-model", "coding", min_samples=5)
        assert net_rate == 1.0
        assert code_rate == 0.0


class TestPenaltyThresholds:

    def _fill_rate(self, history, model, domain, n_total, n_escalated):
        for i in range(n_total):
            history.record(
                request_id=f"{model}-{domain}-{i}",
                agent_name="agent",
                detected_domain=domain,
                selected_model=model,
                selected_tier="fast",
                escalated=(i < n_escalated),
                cost_usd=0.0,
            )

    def test_low_escalation_rate_no_penalty(self, fresh_history):
        """Rate < 50% → no penalty in RoutingPolicyEngine."""
        self._fill_rate(fresh_history, "gpt-5.6-terra-medium", "network", 10, 3)  # 30%
        rate = fresh_history.get_escalation_rate("gpt-5.6-terra-medium", "network", min_samples=5)
        assert rate < 0.50
        # Penalty should be 0.0
        from utils.routing_policy import RoutingPolicyEngine
        engine = RoutingPolicyEngine(history_enabled=False)
        engine._history = fresh_history
        penalty = engine._history_penalty("gpt-5.6-terra-medium", "network")
        assert penalty == 0.0

    def test_medium_escalation_rate_small_penalty(self, fresh_history):
        """50% < rate ≤ 80% → 0.15 penalty."""
        self._fill_rate(fresh_history, "gpt-5.6-terra-medium", "network", 10, 7)  # 70%
        rate = fresh_history.get_escalation_rate("gpt-5.6-terra-medium", "network", min_samples=5)
        assert 0.50 < rate <= 0.80
        from utils.routing_policy import RoutingPolicyEngine
        engine = RoutingPolicyEngine(history_enabled=False)
        engine._history = fresh_history
        penalty = engine._history_penalty("gpt-5.6-terra-medium", "network")
        assert penalty == 0.15

    def test_high_escalation_rate_large_penalty(self, fresh_history):
        """Rate > 80% → 0.30 penalty."""
        self._fill_rate(fresh_history, "gpt-5.6-terra-medium", "network", 10, 9)  # 90%
        rate = fresh_history.get_escalation_rate("gpt-5.6-terra-medium", "network", min_samples=5)
        assert rate > 0.80
        from utils.routing_policy import RoutingPolicyEngine
        engine = RoutingPolicyEngine(history_enabled=False)
        engine._history = fresh_history
        penalty = engine._history_penalty("gpt-5.6-terra-medium", "network")
        assert penalty == 0.30


class TestSessionStats:

    def test_session_stats_returns_correct_aggregates(self, fresh_history):
        from datetime import datetime, timezone, timedelta
        session_start = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()

        for i in range(5):
            fresh_history.record(
                request_id=f"s-{i}",
                agent_name="agent",
                detected_domain="network",
                selected_model="gpt-5.6-terra-medium",
                selected_tier="fast",
                escalated=(i < 2),
                cost_usd=0.01,
            )

        stats = fresh_history.get_session_stats(session_start)
        assert stats["total_decisions"] == 5
        assert stats["escalations"] == 2
        assert abs(stats["cost_usd"] - 0.05) < 0.001
        assert stats["last_model"] == "gpt-5.6-terra-medium"
