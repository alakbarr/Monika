from unittest.mock import patch

from monika.core.config.settings import load_all_config


@patch("monika.core.config.settings.load_settings")
def test_load_all_config_adds_llm_default(mock_load_settings):
    mock_load_settings.return_value = {"trading": {}}

    settings = load_all_config()

    assert "llm" in settings
    assert settings["llm"]["discovery"]["enabled"] is True
    assert settings["llm"]["task_roles"] == {}


@patch("monika.core.config.settings.load_settings")
def test_load_all_config_preserves_llm(mock_load_settings):
    mock_load_settings.return_value = {
        "llm": {"discovery": {"enabled": False}, "task_roles": {"chat_fast": {"primary": "gemini-3.5-flash-lite"}}}
    }

    settings = load_all_config()

    assert "llm" in settings
    assert settings["llm"]["discovery"]["enabled"] is False
    assert settings["llm"]["task_roles"]["chat_fast"]["primary"] == "gemini-3.5-flash-lite"
