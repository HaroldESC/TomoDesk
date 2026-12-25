from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QLabel, QWidget

from src.gui.windows import setup_wizard as sw
from src.gui.windows.setup_wizard import (
    MODE_EXTERNAL,
    MODE_LATER,
    MODE_LOCAL,
    SetupWizard,
    _DownloadWorker,
    format_approx_size,
    format_size,
)


def _config():
    return {
        "llm": {
            "provider": "ollama",
            "model": "llama3.2:1b",
            "endpoint": "http://localhost:11434",
            "llama_cpp": {
                "model_file": "model.gguf",
                "model_path": "data/models/model.gguf",
            },
        },
        "ui": {"theme": "light"},
        "setup": {"completed": False},
    }


@pytest.fixture(autouse=True)
def local_engine(mocker):
    """Mantiene el motor local disponible por defecto."""
    patch = mocker.patch(
        "src.gui.windows.setup_wizard.is_llama_cpp_available",
        return_value=True,
    )

    def _set(available: bool):
        patch.return_value = available
        return patch

    return _set


@pytest.fixture
def model_path(tmp_path, monkeypatch):
    dest = tmp_path / "model.gguf"
    dest.write_bytes(b"GGUFdata")
    monkeypatch.setattr(
        "src.llm.download.model_path_from_config", lambda config: dest
    )
    return dest


class TestFormatSize:
    def test_bytes(self):
        assert format_size(512) == "512 B"

    def test_gigabytes(self):
        assert format_size(int(3.8 * 1024 ** 3)) == "3.8 GB"

    def test_unknown(self):
        assert format_size(-1) == ""
        assert format_size(None) == ""

    def test_approx_megabytes_have_no_decimal(self):
        assert format_approx_size(800 * 1024 * 1024) == "800 MB"

    def test_approx_small_sizes(self):
        assert format_approx_size(None) == ""
        assert format_approx_size(512) == "512 B"
        assert format_approx_size(2 * 1024) == "2 KB"
        assert format_approx_size(int(1.5 * 1024 ** 3)) == "1.5 GB"


