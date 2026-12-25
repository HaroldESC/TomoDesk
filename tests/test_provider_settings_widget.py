from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from src.gui.widgets import provider_settings as ps
from src.gui.widgets.provider_settings import ProviderSettingsWidget
from src.llm.provider_specs import ProviderInfo
from src.llm.provider_validation import ProviderCheckResult


def _config(**llm):
    base = {
        "provider": "ollama",
        "model": "llama3.2:1b",
        "endpoint": "http://localhost:11434",
        "timeout": 60,
        "temperature": 0.8,
        "llama_cpp": {
            "model_path": "data/models/model.gguf",
            "n_ctx": 4096,
        },
    }
    base.update(llm)
    return {"llm": base}


@pytest.fixture
def widget(qapp, mock_i18n):
    created = []

    def _make(config=None, **kwargs):
        w = ProviderSettingsWidget(
            config or _config(),
            mock_i18n,
            llama_available=kwargs.pop("llama_available", True),
            **kwargs,
        )
        created.append(w)
        return w

    yield _make
    for w in created:
        w.shutdown()
        w.close()


class TestDynamicFields:
    def test_ollama_hides_api_key_and_shows_context(self, widget):
        w = widget()
        assert w.current_provider() == "ollama"
        assert w._stack.currentIndex() == 0
        assert w._api_key_row.isHidden() is True
        assert w._ollama_ctx_row.isHidden() is False
        assert w._endpoint_row.isHidden() is False

    def test_openai_shows_api_key_and_hides_ollama_context(self, widget):
        w = widget()
        w.set_provider("openai_compatible")
        assert w._api_key_row.isHidden() is False
        assert w._ollama_ctx_row.isHidden() is True
        assert w._stack.currentIndex() == 0

    def test_llama_shows_local_page(self, widget):
        w = widget()
        w.set_provider("llama_cpp")
        assert w._stack.currentIndex() == 1
        assert w.llama_path.isHidden() is False
        assert w.llama_ctx.isHidden() is False
        assert w.llama_download_btn.objectName() == "flat"

    def test_unavailable_llama_disables_download_and_shows_note(self, widget):
        w = widget(llama_available=False)
        assert w.llama_download_btn.isEnabled() is False
        labels = [
            label for label in w.findChildren(QLabel)
            if label.text() == "dialogs.settings.llama_cpp_unavailable"
        ]
        assert len(labels) == 1
        assert labels[0].wordWrap() is True

    def test_provider_selector_can_be_hidden(self, widget):
        w = widget(show_provider_selector=False)
        assert w._provider_row.isHidden() is True

    def test_advanced_options_visible_by_default(self, widget):
        w = widget()
        assert w._advanced_toggle is None
        assert w._advanced_container is None
        assert w._timeout_row.isHidden() is False

    def test_collapse_advanced_hides_and_toggles_rows(self, widget):
        w = widget(collapse_advanced=True)
        assert w._advanced_toggle is not None
        assert w._advanced_container.isHidden() is True
        assert w._advanced_toggle.arrowType() == Qt.RightArrow
        w._advanced_toggle.click()
        assert w._advanced_container.isHidden() is False
        assert w._advanced_toggle.arrowType() == Qt.DownArrow
        assert w._timeout_row.isHidden() is False
        w._advanced_toggle.click()
        assert w._advanced_container.isHidden() is True
        assert w._advanced_toggle.arrowType() == Qt.RightArrow


