import pytest

from app_intel import ask_runtime
from app_intel.ask_runtime import MissingApiKeyError, build_ask_dependencies
from app_intel.settings import load_settings


def test_missing_key_raises_with_key_file_path(tmp_path):
    settings = load_settings(env={"LOCALAPPDATA": str(tmp_path)}, project_dir=tmp_path)
    with pytest.raises(MissingApiKeyError) as exc:
        build_ask_dependencies(settings)
    assert "Gemini API key not found" in str(exc.value)
    assert str(settings.gemini_key_file) in str(exc.value)


def test_builds_searcher_and_model(tmp_path, monkeypatch):
    created = {}

    class FakeModel:
        def __init__(self, key):
            created["key"] = key

    monkeypatch.setattr(ask_runtime, "GeminiAskModel", FakeModel)
    settings = load_settings(
        env={"GEMINI_API_KEY": "k123", "LOCALAPPDATA": str(tmp_path)}, project_dir=tmp_path
    )
    searcher, model = build_ask_dependencies(settings)
    assert created["key"] == "k123"
    assert isinstance(model, FakeModel)
    assert searcher.exe


def test_groq_provider_builds_the_openai_compatible_model(tmp_path):
    from app_intel.openai_compat import OpenAICompatAskModel

    settings = load_settings(
        env={"APP_INTEL_PROVIDER": "groq", "GROQ_API_KEY": "gsk_x", "LOCALAPPDATA": str(tmp_path)},
        project_dir=tmp_path,
    )
    _searcher, model = build_ask_dependencies(settings)
    assert isinstance(model, OpenAICompatAskModel)


def test_missing_groq_key_names_the_groq_key_file(tmp_path):
    settings = load_settings(
        env={"APP_INTEL_PROVIDER": "groq", "LOCALAPPDATA": str(tmp_path)}, project_dir=tmp_path
    )
    with pytest.raises(MissingApiKeyError) as exc:
        build_ask_dependencies(settings)
    assert "Groq API key not found" in str(exc.value)
    assert str(settings.groq_key_file) in str(exc.value)
