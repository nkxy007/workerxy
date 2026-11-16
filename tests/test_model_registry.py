import pytest
from pathlib import Path
from unittest.mock import patch
from utils.model_registry import ModelRegistry, ModelCapabilities, ModelCost, ModelEntry


# ── Helpers ──────────────────────────────────────────────────────────────────

def _make_registry_yaml(models: dict) -> str:
    import yaml
    return yaml.dump({"models": models}, default_flow_style=False)


def _minimal_model_dict(name="test-model", tier="fast"):
    return {
        "display_name": f"Test {name}",
        "provider": "openai",
        "api_model_name": name,
        "tier": tier,
        "credential_key": "TEST_KEY",
        "context_window_tokens": 128000,
        "cost": {"input_per_1m_tokens": 1.0, "output_per_1m_tokens": 2.0},
        "capabilities": {
            "reasoning": 5, "coding": 5, "domain_knowledge": 5,
            "context_window": 5, "tool_use": 5, "structured_output": 5, "multi_step": 5,
        },
        "tags": ["fast"],
    }


@pytest.fixture(autouse=True)
def reset_registry():
    ModelRegistry.reset_instance()
    yield
    ModelRegistry.reset_instance()


# ── Original tests (preserved) ────────────────────────────────────────────────

def test_load_registry_from_yaml():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    assert registry is not None
    models = registry.get_all_models()
    assert len(models) > 0

    flash_lite = registry.get_model("gemini-3.5-flash-lite")
    assert flash_lite is not None
    assert flash_lite.tier == "fast"
    assert flash_lite.api_model_name == "gemini-3.5-flash-lite"

    carbon = registry.get_model("gemini-4-carbon")
    hydrogen = registry.get_model("gemini-4-hydrogen")
    assert carbon is not None and carbon.tier == "heavy"
    assert carbon.cost == ModelCost(4.0, 20.0)
    assert hydrogen is not None and hydrogen.tier == "medium"
    assert hydrogen.cost == ModelCost(1.5, 7.5)
    for retired in ("gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-5-pro", "o3", "o3-pro", "gemini-2.5-flash"):
        assert registry.get_model(retired) is None


def test_cerebras_qwen_38_uses_supported_test_window():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    model = registry.get_model("cerebras_qwen-3.8-27b")

    assert model is not None
    assert model.display_name == "Cerebras Qwen 3.8 27B"
    assert model.api_model_name == "qwen-3.8-27b"
    assert model.context_window_tokens == 64000
    assert registry.get_model("cerebras_qwen-3-32b") is None