class TestDraftsAndBuild:
    def test_switching_providers_preserves_edits(self, widget):
        w = widget()
        w.endpoint_edit.setText("http://localhost:11434")
        w.model_combo.setText("llama3.2:3b")
        w.ollama_ctx_spin.setValue(8192)
        w.set_provider("openai_compatible")
        w.endpoint_edit.setText("https://api.example.com/v1")
        w.model_combo.setText("gpt-x")
        w.api_key_edit.setText("sk-test")
        w.set_provider("ollama")
        assert w.endpoint_edit.text() == "http://localhost:11434"
        assert w.model_combo.text() == "llama3.2:3b"
        assert w.ollama_ctx_spin.value() == 8192
        w.set_provider("openai_compatible")
        assert w.endpoint_edit.text() == "https://api.example.com/v1"
        assert w.model_combo.text() == "gpt-x"
        assert w.api_key_edit.text() == "sk-test"

    def test_build_llm_config_for_openai(self, widget):
        w = widget()
        w.set_provider("openai_compatible")
        w.endpoint_edit.setText("https://api.example.com/v1")
        w.model_combo.setText("gpt-x")
        w.timeout_spin.setValue(90)
        llm = w.build_llm_config({"provider": "ollama"})
        assert llm["provider"] == "openai_compatible"
        assert llm["endpoint"] == "https://api.example.com/v1"
        assert llm["model"] == "gpt-x"
        assert llm["timeout"] == 90
        assert llm["temperature"] == 0.8

    def test_build_llm_config_for_ollama_sets_num_ctx(self, widget):
        w = widget(_config(ollama={"num_ctx": 2048}))
        assert w.ollama_ctx_spin.value() == 2048
        w.ollama_ctx_spin.setValue(0)
        llm = w.build_llm_config({})
        assert llm["ollama"]["num_ctx"] is None
        w.ollama_ctx_spin.setValue(8192)
        llm = w.build_llm_config({})
        assert llm["ollama"]["num_ctx"] == 8192

    def test_build_llm_config_for_llama_keeps_curated_defaults(self, widget):
        w = widget(_config(provider="llama_cpp"))
        w.set_provider("llama_cpp")
        w.llama_ctx.setValue(2048)
        llm = w.build_llm_config({})
        assert llm["provider"] == "llama_cpp"
        assert llm["llama_cpp"]["n_ctx"] == 2048
        assert llm["llama_cpp"]["model_repo"]
        assert llm["llama_cpp"]["model_file"].endswith(".gguf")

    def test_temperature_auto_sets_explicit_null(self, widget):
        w = widget()
        assert w.temperature_spin.value() == pytest.approx(0.8)
        assert w.temperature_auto.isChecked() is False
        w.temperature_auto.setChecked(True)
        assert w.temperature_spin.isEnabled() is False
        assert w.build_llm_config({})["temperature"] is None

    def test_explicit_null_config_checks_auto(self, widget):
        w = widget(_config(temperature=None))
        assert w.temperature_auto.isChecked() is True
        assert w.temperature_spin.isEnabled() is False
        assert w.build_llm_config({})["temperature"] is None


class TestSyntaxValidation:
    def test_invalid_endpoint_and_missing_model(self, widget):
        w = widget()
        w.set_provider("openai_compatible")
        w.endpoint_edit.setText("not-a-url")
        w.model_combo.setText("gpt")
        assert w.validate_syntax() == "setup.external_invalid_endpoint"
        w.endpoint_edit.setText("https://api.example.com/v1")
        w.model_combo.setText("")
        assert w.validate_syntax() == "setup.external_missing_model"

    def test_llama_requires_existing_valid_file(self, widget, tmp_path):
        w = widget()
        w.set_provider("llama_cpp")
        w.llama_path.setText(str(tmp_path / "missing.gguf"))
        assert "providers.validation.model_missing" in w.validate_syntax()
        bad = tmp_path / "bad.gguf"
        bad.write_bytes(b"nope")
        w.llama_path.setText(str(bad))
        assert "providers.validation.invalid_gguf" in w.validate_syntax()
        good = tmp_path / "good.gguf"
        good.write_bytes(b"GGUFdata")
        w.llama_path.setText(str(good))
        assert w.validate_syntax() is None

    def test_llama_unavailable_blocks(self, widget):
        w = widget(llama_available=False)
        w.set_provider("llama_cpp")
        assert "llama_cpp_unavailable" in w.validate_syntax()