class TestTranslateHelper:
    def test_forwards_kwargs_to_i18n(self, qapp, mocker):
        i18n = mocker.MagicMock()
        i18n.t.return_value = "Approximate size: 3 GB"
        wizard = SetupWizard(_config(), i18n=i18n)
        try:
            text = wizard._t("setup.local_size", "fallback", size="3 GB")
            assert text == "Approximate size: 3 GB"
            i18n.t.assert_any_call("setup.local_size", size="3 GB")
        finally:
            wizard.close()

    def test_formats_fallback_when_key_missing(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            text = wizard._t(
                "setup.local_size", "Approximate size: {size}", size="3 GB"
            )
            assert text == "Approximate size: 3 GB"
        finally:
            wizard.close()


class TestSingleScreen:
    def test_is_dialog(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            assert isinstance(wizard, QDialog)
        finally:
            wizard.close()

    def test_starts_on_local_panel_by_default(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            assert wizard.selected_mode() == MODE_LOCAL
            assert wizard._stack.currentIndex() == sw._PANEL_LOCAL
            assert not hasattr(wizard, "_back_btn")
        finally:
            wizard.close()

    def test_switching_to_external_shows_inline_form(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            wizard._external_radio.click()
            assert wizard.selected_mode() == MODE_EXTERNAL
            assert wizard._stack.currentIndex() == sw._PANEL_EXTERNAL
        finally:
            wizard.close()

    def test_switching_to_later_shows_later_panel(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            wizard._later_radio.click()
            assert wizard.selected_mode() == MODE_LATER
            assert wizard._stack.currentIndex() == sw._PANEL_LATER
        finally:
            wizard.close()

    def test_external_form_reuses_provider_widget(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            providers = [
                wizard.provider_widget.provider_combo.itemData(i)
                for i in range(wizard.provider_widget.provider_combo.count())
            ]
            assert providers == ["ollama", "openai_compatible"]
        finally:
            wizard.close()

    def test_one_step_body_present(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            texts = [label.text() for label in wizard.findChildren(QLabel)]
            assert (
                "Choose how to use AI in TomoDesk. You can change this anytime "
                "in Settings."
            ) in texts
            assert wizard._next_btn.text() == "Download and start"
        finally:
            wizard.close()

    def test_external_mode_defaults_to_openai_compatible(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            wizard._external_radio.click()
            assert wizard.provider_widget.current_provider() == "openai_compatible"
        finally:
            wizard.close()

    def test_mode_cards_are_clickable_and_track_selection(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            assert wizard._local_card.property("selected") is True
            assert wizard._external_card.property("selected") is False
            QTest.mouseClick(wizard._external_card, Qt.LeftButton)
            assert wizard.selected_mode() == MODE_EXTERNAL
            assert wizard._external_card.property("selected") is True
            assert wizard._local_card.property("selected") is False
            assert wizard._stack.currentIndex() == sw._PANEL_EXTERNAL
        finally:
            wizard.close()

    def test_local_card_has_recommended_badge(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            badges = [
                label for label in wizard.findChildren(QLabel)
                if label.objectName() == "setupBadge"
            ]
            assert [badge.text() for badge in badges] == ["Recommended"]
        finally:
            wizard.close()

    def test_local_summary_and_license_link(self, qapp, mock_i18n, mocker):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            assert wizard._model_label.text() == "Llama 3.2 1B · approx. 800 MB"
            assert "https://llama.com/license/" in wizard._license_label.text()
            assert "View license" in wizard._license_label.text()
            assert wizard._license_label.openExternalLinks() is False
            open_url = mocker.patch.object(sw.QDesktopServices, "openUrl")
            wizard._license_label.linkActivated.emit(
                "https://llama.com/license/"
            )
            open_url.assert_called_once()
            assert open_url.call_args.args[0].toString() == (
                "https://llama.com/license/"
            )
        finally:
            wizard.close()

    def test_external_advanced_options_are_collapsed_by_default(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            pw = wizard.provider_widget
            assert pw._advanced_toggle is not None
            assert pw._advanced_container.isHidden() is True
            assert pw._advanced_toggle.arrowType() == Qt.RightArrow
            assert pw._timeout_row.isHidden() is False
            assert pw._ollama_ctx_row.isHidden() is True
            pw._advanced_toggle.click()
            assert pw._advanced_container.isHidden() is False
            assert pw._advanced_toggle.arrowType() == Qt.DownArrow
        finally:
            wizard.close()


class TestDialogStyle:
    def test_missing_ui_config_uses_light_theme(self, qapp, mock_i18n, mocker):
        config = _config()
        config.pop("ui")
        spy = mocker.patch.object(sw, "get_style_set", wraps=sw.get_style_set)
        wizard = SetupWizard(config, i18n=mock_i18n)
        try:
            assert spy.call_args[0][0] == "light"
            assert wizard.styleSheet() == (
                sw.get_style_set("light")["dialog"]
                + "\n"
                + sw.setup_card_qss("light")
            )
        finally:
            wizard.close()

    def test_configured_theme_is_respected(self, qapp, mock_i18n, mocker):
        config = _config()
        config["ui"]["theme"] = "dark"
        spy = mocker.patch.object(sw, "get_style_set", wraps=sw.get_style_set)
        wizard = SetupWizard(config, i18n=mock_i18n)
        try:
            assert spy.call_args[0][0] == "dark"
        finally:
            wizard.close()


class TestButtonStyles:
    def test_primary_actions_have_no_object_name(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            assert wizard._next_btn.objectName() == ""
            assert wizard._download_btn is wizard._next_btn
        finally:
            wizard.close()

    def test_secondary_actions_keep_object_name(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            assert wizard._cancel_btn.objectName() == "secondary"
        finally:
            wizard.close()


class TestCentering:
    def test_centers_over_parent(self, qapp, mock_i18n):
        parent = QWidget()
        parent.setGeometry(240, 180, 900, 700)
        wizard = SetupWizard(_config(), i18n=mock_i18n, parent=parent)
        parent.show()
        try:
            wizard.show()
            qapp.processEvents()
            p = parent.geometry()
            assert wizard.pos().x() == p.x() + (p.width() - wizard.width()) // 2
            assert wizard.pos().y() == p.y() + (p.height() - wizard.height()) // 2
        finally:
            wizard.close()
            parent.close()


class TestCancel:
    def test_cancel_without_download_closes(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            wizard.show()
            wizard._cancel_btn.click()
            qapp.processEvents()
            assert wizard.result() == QDialog.Rejected
            assert wizard.isVisible() is False
        finally:
            wizard.close()

    def test_cancel_during_download_closes_and_cancels(self, qapp, mock_i18n):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        from unittest.mock import MagicMock

        worker = MagicMock()
        worker.isRunning.return_value = True
        wizard._download_worker = worker
        try:
            wizard.show()
            wizard._on_cancel()
            qapp.processEvents()
            worker.request_cancel.assert_called()
            assert wizard._cancel_btn.isEnabled() is False
            assert wizard._download_btn.isEnabled() is False
            assert wizard._status_label.text() == "Cancelling..."
            assert wizard.result() == QDialog.Rejected
            assert wizard.isVisible() is False
            assert wizard._alive is False
            assert worker in sw._ORPHAN_WORKERS
        finally:
            sw._ORPHAN_WORKERS.discard(worker)
            wizard.close()

    def test_cancel_during_download_calls_reject_once(self, qapp, mock_i18n, mocker):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        worker = mocker.MagicMock()
        worker.isRunning.return_value = True
        wizard._download_worker = worker
        reject = mocker.patch.object(wizard, "reject")
        try:
            wizard._on_cancel()
            reject.assert_called_once()
        finally:
            sw._ORPHAN_WORKERS.discard(worker)
            wizard.close()

    def test_cancelling_text_comes_from_i18n(self, qapp, mocker):
        i18n = mocker.MagicMock()
        i18n.t.side_effect = lambda key, **kw: (
            "Cancelando..." if key == "setup.cancelling" else key
        )
        wizard = SetupWizard(_config(), i18n=i18n)
        worker = mocker.MagicMock()
        worker.isRunning.return_value = True
        wizard._download_worker = worker
        try:
            wizard._on_cancel()
            assert wizard._status_label.text() == "Cancelando..."
            i18n.t.assert_any_call("setup.cancelling")
        finally:
            sw._ORPHAN_WORKERS.discard(worker)
            wizard.close()


class TestApply:
    def test_finish_local_applies_provider_without_restart(
        self, qapp, mock_i18n, model_path, mocker
    ):
        mocker.patch.object(sw, "save_config")
        config = _config()
        wizard = SetupWizard(config, i18n=mock_i18n)
        try:
            wizard._on_next()
            assert config["llm"]["provider"] == "llama_cpp"
            assert config["setup"]["completed"] is True
            assert wizard.requires_restart() is False
            assert wizard.result() == QDialog.Accepted
        finally:
            wizard.close()

    def test_finish_external_applies_provider_and_key(
        self, qapp, mock_i18n, mocker
    ):
        creds = mocker.patch.object(sw, "CredentialManager")
        mocker.patch.object(sw, "save_config")
        config = _config()
        wizard = SetupWizard(config, i18n=mock_i18n)
        try:
            wizard._external_radio.click()
            wizard.provider_widget.set_provider("openai_compatible")
            wizard._endpoint_edit.setText("https://api.openai.com/v1")
            wizard._model_edit.setText("gpt-4o-mini")
            wizard._api_key_edit.setText("sk-test")
            wizard._on_next()
            assert config["llm"]["provider"] == "openai_compatible"
            assert config["llm"]["endpoint"] == "https://api.openai.com/v1"
            assert config["llm"]["model"] == "gpt-4o-mini"
            assert config["setup"]["completed"] is True
            creds.return_value.set_secret.assert_called_once_with(
                "llm_api_key", "sk-test"
            )
            assert wizard.result() == QDialog.Accepted
            assert wizard.requires_restart() is False
        finally:
            wizard.close()

    def test_finish_external_ollama_is_supported(self, qapp, mock_i18n, mocker):
        mocker.patch.object(sw, "save_config")
        config = _config()
        wizard = SetupWizard(config, i18n=mock_i18n)
        try:
            wizard._external_radio.click()
            wizard.provider_widget.set_provider("ollama")
            wizard._endpoint_edit.setText("http://localhost:11434")
            wizard._model_edit.setText("llama3.2:3b")
            wizard._on_next()
            assert config["llm"]["provider"] == "ollama"
            assert config["llm"]["model"] == "llama3.2:3b"
            assert wizard.result() == QDialog.Accepted
        finally:
            wizard.close()

    def test_invalid_external_endpoint_blocks(self, qapp, mock_i18n, mocker):
        mocker.patch.object(sw, "save_config")
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            wizard._external_radio.click()
            wizard.provider_widget.set_provider("openai_compatible")
            wizard._endpoint_edit.setText("not-a-url")
            wizard._model_edit.setText("gpt-4o-mini")
            wizard._on_next()
            assert wizard.result() != QDialog.Accepted
            assert wizard._external_error != ""
        finally:
            wizard.close()

    def test_finish_later_keeps_provider(self, qapp, mock_i18n, mocker):
        mocker.patch.object(sw, "save_config")
        config = _config()
        wizard = SetupWizard(config, i18n=mock_i18n)
        try:
            wizard._later_radio.click()
            wizard._on_next()
            assert config["llm"]["provider"] == "ollama"
            assert config["setup"]["completed"] is True
            assert wizard.requires_restart() is False
        finally:
            wizard.close()

    def test_hot_swap_is_used_when_runtime_is_provided(
        self, qapp, mock_i18n, model_path, mocker
    ):
        mocker.patch.object(sw, "save_config")
        runtime = mocker.MagicMock()
        config = _config()
        wizard = SetupWizard(config, i18n=mock_i18n, provider_runtime=runtime)
        try:
            wizard._on_next()
            runtime.swap.assert_called_once()
            assert runtime.swap.call_args.args[0]["llm"]["provider"] == "llama_cpp"
            assert wizard.result() == QDialog.Accepted
        finally:
            wizard.close()

    def test_hot_swap_failure_keeps_wizard_open_and_restores_config(
        self, qapp, mock_i18n, model_path, mocker
    ):
        save = mocker.patch.object(sw, "save_config")
        runtime = mocker.MagicMock()
        runtime.swap.side_effect = RuntimeError("boom")
        config = _config()
        wizard = SetupWizard(config, i18n=mock_i18n, provider_runtime=runtime)
        try:
            wizard._on_next()
            assert wizard.result() != QDialog.Accepted
            assert config["llm"]["provider"] == "ollama"
            assert save.called
            assert "Could not start" in wizard._status_label.text()
        finally:
            wizard.close()


class TestLocalEngineAvailability:
    def test_absent_disables_local_and_defaults_to_external_openai(
        self, qapp, mock_i18n, local_engine
    ):
        local_engine(False)
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            assert wizard._local_radio.isEnabled() is False
            assert wizard._local_radio.isChecked() is False
            assert wizard._external_radio.isChecked() is True
            assert wizard.selected_mode() == MODE_EXTERNAL
            assert wizard.provider_widget.current_provider() == "openai_compatible"
            assert wizard._local_note is not None
            assert "does not include" in wizard._local_note.text()
            assert wizard._local_note.isHidden() is False
            assert wizard._local_note.wordWrap() is True
        finally:
            wizard.close()

    def test_absent_apply_never_sets_llama_cpp(
        self, qapp, mock_i18n, local_engine, model_path, mocker
    ):
        mocker.patch.object(sw, "save_config")
        local_engine(False)
        config = _config()
        wizard = SetupWizard(config, i18n=mock_i18n)
        try:
            wizard._local_radio.setChecked(True)
            wizard.apply_to_config()
            assert config["llm"]["provider"] != "llama_cpp"
            assert config["llm"]["provider"] == "ollama"
            assert config["setup"]["completed"] is True
            assert wizard.requires_restart() is False
        finally:
            wizard.close()

    def test_present_keeps_local_selected(self, qapp, mock_i18n, local_engine):
        local_engine(True)
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            assert wizard._local_radio.isEnabled() is True
            assert wizard._local_radio.isChecked() is True
            assert wizard.selected_mode() == MODE_LOCAL
            assert wizard._local_note is None
        finally:
            wizard.close()


class TestDownload:
    def test_existing_model_marks_ready_without_starting_worker(
        self, qapp, mock_i18n, model_path
    ):
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            wizard._start_download()
            assert wizard._local_ready is True
            assert wizard._download_worker is None
            assert wizard._download_btn.isEnabled() is True
            assert wizard._next_btn.text() == "Use local AI"
        finally:
            wizard.close()

    def test_one_click_download_finishes_without_restart(
        self, qapp, mock_i18n, tmp_path, mocker
    ):
        dest = tmp_path / "missing.gguf"
        mocker.patch(
            "src.llm.download.model_path_from_config", return_value=dest
        )
        mocker.patch.object(sw, "save_config")
        mocker.patch.object(sw._DownloadWorker, "start")
        config = _config()
        wizard = SetupWizard(config, i18n=mock_i18n)
        try:
            wizard._on_next()
            worker = wizard._download_worker
            assert worker is not None
            assert wizard._next_btn.isEnabled() is False
            assert wizard._progress.isHidden() is False
            worker.done.emit(str(dest))
            assert config["llm"]["provider"] == "llama_cpp"
            assert config["setup"]["completed"] is True
            assert wizard.result() == QDialog.Accepted
        finally:
            wizard.close()

    def test_invalid_existing_file_is_rejected(self, qapp, mock_i18n, tmp_path, monkeypatch):
        dest = tmp_path / "bad.gguf"
        dest.write_bytes(b"not-a-model")
        monkeypatch.setattr(
            "src.llm.download.model_path_from_config", lambda config: dest
        )
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            wizard._start_download()
            assert wizard._local_ready is False
            assert wizard._status_label.text() != ""
        finally:
            wizard.close()

    def test_download_error_reenables_action(self, qapp, mock_i18n, tmp_path, mocker):
        dest = tmp_path / "missing.gguf"
        mocker.patch(
            "src.llm.download.model_path_from_config", return_value=dest
        )
        mocker.patch.object(sw._DownloadWorker, "start")
        wizard = SetupWizard(_config(), i18n=mock_i18n)
        try:
            wizard._start_download()
            wizard._on_download_error("network down")
            assert wizard._next_btn.isEnabled() is True
            assert "Download failed" in wizard._status_label.text()
        finally:
            wizard.close()

    def test_worker_emits_done(self, qapp, mocker):
        dest = Path("C:/x/model.gguf")
        mocker.patch("src.llm.download.download_model", return_value=dest)
        results = []
        worker = _DownloadWorker({})
        worker.done.connect(lambda d: results.append(d))
        worker.run()
        assert results == [str(dest)]

    def test_worker_emits_cancelled(self, qapp, mocker):
        from src.llm import download as dl

        def _boom(config, progress=None, should_cancel=None):
            raise dl.DownloadCancelled()

        mocker.patch.object(dl, "download_model", side_effect=_boom)
        errors = []
        worker = _DownloadWorker({})
        worker.error.connect(lambda e: errors.append(e))
        worker.run()
        assert errors == ["cancelled"]

    def test_worker_emits_error(self, qapp, mocker):
        mocker.patch(
            "src.llm.download.download_model",
            side_effect=RuntimeError("network down"),
        )
        errors = []
        worker = _DownloadWorker({})
        worker.error.connect(lambda e: errors.append(e))
        worker.run()
        assert errors == ["network down"]