def test_bundled_registry_loads_when_process_runs_outside_workerxy(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    registry = ModelRegistry.get_instance("config/model_registry.yaml")

    assert Path(registry._builtin_path).is_absolute()
    assert registry.get_model("gpt-5.4-nano") is not None
    assert registry.get_models_by_tier("heavy")


def test_registry_entry_constructs_provider_api_name_and_options():
    entry = ModelEntry(
        name="gpt-6-luna-medium",
        display_name="GPT-6 Luna Medium",
        provider="openai",
        api_model_name="gpt-6-luna",
        tier="medium",
        credential_key="OPENAI_KEY",
        capabilities=ModelCapabilities(
            reasoning=5, coding=5, domain_knowledge=5, context_window=5,
            tool_use=5, structured_output=5, multi_step=5,
        ),
        context_window_tokens=512000,
        cost=ModelCost(1.0, 3.0),
        use_responses_api=True,
        reasoning_effort="medium",
    )

    with (
        patch("utils.credentials_helper.get_credential", return_value="test-key"),
        patch("utils.llm_provider.LLMFactory.get_llm", return_value=object()) as factory,
    ):
        entry.get_llm()

    factory.assert_called_once_with(
        model_name="gpt-6-luna", api_key="test-key",
        use_responses_api=True, reasoning_effort="medium",
    )

def test_get_models_by_tier():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    fast_models = registry.get_models_by_tier("fast")
    assert len(fast_models) > 0
    assert all(m.tier == "fast" for m in fast_models)

def test_source_field_on_builtin():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    flash_lite = registry.get_model("gemini-3.5-flash-lite")
    assert flash_lite.source == "builtin"

def test_vision_capabilities_and_query():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    vision_models = registry.get_vision_models()
    assert len(vision_models) > 0
    names = [m.name for m in vision_models]
    assert "gemini-3.5-flash" in names
    assert "gemini-3.5-flash-lite" in names
    assert "gemini-4-carbon" in names
    assert "gemini-4-hydrogen" in names
    assert "deepseek-v4-flash-vision" in names
    assert "cerebras-gemini" in names
    assert "gpt-5.4" in names
    assert "claude-4.6-sonnet" in names

    assert registry.is_vision_capable("gemini-3.5-flash")
    assert registry.is_vision_capable("deepseek-v4-flash-vision")
    assert registry.is_vision_capable("cerebras-gemini")
    assert not registry.is_vision_capable("cerebras_llama-3.3-70b")


# ── Two-layer merge tests ─────────────────────────────────────────────────────

class TestTwoLayerMerge:

    def test_builtin_only_loads_when_user_absent(self, tmp_path):
        builtin = tmp_path / "builtin.yaml"
        builtin.write_text(_make_registry_yaml({"builtin-model": _minimal_model_dict("builtin-model")}))

        with patch("utils.model_registry.ModelRegistry.get_user_registry_path",
                   return_value=tmp_path / "does_not_exist.yaml"):
            reg = ModelRegistry(builtin_path=str(builtin))
            models = {m.name: m for m in reg.get_all_models()}

        assert "builtin-model" in models
        assert models["builtin-model"].source == "builtin"
        assert len(models) == 1

    def test_user_layer_overrides_builtin(self, tmp_path):
        builtin = tmp_path / "builtin.yaml"
        builtin.write_text(_make_registry_yaml({
            "shared-model": _minimal_model_dict("shared-model"),
            "builtin-only": _minimal_model_dict("builtin-only"),
        }))

        user = tmp_path / "user.yaml"
        overridden = _minimal_model_dict("shared-model", tier="heavy")
        overridden["display_name"] = "User Override"
        user.write_text(_make_registry_yaml({
            "shared-model": overridden,
            "user-only": _minimal_model_dict("user-only"),
        }))

        with patch("utils.model_registry.ModelRegistry.get_user_registry_path", return_value=user):
            reg = ModelRegistry(builtin_path=str(builtin))
            models = {m.name: m for m in reg.get_all_models()}

        assert models["shared-model"].source == "user"
        assert models["shared-model"].tier == "heavy"
        assert models["shared-model"].display_name == "User Override"
        assert models["builtin-only"].source == "builtin"
        assert models["user-only"].source == "user"
        assert len(models) == 3

    def test_empty_user_yaml_does_not_crash(self, tmp_path):
        builtin = tmp_path / "builtin.yaml"
        builtin.write_text(_make_registry_yaml({"m1": _minimal_model_dict("m1")}))
        user = tmp_path / "user.yaml"
        user.write_text("")

        with patch("utils.model_registry.ModelRegistry.get_user_registry_path", return_value=user):
            reg = ModelRegistry(builtin_path=str(builtin))
            assert len(reg.get_all_models()) == 1


# ── Add / Delete user model tests ─────────────────────────────────────────────

class TestAddDeleteUserModel:

    def test_add_user_model_writes_to_file(self, tmp_path):
        builtin = tmp_path / "builtin.yaml"
        builtin.write_text(_make_registry_yaml({"m1": _minimal_model_dict("m1")}))
        user_path = tmp_path / "user.yaml"

        with patch("utils.model_registry.ModelRegistry.get_user_registry_path", return_value=user_path):
            reg = ModelRegistry(builtin_path=str(builtin))
            reg.add_user_model("my-model", _minimal_model_dict("my-model"))

        import yaml
        data = yaml.safe_load(user_path.read_text())
        assert "my-model" in data["models"]

    def test_add_user_model_hot_reloads(self, tmp_path):
        builtin = tmp_path / "builtin.yaml"
        builtin.write_text(_make_registry_yaml({"m1": _minimal_model_dict("m1")}))
        user_path = tmp_path / "user.yaml"

        with patch("utils.model_registry.ModelRegistry.get_user_registry_path", return_value=user_path):
            reg = ModelRegistry(builtin_path=str(builtin))
            assert reg.get_model("my-model") is None
            reg.add_user_model("my-model", _minimal_model_dict("my-model"))
            entry = reg.get_model("my-model")
            assert entry is not None
            assert entry.source == "user"

    def test_delete_user_model_removes_and_reloads(self, tmp_path):
        builtin = tmp_path / "builtin.yaml"
        builtin.write_text(_make_registry_yaml({"m1": _minimal_model_dict("m1")}))
        user_path = tmp_path / "user.yaml"

        with patch("utils.model_registry.ModelRegistry.get_user_registry_path", return_value=user_path):
            reg = ModelRegistry(builtin_path=str(builtin))
            reg.add_user_model("user-model", _minimal_model_dict("user-model"))
            assert reg.get_model("user-model") is not None

            result = reg.delete_user_model("user-model")
            assert result is True
            assert reg.get_model("user-model") is None

    def test_delete_nonexistent_returns_false(self, tmp_path):
        builtin = tmp_path / "builtin.yaml"
        builtin.write_text(_make_registry_yaml({"m1": _minimal_model_dict("m1")}))
        user_path = tmp_path / "no_file.yaml"

        with patch("utils.model_registry.ModelRegistry.get_user_registry_path", return_value=user_path):
            reg = ModelRegistry(builtin_path=str(builtin))
            result = reg.delete_user_model("nonexistent")
            assert result is False
            # builtin still intact
            assert reg.get_model("m1") is not None