class TestCheckAndDiscovery:
    def test_validation_result_success_updates_status(self, widget):
        w = widget()
        w._on_check_result(
            ProviderCheckResult(True, "ok", models=["llama3.2:1b", "qwen"])
        )
        assert w.validation_status.text() == "providers.validation.ok"
        assert w.model_combo.findText("qwen") >= 0

    def test_validation_error_codes_are_mapped(self, widget):
        w = widget()
        w._on_check_result(ProviderCheckResult(False, "auth_failed", "401"))
        assert w.validation_status.text() == "providers.validation.auth_failed"
        w._on_check_result(ProviderCheckResult(False, "model_not_found", "x"))
        assert w.validation_status.text() == "providers.validation.model_not_found"
        w._on_check_result(
            ProviderCheckResult(None, "discovery_unsupported", "405")
        )
        assert w.validation_status.text() == (
            "providers.validation.discovery_unsupported"
        )

    def test_discovery_keeps_manual_model_and_lists_new_choices(self, widget):
        w = widget()
        w.model_combo.setText("manual-model")
        w._on_discovery_result(
            ProviderCheckResult(True, "ok", models=["a", "b"])
        )
        assert w.model_combo.text() == "manual-model"
        assert w.model_combo.findText("a") >= 0
        w.model_combo.setText("")
        w._on_discovery_result(ProviderCheckResult(True, "ok", models=["a", "b"]))
        assert w.model_combo.text() == "a"

    def test_start_validation_rejects_bad_syntax_without_worker(self, widget, mocker):
        w = widget()
        w.set_provider("openai_compatible")
        w.endpoint_edit.setText("bad")
        worker = mocker.patch.object(ps, "_CheckWorker")
        w.start_validation()
        worker.assert_not_called()
        assert w.validation_status.text() != ""

    def test_start_validation_runs_worker(self, widget, mocker):
        w = widget()
        worker_cls = mocker.patch.object(ps, "_CheckWorker")
        w.start_validation()
        worker_cls.assert_called_once()
        assert worker_cls.call_args.kwargs["parent"] is w
        worker_cls.return_value.start.assert_called_once()


class TestActiveInfo:
    def test_active_info_shows_effective_model_and_no_secrets(self, qapp):
        w = ProviderSettingsWidget(_config(), None, llama_available=True)
        try:
            info = ProviderInfo(
                kind="openai_compatible",
                model="gpt-x",
                endpoint="https://api.example.com/v1",
                temperature=0.8,
                context_length=None,
                available=True,
            )
            w.set_active_info(info)
            assert "gpt-x" in w.active_info_label.text()
            tooltip = w.active_info_label.toolTip()
            assert "https://api.example.com/v1" in tooltip
            assert "Temperature: 0.8" in tooltip
            assert "Managed by provider" in tooltip
            assert "Available" in tooltip
        finally:
            w.shutdown()
            w.close()

    def test_tooltip_marks_provider_managed_context(self, qapp):
        w = ProviderSettingsWidget(_config(), None, llama_available=True)
        try:
            info = ProviderInfo(kind="openai_compatible", model="m")
            tooltip = w.provider_tooltip(info)
            assert "Context: Managed by provider" in tooltip
            assert "Temperature: Provider default" in tooltip
        finally:
            w.shutdown()
            w.close()


class TestDownload:
    def test_existing_valid_model_selects_llama_provider(self, widget, tmp_path, monkeypatch):
        dest = tmp_path / "model.gguf"
        dest.write_bytes(b"GGUFdata")
        monkeypatch.setattr(
            ps.dl, "model_path_from_config", lambda config: dest
        )
        w = widget()
        received = []
        w.model_downloaded.connect(received.append)
        w.start_download()
        assert received == [str(dest)]
        assert w.current_provider() == "llama_cpp"
        assert w.llama_path.text() == str(dest)

    def test_download_worker_flow(self, widget, tmp_path, monkeypatch, mocker):
        dest = tmp_path / "missing.gguf"
        monkeypatch.setattr(
            ps.dl, "model_path_from_config", lambda config: dest
        )
        start = mocker.patch.object(ps.ModelDownloadWorker, "start")
        w = widget()
        w.start_download()
        start.assert_called_once()
        worker = w._download_worker
        assert worker is not None
        assert w.llama_download_btn.isEnabled() is False
        worker.done.emit(str(dest))
        assert w.llama_path.text() == str(dest)
        assert w.current_provider() == "llama_cpp"
        worker.finished.emit()
        assert w.llama_download_btn.isEnabled() is True

    def test_invalid_existing_model_emits_error(self, widget, tmp_path, monkeypatch):
        dest = tmp_path / "bad.gguf"
        dest.write_bytes(b"nope")
        monkeypatch.setattr(
            ps.dl, "model_path_from_config", lambda config: dest
        )
        w = widget()
        errors = []
        w.download_error.connect(errors.append)
        w.start_download()
        assert errors
        assert w.current_provider() == "ollama"
