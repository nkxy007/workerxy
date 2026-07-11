import pytest
from utils.model_registry import ModelRegistry, ModelCapabilities, ModelEntry

def test_load_registry_from_yaml():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    assert registry is not None
    models = registry.get_all_models()
    assert len(models) > 0
    
    mini = registry.get_model("gpt-5-mini")
    assert mini is not None
    assert mini.tier == "fast"
    assert mini.capabilities.reasoning == 5

def test_get_models_by_tier():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    fast_models = registry.get_models_by_tier("fast")
    assert len(fast_models) > 0
    assert all(m.tier == "fast" for m in fast_models)

def test_get_models_by_tag():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    cheap_models = registry.get_models_by_tag("cheap")
    assert len(cheap_models) > 0
    assert all("cheap" in m.tags for m in cheap_models)
