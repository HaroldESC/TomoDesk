import copy
from unittest.mock import MagicMock

import pytest
from PySide6.QtWidgets import QMessageBox

from src.gui.windows import settings_dialog as sd
from src.gui.windows.settings_dialog import SettingsDialog
from src.llm.provider_specs import ProviderInfo


@pytest.fixture(autouse=True)
def no_blocking_message_box(monkeypatch):
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    monkeypatch.setattr(
        QMessageBox,
        "clickedButton",
        lambda self: MagicMock(),
    )
    monkeypatch.setattr(
        "src.gui.windows.settings_dialog.is_llama_cpp_available",
        lambda: True,
    )


def _config():
    return {
        "personality": {"name": "Tomo", "traits": "x"},
        "llm": {
            "provider": "ollama",
            "model": "llama3.2:1b",
            "endpoint": "http://localhost:11434",
            "timeout": 60,
            "temperature": 0.8,
            "llama_cpp": {
                "model_path": "data/models/model.gguf",
                "n_ctx": 4096,
            },
            "ollama": {"num_ctx": None},
        },
        "modes": {},
        "context": {"directory": "data/context_packs"},
    }


def _dialog(qapp, config, mock_i18n, runtime=None):
    return SettingsDialog(config, i18n=mock_i18n, provider_runtime=runtime)


def test_provider_controls_are_exposed_and_dynamic(qapp, mock_i18n):
    dialog = _dialog(qapp, _config(), mock_i18n)
    try:
        assert dialog.provider_widget.current_provider() == "ollama"
        dialog.provider_widget.set_provider("openai_compatible")
        assert dialog.llm_provider.currentData() == "openai_compatible"
        assert dialog.provider_widget._api_key_row.isHidden() is False
        dialog.provider_widget.set_provider("llama_cpp")
        assert dialog.provider_widget._stack.currentIndex() == 1
    finally:
        dialog.close()


def test_save_applies_provider_hot_and_updates_config(qapp, mock_i18n, monkeypatch):
    config = _config()
    info = ProviderInfo(
        kind="openai_compatible",
        model="gpt-x",
        endpoint="https://api.example.com/v1",
        temperature=0.8,
        context_length=None,
        available=None,
    )
    runtime = MagicMock()
    runtime.describe.return_value = info
    runtime.swap.return_value = info
    creds = MagicMock()
    creds.get_secret.return_value = None
    save = MagicMock()
    monkeypatch.setattr(sd, "_creds", creds)
    monkeypatch.setattr(sd, "save_config", save)
    dialog = _dialog(qapp, config, mock_i18n, runtime)
    received = []
    dialog.provider_changed.connect(received.append)
    try:
        dialog.provider_widget.set_provider("openai_compatible")
        dialog.llm_endpoint.setText("https://api.example.com/v1")
        dialog.llm_model.setText("gpt-x")
        dialog.llm_api_key.setText("sk-test")
        dialog._save_settings()

        runtime.swap.assert_called_once()
        args, kwargs = runtime.swap.call_args
        assert args[0] is config
        assert kwargs["api_key"] == "sk-test"
        assert config["llm"]["provider"] == "openai_compatible"
        assert config["llm"]["model"] == "gpt-x"
        creds.set_secret.assert_called_with("llm_api_key", "sk-test")
        assert received == [info]
        save.assert_called_once()
    finally:
        dialog.close()


def test_save_rolls_back_config_and_runtime_when_swap_fails(
    qapp, mock_i18n, monkeypatch
):
    config = _config()
    runtime = MagicMock()
    runtime.describe.return_value = ProviderInfo(
        kind="ollama", model="llama3.2:1b", endpoint="http://localhost:11434"
    )
    runtime.swap.side_effect = RuntimeError("boom")
    creds = MagicMock()
    creds.get_secret.return_value = None
    monkeypatch.setattr(sd, "_creds", creds)
    monkeypatch.setattr(sd, "save_config", MagicMock())
    monkeypatch.setattr(sd.QMessageBox, "warning", MagicMock())
    dialog = _dialog(qapp, config, mock_i18n, runtime)
    before = copy.deepcopy(config)
    try:
        dialog.provider_widget.set_provider("openai_compatible")
        dialog.llm_endpoint.setText("https://api.example.com/v1")
        dialog.llm_model.setText("gpt-x")
        dialog.llm_api_key.setText("sk-test")
        dialog._save_settings()

        assert config == before
        assert sd.QMessageBox.warning.called
        # No se persiste una configuracion rota.
        sd.save_config.assert_not_called()
    finally:
        dialog.close()


def test_save_without_llm_changes_does_not_rebuild_provider(
    qapp, mock_i18n, monkeypatch
):
    config = _config()
    runtime = MagicMock()
    info = ProviderInfo(
        kind="ollama", model="llama3.2:1b", endpoint="http://localhost:11434"
    )
    runtime.describe.return_value = info
    creds = MagicMock()
    creds.get_secret.return_value = None
    monkeypatch.setattr(sd, "_creds", creds)
    monkeypatch.setattr(sd, "save_config", MagicMock())
    dialog = _dialog(qapp, config, mock_i18n, runtime)
    try:
        dialog._save_settings()
        runtime.swap.assert_not_called()
    finally:
        dialog.close()


def test_save_applies_temperature_and_explicit_null(qapp, mock_i18n, monkeypatch):
    config = _config()
    monkeypatch.setattr(sd, "_creds", MagicMock())
    monkeypatch.setattr(sd, "save_config", MagicMock())
    dialog = _dialog(qapp, config, mock_i18n)
    try:
        dialog.provider_widget.temperature_spin.setValue(0.3)
        dialog._save_mind()
        assert config["llm"]["temperature"] == pytest.approx(0.3)
        dialog.provider_widget.temperature_auto.setChecked(True)
        dialog._save_mind()
        assert config["llm"]["temperature"] is None
    finally:
        dialog.close()
