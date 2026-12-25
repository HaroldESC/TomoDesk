"""Widget reutilizable de configuracion de proveedores LLM.

Lo usan Ajustes y el asistente inicial. Solo escribe sobre la configuracion
cuando el llamador invoca ``build_llm_config``; los cambios de proveedor
conservan un borrador por proveedor y la validacion/descubrimiento se ejecutan
en hilos para no bloquear la interfaz.
"""

import copy
import logging

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QProgressBar, QPushButton, QSpinBox,
    QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

from src.config.config import validate_llm_endpoint
from src.config.paths import user_resolve
from src.llm import download as dl
from src.llm.provider_specs import (
    DEFAULT_TEMPERATURE,
    PROVIDER_LLAMA_CPP,
    PROVIDER_OLLAMA,
    PROVIDER_OPENAI_COMPATIBLE,
    PROVIDER_ORDER,
    build_provider_info,
    get_provider_label,
    sanitize_endpoint,
)
from src.llm.provider_validation import (
    ProviderCheckResult,
    discover_models,
    is_valid_gguf,
    validate_provider,
)

logger = logging.getLogger(__name__)

# Workers de comprobacion desparentados al cerrar: se mantienen vivos hasta
# que terminan para no destruir un QThread en ejecucion.
_PROVIDER_ORPHAN_WORKERS: set = set()


def _t(i18n, key: str, fallback: str, **kwargs) -> str:
    if i18n is not None:
        try:
            return i18n.t(key, **kwargs)
        except Exception:
            pass
    return fallback.format(**kwargs) if kwargs else fallback


def _focusable_buddy(widget: QWidget) -> QWidget | None:
    if widget is None:
        return None
    if widget.focusPolicy() != Qt.NoFocus:
        return widget
    for child in widget.findChildren(QWidget):
        if child.focusPolicy() != Qt.NoFocus:
            return child
    return None


class ModelCombo(QComboBox):
    """Combo editable con una API ``text()/setText()`` comoda para el resto."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)

    def text(self) -> str:
        return self.currentText().strip()

    def setText(self, text: str) -> None:
        self.setCurrentText(str(text or ""))

    def set_models(self, models: list[str], *, select_first: bool = False) -> None:
        current = self.text()
        self.blockSignals(True)
        try:
            self.clear()
            self.addItems(models)
            if current:
                self.setCurrentText(current)
            elif select_first and models:
                self.setCurrentIndex(0)
            else:
                self.setCurrentText("")
        finally:
            self.blockSignals(False)


class _CheckWorker(QThread):
    """Ejecuta una comprobacion de red/disco y devuelve un resultado."""

    result_ready = Signal(object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:  # pragma: no cover - red de seguridad
            logger.debug("Provider check failed", exc_info=True)
            result = ProviderCheckResult(False, "error", str(exc)[:300])
        self.result_ready.emit(result)


class ModelDownloadWorker(QThread):
    """Descarga el GGUF curado sin bloquear la UI."""

    progress = Signal(int, int)
    done = Signal(str)
    error = Signal(str)

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self._config = config
        self._cancelled = False

    def request_cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            dest = dl.download_model(
                self._config,
                progress=lambda done, total: self.progress.emit(done, total),
                should_cancel=lambda: self._cancelled,
            )
            self.done.emit(str(dest))
        except dl.DownloadCancelled:
            self.error.emit("cancelled")
        except Exception as exc:
            logger.exception("Fallo la descarga del modelo")
            self.error.emit(str(exc))


class ProviderSettingsWidget(QWidget):
    """Formulario dinamico por proveedor con validacion y descubrimiento."""

    provider_changed = Signal(str)
    model_downloaded = Signal(str)
    download_error = Signal(str)

    def __init__(
        self,
        config: dict,
        i18n=None,
        *,
        api_key: str = "",
        provider_runtime=None,
        allowed_providers=None,
        llama_available: bool | None = None,
        show_provider_selector: bool = True,
        show_temperature: bool = True,
        show_active_info: bool = True,
        show_validation: bool = True,
        collapse_advanced: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.config = config
        self.i18n = i18n
        self.provider_runtime = provider_runtime
        self._alive = True
        self._loading = False
        self._check_worker = None
        self._discover_worker = None
        self._download_worker = None
        self._last_check: ProviderCheckResult | None = None
        self._llama_available = (
            bool(llama_available)
            if llama_available is not None
            else self._detect_llama_available()
        )
        self._allowed = tuple(allowed_providers or PROVIDER_ORDER)
        self._show_active_info = show_active_info
        self._show_validation = show_validation
        self._collapse_advanced = collapse_advanced
        self._drafts: dict[str, dict] = {}
        self._discovered: dict[str, list[str]] = {}
        self._active_provider = PROVIDER_OLLAMA
        self._init_drafts(config, api_key, show_temperature)
        self._build_ui(
            show_provider_selector=show_provider_selector,
            show_temperature=show_temperature,
        )
        self._active_provider = self.current_provider()
        self._load_draft(self._active_provider)
        self._update_visibility()
        self.set_active_info(self._initial_active_info())

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _detect_llama_available() -> bool:
        try:
            from src.llm.llama_cpp import is_llama_cpp_available

            return bool(is_llama_cpp_available())
        except Exception:
            return False

    def _t(self, key: str, fallback: str, **kwargs) -> str:
        return _t(self.i18n, key, fallback, **kwargs)

    def _provider_name(self, provider_id: str) -> str:
        return self._t(
            f"providers.{provider_id}",
            get_provider_label(provider_id),
        )

    def _init_drafts(self, config: dict, api_key: str, show_temperature: bool):
        llm = config.get("llm", {}) if isinstance(config, dict) else {}
        current = llm.get("provider", PROVIDER_OLLAMA)
        if current not in self._allowed:
            current = self._allowed[0] if self._allowed else PROVIDER_OLLAMA
        llm_cpp = llm.get("llama_cpp", {}) or {}
        ollama_cfg = llm.get("ollama", {}) or {}
        timeout = llm.get("timeout", 60)
        try:
            timeout = int(timeout)
        except (TypeError, ValueError):
            timeout = 60
        self._initial_provider = current
        self._initial_temperature = llm.get("temperature", DEFAULT_TEMPERATURE)
        self._initial_temperature_auto = llm.get("temperature", DEFAULT_TEMPERATURE) is None
        default_path = llm_cpp.get("model_path") or (
            f"data/models/{dl.DEFAULT_MODEL_FILE}"
        )
        self._drafts = {
            PROVIDER_OLLAMA: {
                "endpoint": (
                    llm.get("endpoint", "http://localhost:11434")
                    if current == PROVIDER_OLLAMA
                    else "http://localhost:11434"
                ),
                "model": (
                    llm.get("model", "llama3.2:1b")
                    if current == PROVIDER_OLLAMA
                    else "llama3.2:1b"
                ),
                "timeout": timeout,
                "num_ctx": int(ollama_cfg.get("num_ctx") or 0),
            },
            PROVIDER_OPENAI_COMPATIBLE: {
                "endpoint": (
                    llm.get("endpoint", "")
                    if current == PROVIDER_OPENAI_COMPATIBLE
                    else ""
                ),
                "model": (
                    llm.get("model", "")
                    if current == PROVIDER_OPENAI_COMPATIBLE
                    else ""
                ),
                "api_key": api_key or "",
                "timeout": timeout,
            },
            PROVIDER_LLAMA_CPP: {
                "model_path": default_path,
                "n_ctx": int(llm_cpp.get("n_ctx", 4096) or 4096),
            },
        }

    def _initial_active_info(self):
        if self.provider_runtime is not None:
            try:
                return self.provider_runtime.describe()
            except Exception:
                pass
        return build_provider_info(self.config)

    # ── construccion de UI ──────────────────────────────────────────────────

    def _row(self, layout, label_key, label_fb, widget, aliases=()):
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        label = QLabel(self._t(label_key, label_fb))
        label.setMinimumWidth(130)
        row.addWidget(label, 0)
        row.addWidget(widget, 1)
        layout.addWidget(container)
        buddy = _focusable_buddy(widget)
        if buddy is not None:
            label.setBuddy(buddy)
        search = " ".join([self._t(label_key, label_fb).lower(), *[a.lower() for a in aliases]])
        container.setProperty("_row_label", search)
        widget.setProperty("_row_label", search)
        return container

    def _build_ui(self, *, show_provider_selector: bool, show_temperature: bool):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self._layout = layout

        # Selector de proveedor.
        self.provider_combo = QComboBox()
        for pid in self._allowed:
            self.provider_combo.addItem(self._provider_name(pid), pid)
        idx = self.provider_combo.findData(self._initial_provider)
        if idx >= 0:
            self.provider_combo.setCurrentIndex(idx)
        self._provider_row = self._row(
            layout,
            "dialogs.settings.provider",
            "Provider:",
            self.provider_combo,
            aliases=("provider", "proveedor"),
        )
        self._provider_row.setVisible(show_provider_selector)

        self.active_info_label = QLabel("")
        self.active_info_label.setWordWrap(True)
        self.active_info_label.setObjectName("secondary")
        self.active_info_label.setVisible(self._show_active_info)
        layout.addWidget(self.active_info_label)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._build_network_page())
        self._stack.addWidget(self._build_llama_page())
        layout.addWidget(self._stack)

        if show_temperature:
            self._temperature_row = self._build_temperature_row(layout)
        else:
            self._temperature_row = None
            self.temperature_spin = None
            self.temperature_auto = None

        if self._show_validation:
            action_row = QHBoxLayout()
            self.validate_btn = QPushButton(
                self._t("dialogs.settings.validate_provider", "Test connection")
            )
            self.validate_btn.setObjectName("flat")
            self.validate_btn.clicked.connect(self.start_validation)
            action_row.addWidget(self.validate_btn)
            self.validation_status = QLabel("")
            self.validation_status.setWordWrap(True)
            self.validation_status.setObjectName("secondary")
            action_row.addWidget(self.validation_status, 1)
            layout.addLayout(action_row)
        else:
            self.validate_btn = None
            self.validation_status = QLabel("")
            self.validation_status.setWordWrap(True)
            self.validation_status.setObjectName("secondary")

        self.provider_combo.currentIndexChanged.connect(
            self._on_provider_changed
        )

    def _build_network_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self._advanced_toggle = None
        self._advanced_container = None
        advanced_layout = None
        if self._collapse_advanced:
            self._advanced_container = QWidget()
            advanced_layout = QVBoxLayout(self._advanced_container)
            advanced_layout.setContentsMargins(0, 0, 0, 0)
            advanced_layout.setSpacing(8)
            self._advanced_container.setVisible(False)
            self._advanced_toggle = QToolButton()
            self._advanced_toggle.setObjectName("advancedToggle")
            self._advanced_toggle.setCheckable(True)
            self._advanced_toggle.setAutoRaise(True)
            self._advanced_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            self._advanced_toggle.setArrowType(Qt.RightArrow)
            self._advanced_toggle.setText(
                self._t("dialogs.settings.advanced_options", "Advanced options")
            )
            self._advanced_toggle.toggled.connect(self._on_advanced_toggled)
        advanced_target = advanced_layout if advanced_layout is not None else layout

        self.endpoint_edit = QLineEdit()
        self.endpoint_edit.setToolTip(
            self._t("dialogs.settings.tip_llm_endpoint", "Address of the AI service")
        )
        self.endpoint_edit.setPlaceholderText("http://localhost:11434")
        self._add_search_meta(self.endpoint_edit, "dialogs.settings.endpoint",
                              "Endpoint:", ("endpoint", "url", "api"))
        self._endpoint_row = self._row(
            layout,
            "dialogs.settings.endpoint",
            "Endpoint:",
            self.endpoint_edit,
            aliases=("endpoint", "url", "api"),
        )

        model_row_widget = QWidget()
        model_layout = QHBoxLayout(model_row_widget)
        model_layout.setContentsMargins(0, 0, 0, 0)
        self.model_combo = ModelCombo()
        self.model_combo.setToolTip(
            self._t("dialogs.settings.tip_llm_model", "Model identifier")
        )
        model_layout.addWidget(self.model_combo, 1)
        self.discover_btn = QPushButton(
            self._t("dialogs.settings.discover_models", "Discover")
        )
        self.discover_btn.setObjectName("flat")
        self.discover_btn.clicked.connect(self.start_discovery)
        model_layout.addWidget(self.discover_btn)
        self._model_row = self._row(
            layout,
            "dialogs.settings.model",
            "Model:",
            model_row_widget,
            aliases=("model", "modelo"),
        )

        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.api_key_edit.setToolTip(
            self._t("dialogs.settings.tip_llm_api_key", "Credential for the API")
        )
        self._api_key_row = self._row(
            layout,
            "dialogs.settings.api_key",
            "API Key:",
            self.api_key_edit,
            aliases=("api key", "token", "clave"),
        )

        self.ollama_ctx_spin = QSpinBox()
        self.ollama_ctx_spin.setRange(0, 131072)
        self.ollama_ctx_spin.setSingleStep(512)
        self.ollama_ctx_spin.setSpecialValueText(
            self._t("providers.context_auto", "Auto (provider default)")
        )
        self.ollama_ctx_spin.setToolTip(
            self._t(
                "dialogs.settings.tip_ollama_ctx",
                "Context window sent to Ollama (0 = provider default)",
            )
        )
        self._ollama_ctx_row = self._row(
            advanced_target,
            "dialogs.settings.ollama_ctx",
            "Context window:",
            self.ollama_ctx_spin,
            aliases=("num_ctx", "context", "contexto"),
        )

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(5, 300)
        self.timeout_spin.setSuffix("s")
        self.timeout_spin.setToolTip(
            self._t("dialogs.settings.tip_llm_timeout", "Request timeout")
        )
        self._timeout_row = self._row(
            advanced_target,
            "dialogs.settings.llm_timeout",
            "Timeout:",
            self.timeout_spin,
            aliases=("timeout", "segundos"),
        )
        if self._advanced_toggle is not None:
            layout.addWidget(self._advanced_toggle, 0, Qt.AlignLeft)
            layout.addWidget(self._advanced_container)
        return page

    def _on_advanced_toggled(self, checked: bool) -> None:
        if self._advanced_container is None or self._advanced_toggle is None:
            return
        self._advanced_toggle.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)
        self._advanced_container.setVisible(checked)

    def _build_llama_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        path_widget = QWidget()
        path_layout = QHBoxLayout(path_widget)
        path_layout.setContentsMargins(0, 0, 0, 0)
        self.llama_path = QLineEdit()
        self.llama_path.setToolTip(
            self._t("dialogs.settings.tip_llama_path", "GGUF file used locally")
        )
        path_layout.addWidget(self.llama_path, 1)
        self.browse_btn = QPushButton(
            self._t("dialogs.settings.browse", "Browse...")
        )
        self.browse_btn.setObjectName("flat")
        self.browse_btn.clicked.connect(self._on_browse_llama_path)
        path_layout.addWidget(self.browse_btn)
        self.detect_local_btn = QPushButton(
            self._t("dialogs.settings.detect_local_models", "Detect")
        )
        self.detect_local_btn.setObjectName("flat")
        self.detect_local_btn.clicked.connect(self._on_detect_local_models)
        path_layout.addWidget(self.detect_local_btn)
        self._llama_path_row = self._row(
            layout,
            "dialogs.settings.model_path",
            "Model path:",
            path_widget,
            aliases=("gguf", "llama", "model path"),
        )

        self.llama_models_combo = ModelCombo()
        self.llama_models_combo.setToolTip(
            self._t(
                "dialogs.settings.local_models",
                "GGUF files found in the models folder",
            )
        )
        self.llama_models_combo.currentTextChanged.connect(
            self._on_local_model_selected
        )
        self._llama_models_row = self._row(
            layout,
            "dialogs.settings.local_models",
            "Local models:",
            self.llama_models_combo,
            aliases=("gguf", "local", "models"),
        )
        self._llama_models_row.setVisible(False)

        self.llama_ctx = QSpinBox()
        self.llama_ctx.setRange(256, 131072)
        self.llama_ctx.setSingleStep(512)
        self.llama_ctx.setToolTip(
            self._t("dialogs.settings.tip_llama_ctx", "Context window for llama.cpp")
        )
        self._llama_ctx_row = self._row(
            layout,
            "dialogs.settings.n_ctx",
            "Context size (n_ctx):",
            self.llama_ctx,
            aliases=("n_ctx", "contexto", "context"),
        )

        download_widget = QWidget()
        download_layout = QHBoxLayout(download_widget)
        download_layout.setContentsMargins(0, 0, 0, 0)
        self.llama_download_btn = QPushButton(
            self._t("dialogs.settings.download_model", "Download model")
        )
        self.llama_download_btn.setObjectName("flat")
        self.llama_download_btn.clicked.connect(self.start_download)
        download_layout.addWidget(self.llama_download_btn, 1)
        self._download_row = self._row(
            layout,
            "dialogs.settings.download_model_group",
            "Local model (llama.cpp)",
            download_widget,
            aliases=("download", "gguf", "descargar"),
        )

        self.download_progress = QProgressBar()
        self.download_progress.setRange(0, 100)
        self.download_progress.setVisible(False)
        layout.addWidget(self.download_progress)

        self.download_status = QLabel("")
        self.download_status.setWordWrap(True)
        self.download_status.setObjectName("secondary")
        layout.addWidget(self.download_status)

        self.llama_license_note = QLabel(
            self._t(
                "dialogs.settings.llama_license_note",
                "The curated model uses the Llama Community License, not MIT.",
            )
        )
        self.llama_license_note.setWordWrap(True)
        layout.addWidget(self.llama_license_note)

        self.llama_unavailable_note = None
        if not self._llama_available:
            self.llama_download_btn.setEnabled(False)
            self.llama_unavailable_note = QLabel(
                self._t(
                    "dialogs.settings.llama_cpp_unavailable",
                    "This build does not include the local AI engine (llama.cpp).",
                )
            )
            self.llama_unavailable_note.setWordWrap(True)
            layout.addWidget(self.llama_unavailable_note)
        return page

    def _build_temperature_row(self, layout) -> QWidget:
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        label = QLabel(self._t("dialogs.settings.temperature", "Temperature:"))
        label.setMinimumWidth(130)
        row.addWidget(label, 0)
        self.temperature_spin = QDoubleSpinBox()
        self.temperature_spin.setRange(0.0, 2.0)
        self.temperature_spin.setSingleStep(0.1)
        self.temperature_spin.setDecimals(1)
        self.temperature_spin.setToolTip(
            self._t(
                "dialogs.settings.tip_llm_temperature",
                "Creativity of the responses (0 = deterministic).",
            )
        )
        row.addWidget(self.temperature_spin, 1)
        self.temperature_auto = QCheckBox(
            self._t("dialogs.settings.temperature_default", "Provider default")
        )
        self.temperature_auto.setToolTip(
            self._t(
                "dialogs.settings.tip_llm_temperature_default",
                "Do not send a temperature; use the provider's own default.",
            )
        )
        self.temperature_auto.toggled.connect(
            lambda checked: self.temperature_spin.setEnabled(not checked)
        )
        row.addWidget(self.temperature_auto)
        layout.addWidget(container)
        search = " ".join([
            self._t("dialogs.settings.temperature", "Temperature:").lower(),
            "temperature", "temperatura",
        ])
        container.setProperty("_row_label", search)
        self.temperature_spin.setProperty("_row_label", search)
        label.setBuddy(self.temperature_spin)
        if self._initial_temperature_auto:
            self.temperature_auto.setChecked(True)
            self.temperature_spin.setValue(float(DEFAULT_TEMPERATURE))
            self.temperature_spin.setEnabled(False)
        else:
            try:
                value = float(self._initial_temperature)
            except (TypeError, ValueError):
                value = DEFAULT_TEMPERATURE
            self.temperature_spin.setValue(max(0.0, min(2.0, value)))
        return container

    @staticmethod
    def _add_search_meta(widget, label_key, label_fb, aliases):
        # La propiedad real se fija en _row; este helper queda por claridad.
        return None

    # ── borradores ──────────────────────────────────────────────────────────

    def current_provider(self) -> str:
        data = self.provider_combo.currentData()
        return str(data or PROVIDER_OLLAMA)

    def set_provider(self, provider_id: str) -> None:
        index = self.provider_combo.findData(provider_id)
        if index >= 0:
            self.provider_combo.setCurrentIndex(index)

    def _on_provider_changed(self, _index: int) -> None:
        if self._loading:
            return
        new_provider = self.current_provider()
        old_provider = self._active_provider
        if old_provider and old_provider != new_provider:
            self._store_draft(old_provider)
        self._active_provider = new_provider
        self._load_draft(new_provider)
        self._update_visibility()
        self.validation_status.setText("")
        self.provider_changed.emit(new_provider)

    def _store_draft(self, provider_id: str) -> None:
        draft = self._drafts.setdefault(provider_id, {})
        if provider_id in (PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE):
            draft["endpoint"] = self.endpoint_edit.text().strip()
            draft["model"] = self.model_combo.text()
            draft["timeout"] = int(self.timeout_spin.value())
            if provider_id == PROVIDER_OLLAMA:
                draft["num_ctx"] = int(self.ollama_ctx_spin.value())
            else:
                draft["api_key"] = self.api_key_edit.text()
        elif provider_id == PROVIDER_LLAMA_CPP:
            draft["model_path"] = self.llama_path.text().strip()
            draft["n_ctx"] = int(self.llama_ctx.value())

    def _load_draft(self, provider_id: str) -> None:
        draft = self._drafts.setdefault(provider_id, {})
        if provider_id in (PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE):
            self._loading = True
            try:
                self.endpoint_edit.setText(str(draft.get("endpoint", "")))
                self.model_combo.set_models(
                    self._known_models(provider_id)
                )
                self.model_combo.setText(str(draft.get("model", "")))
                self.timeout_spin.setValue(int(draft.get("timeout", 60)))
                if provider_id == PROVIDER_OLLAMA:
                    self.ollama_ctx_spin.setValue(int(draft.get("num_ctx", 0)))
                else:
                    self.api_key_edit.setText(str(draft.get("api_key", "")))
                    self.endpoint_edit.setPlaceholderText("https://api.openai.com/v1")
                    self.model_combo.setPlaceholderText("gpt-4o-mini")
                if provider_id == PROVIDER_OLLAMA:
                    self.endpoint_edit.setPlaceholderText("http://localhost:11434")
                    self.model_combo.setPlaceholderText("llama3.2:1b")
            finally:
                self._loading = False
        elif provider_id == PROVIDER_LLAMA_CPP:
            self._loading = True
            try:
                self.llama_path.setText(str(draft.get("model_path", "")))
                self.llama_ctx.setValue(int(draft.get("n_ctx", 4096)))
            finally:
                self._loading = False

    def _known_models(self, provider_id: str) -> list[str]:
        draft = self._drafts.get(provider_id, {})
        if provider_id == PROVIDER_OLLAMA:
            value = draft.get("model") or "llama3.2:1b"
        else:
            value = draft.get("model") or ""
        choices = list(self._discovered.get(provider_id, []))
        if value and value not in choices:
            choices.insert(0, value)
        return choices

    def _update_visibility(self) -> None:
        provider_id = self.current_provider()
        is_llama = provider_id == PROVIDER_LLAMA_CPP
        self._stack.setCurrentIndex(1 if is_llama else 0)
        if not is_llama:
            self._api_key_row.setVisible(provider_id == PROVIDER_OPENAI_COMPATIBLE)
            self._ollama_ctx_row.setVisible(provider_id == PROVIDER_OLLAMA)
            self.discover_btn.setVisible(True)
        if self.provider_runtime is not None and self._show_active_info:
            self.set_active_info(self.provider_runtime.describe())

    # ── API publica de configuracion ─────────────────────────────────────────

    def api_key(self) -> str:
        return self.api_key_edit.text().strip()

    def build_llm_config(self, base_llm: dict | None = None) -> dict:
        """Devuelve una seccion ``llm`` nueva sin mutar la configuracion."""
        llm = copy.deepcopy(base_llm) if isinstance(base_llm, dict) else {}
        provider_id = self.current_provider()
        self._store_draft(provider_id)
        draft = self._drafts.get(provider_id, {})
        llm["provider"] = provider_id
        if provider_id in (PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE):
            llm["endpoint"] = str(draft.get("endpoint", "")).strip()
            llm["model"] = str(draft.get("model", "")).strip()
            llm["timeout"] = int(draft.get("timeout", 60))
            if provider_id == PROVIDER_OLLAMA:
                llm.setdefault("ollama", {})["num_ctx"] = (
                    int(draft.get("num_ctx", 0)) or None
                )
        elif provider_id == PROVIDER_LLAMA_CPP:
            llm_cpp = llm.setdefault("llama_cpp", {})
            llm_cpp.setdefault("model_repo", dl.DEFAULT_MODEL_REPO)
            llm_cpp.setdefault("model_file", dl.DEFAULT_MODEL_FILE)
            llm_cpp["model_path"] = str(draft.get("model_path", "")).strip() or (
                f"data/models/{dl.DEFAULT_MODEL_FILE}"
            )
            llm_cpp["n_ctx"] = int(draft.get("n_ctx", 4096))
            llm.setdefault("timeout", 60)
        if self.temperature_spin is not None and self.temperature_auto is not None:
            if self.temperature_auto.isChecked():
                llm["temperature"] = None
            else:
                llm["temperature"] = round(float(self.temperature_spin.value()), 2)
        return llm

    def validate_syntax(self) -> str | None:
        """Error de sintaxis/ruta local, o ``None`` si el borrador es valido."""
        provider_id = self.current_provider()
        if provider_id in (PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE):
            endpoint = self.endpoint_edit.text().strip()
            model = self.model_combo.text()
            if not validate_llm_endpoint(endpoint):
                return self._t(
                    "setup.external_invalid_endpoint",
                    "Enter a valid http(s) endpoint.",
                )
            if not model:
                return self._t(
                    "setup.external_missing_model", "Enter a model name."
                )
            return None
        if provider_id == PROVIDER_LLAMA_CPP:
            if not self._llama_available:
                return self._t(
                    "dialogs.settings.llama_cpp_unavailable",
                    "This build does not include the local AI engine (llama.cpp).",
                )
            raw_path = self.llama_path.text().strip()
            if not raw_path:
                return self._t(
                    "providers.validation.missing_model",
                    "Choose a GGUF model.",
                )
            path = user_resolve(raw_path)
            if not path.exists():
                return self._t(
                    "providers.validation.model_missing",
                    "The GGUF file was not found: {detail}",
                    detail=str(path),
                )
            if not is_valid_gguf(path):
                return self._t(
                    "providers.validation.invalid_gguf",
                    "The file is not a valid GGUF model: {detail}",
                    detail=str(path),
                )
            return None
        return None

    # ── informacion del proveedor activo ─────────────────────────────────────

    def _format_temperature(self, value) -> str:
        if value is None:
            return self._t("providers.temperature_default", "Provider default")
        return f"{value:g}"

    def _format_context(self, value) -> str:
        if value is None:
            return self._t("providers.context_managed", "Managed by provider")
        return str(value)

    def _format_availability(self, value) -> str:
        if value is True:
            return self._t("providers.available", "Available")
        if value is False:
            return self._t("providers.unavailable", "Unavailable")
        return self._t("providers.checking", "Not checked yet")

    def set_active_info(self, info) -> None:
        if info is None:
            return
        provider_name = self._provider_name(info.kind)
        text = self._t(
            "dialogs.settings.active_provider",
            "Active provider: {provider} · {model}",
            provider=provider_name,
            model=info.model or "-",
        )
        self.active_info_label.setText(text)
        self.active_info_label.setToolTip(self.provider_tooltip(info))

    def provider_tooltip(self, info) -> str:
        lines = [
            self._t(
                "providers.tooltip_provider",
                "Provider: {value}",
                value=self._provider_name(info.kind),
            ),
            self._t(
                "providers.tooltip_model",
                "Model: {value}",
                value=info.model or "-",
            ),
        ]
        if info.endpoint:
            lines.append(
                self._t(
                    "providers.tooltip_endpoint",
                    "Endpoint: {value}",
                    value=sanitize_endpoint(info.endpoint),
                )
            )
        lines.append(
            self._t(
                "providers.tooltip_temperature",
                "Temperature: {value}",
                value=self._format_temperature(info.temperature),
            )
        )
        lines.append(
            self._t(
                "providers.tooltip_context",
                "Context: {value}",
                value=self._format_context(info.context_length),
            )
        )
        lines.append(
            self._t(
                "providers.tooltip_status",
                "Status: {value}",
                value=self._format_availability(info.available),
            )
        )
        return "\n".join(lines)

    def refresh_active_info(self) -> None:
        self.set_active_info(self._initial_active_info())

    # ── validacion / descubrimiento ──────────────────────────────────────────

    def _current_check_kwargs(self) -> dict:
        provider_id = self.current_provider()
        if provider_id in (PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE):
            return {
                "endpoint": self.endpoint_edit.text().strip(),
                "model": self.model_combo.text(),
                "api_key": self.api_key_edit.text().strip(),
                "model_path": "",
            }
        return {
            "endpoint": "",
            "model": "",
            "api_key": "",
            "model_path": self.llama_path.text().strip(),
        }

    def _set_check_status(self, result: ProviderCheckResult) -> None:
        self._last_check = result
        if result.ok is True:
            key, fb = "providers.validation.ok", "Connection OK. Model available."
        elif result.ok is None:
            key, fb = (
                "providers.validation.discovery_unsupported",
                "The endpoint is reachable, but it does not expose a model list.",
            )
        else:
            key, fb = {
                "invalid_endpoint": (
                    "providers.validation.invalid_endpoint",
                    "Enter a valid http(s) endpoint.",
                ),
                "missing_model": (
                    "providers.validation.missing_model",
                    "Enter or choose a model.",
                ),
                "unreachable": (
                    "providers.validation.unreachable",
                    "Could not reach the provider endpoint.",
                ),
                "timeout": (
                    "providers.validation.timeout",
                    "The provider did not answer in time.",
                ),
                "auth_failed": (
                    "providers.validation.auth_failed",
                    "Authentication failed. Check the API key.",
                ),
                "not_found": (
                    "providers.validation.not_found",
                    "Endpoint not found. Check the URL (it usually ends in /v1).",
                ),
                "rate_limited": (
                    "providers.validation.rate_limited",
                    "The provider rate-limited the request (HTTP 429).",
                ),
                "model_not_found": (
                    "providers.validation.model_not_found",
                    "The endpoint works, but the model was not listed.",
                ),
                "llama_unavailable": (
                    "providers.validation.llama_unavailable",
                    "This build does not include the local AI engine (llama.cpp).",
                ),
                "model_missing": (
                    "providers.validation.model_missing",
                    "The GGUF file was not found: {detail}",
                ),
                "invalid_gguf": (
                    "providers.validation.invalid_gguf",
                    "The file is not a valid GGUF model: {detail}",
                ),
            }.get(result.code, (
                "providers.validation.error",
                "The connection check failed. See the log for details.",
            ))
        text = self._t(key, fb, detail=result.detail)
        self.validation_status.setText(text)
        self.validation_status.setToolTip(result.detail or text)

    def start_validation(self) -> None:
        if not self._alive:
            return
        error = self.validate_syntax()
        if error:
            self.validation_status.setText(error)
            self.validation_status.setToolTip("")
            return
        provider_id = self.current_provider()
        kwargs = self._current_check_kwargs()
        self._set_check_busy(True)
        self.validation_status.setText(
            self._t("providers.validation.checking", "Checking connection...")
        )
        worker = _CheckWorker(
            lambda: validate_provider(
                provider_id,
                endpoint=kwargs["endpoint"],
                model=kwargs["model"],
                api_key=kwargs["api_key"],
                model_path=kwargs["model_path"],
                timeout=5.0,
            ),
            parent=self,
        )
        self._check_worker = worker
        worker.result_ready.connect(self._on_check_result)
        worker.finished.connect(lambda: setattr(self, "_check_worker", None))
        worker.start()

    def _on_check_result(self, result: ProviderCheckResult) -> None:
        if not self._alive:
            return
        self._set_check_busy(False)
        self._set_check_status(result)
        if result.models:
            self._apply_discovered_models(result.models)

    def _set_check_busy(self, busy: bool) -> None:
        if self.validate_btn is not None:
            self.validate_btn.setEnabled(not busy)
        if hasattr(self, "discover_btn"):
            self.discover_btn.setEnabled(not busy)

    def start_discovery(self) -> None:
        if not self._alive:
            return
        error = self.validate_syntax()
        if error:
            self.validation_status.setText(error)
            return
        provider_id = self.current_provider()
        kwargs = self._current_check_kwargs()
        self._set_check_busy(True)
        self.validation_status.setText(
            self._t("providers.validation.discovering", "Discovering models...")
        )
        worker = _CheckWorker(
            lambda: discover_models(
                provider_id,
                endpoint=kwargs["endpoint"],
                api_key=kwargs["api_key"],
                model_path=kwargs["model_path"],
                timeout=5.0,
            ),
            parent=self,
        )
        self._discover_worker = worker
        worker.result_ready.connect(self._on_discovery_result)
        worker.finished.connect(lambda: setattr(self, "_discover_worker", None))
        worker.start()

    def _on_discovery_result(self, result: ProviderCheckResult) -> None:
        if not self._alive:
            return
        self._set_check_busy(False)
        if result.ok is True:
            self._apply_discovered_models(result.models)
            count = len(result.models)
            self.validation_status.setText(
                self._t(
                    "providers.validation.discovered",
                    "Found {count} model(s).",
                    count=count,
                )
            )
            self.validation_status.setToolTip("")
        else:
            self._set_check_status(result)

    def _apply_discovered_models(self, models: list[str]) -> None:
        if not models:
            return
        provider_id = self.current_provider()
        if provider_id == PROVIDER_LLAMA_CPP:
            self._populate_local_models(models)
            return
        self._discovered[provider_id] = list(models)
        current = self.model_combo.text()
        choices = list(models)
        if current and current not in choices:
            choices.insert(0, current)
        self.model_combo.set_models(choices, select_first=not current)

    def _on_browse_llama_path(self) -> None:
        current = self.llama_path.text().strip()
        start = str(user_resolve(current)) if current else str(user_resolve("data/models"))
        path, _ = QFileDialog.getOpenFileName(
            self,
            self._t("dialogs.settings.model_path", "Model path:"),
            start,
            "GGUF (*.gguf)",
        )
        if path:
            self.llama_path.setText(path)

    def _on_detect_local_models(self) -> None:
        result = discover_models(PROVIDER_LLAMA_CPP)
        if result.models:
            self._populate_local_models(result.models)
            self.validation_status.setText(
                self._t(
                    "providers.validation.discovered",
                    "Found {count} model(s).",
                    count=len(result.models),
                )
            )
        else:
            self.validation_status.setText(
                self._t(
                    "providers.validation.no_local_models",
                    "No local GGUF models were found.",
                )
            )

    def _populate_local_models(self, models: list[str]) -> None:
        self.llama_models_combo.blockSignals(True)
        try:
            self.llama_models_combo.clear()
            for path in models:
                self.llama_models_combo.addItem(path)
        finally:
            self.llama_models_combo.blockSignals(False)
        self._llama_models_row.setVisible(bool(models))
        if models and not self.llama_path.text().strip():
            self.llama_path.setText(models[0])
            self._drafts.setdefault(PROVIDER_LLAMA_CPP, {})["model_path"] = models[0]

    def _on_local_model_selected(self, path: str) -> None:
        if self._loading or not path:
            return
        self.llama_path.setText(path)
        self._drafts.setdefault(PROVIDER_LLAMA_CPP, {})["model_path"] = path

    # ── descarga del modelo curado ───────────────────────────────────────────

    def start_download(self) -> None:
        if not self._alive:
            return
        if not self._llama_available:
            self.download_status.setText(
                self._t(
                    "dialogs.settings.llama_cpp_unavailable",
                    "This build does not include the local AI engine (llama.cpp).",
                )
            )
            self.download_error.emit(self.download_status.text())
            return
        if self._download_worker is not None and self._download_worker.isRunning():
            return
        config = {"llm": self.build_llm_config(self.config.get("llm", {}))}
        dest = dl.model_path_from_config(config)
        if dest.exists():
            if not dl.is_valid_gguf(dest):
                message = self._t(
                    "providers.validation.invalid_gguf",
                    "The file is not a valid GGUF model: {detail}",
                    detail=str(dest),
                )
                self.download_status.setText(message)
                self.download_error.emit(message)
                return
            self._on_download_done(str(dest), already_present=True)
            return
        self.download_progress.setVisible(True)
        self.download_progress.setRange(0, 100)
        self.download_progress.setValue(0)
        self.llama_download_btn.setEnabled(False)
        self.download_status.setText(
            self._t("setup.downloading", "Downloading model...")
        )
        worker = ModelDownloadWorker(config, parent=self.window())
        self._download_worker = worker
        worker.progress.connect(self._on_download_progress)
        worker.done.connect(self._on_download_done)
        worker.error.connect(self._on_download_error)
        worker.finished.connect(self._on_download_worker_finished)
        worker.start()

    def _on_download_progress(self, done: int, total: int) -> None:
        if not self._alive:
            return
        if total and total > 0:
            percent = int(done * 100 / total)
            self.download_progress.setRange(0, 100)
            self.download_progress.setValue(percent)
            self.download_status.setText(
                self._t(
                    "setup.downloading_percent",
                    "Downloading model... {percent}%",
                    percent=percent,
                )
            )
        else:
            self.download_progress.setRange(0, 0)
            self.download_status.setText(
                self._t("setup.downloading", "Downloading model...")
            )

    def _on_download_done(self, dest: str, *, already_present: bool = False) -> None:
        self.download_progress.setVisible(True)
        self.download_progress.setRange(0, 100)
        self.download_progress.setValue(100)
        self.llama_path.setText(dest)
        self._drafts.setdefault(PROVIDER_LLAMA_CPP, {})["model_path"] = dest
        self.set_provider(PROVIDER_LLAMA_CPP)
        self.llama_download_btn.setEnabled(False)
        if already_present:
            self.download_status.setText(
                self._t(
                    "dialogs.settings.model_already_downloaded",
                    "The model is already downloaded.",
                )
            )
        else:
            self.download_status.setText(
                self._t("setup.downloaded", "Model ready")
            )
        self.model_downloaded.emit(dest)

    def _on_download_error(self, error: str) -> None:
        if not self._alive:
            return
        self.download_progress.setVisible(False)
        if self._llama_available:
            self.llama_download_btn.setEnabled(True)
        if error == "cancelled":
            self.download_status.setText(
                self._t("setup.download_cancelled", "Download cancelled")
            )
            return
        message = self._t(
            "setup.download_error", "Download failed: {error}", error=error
        )
        self.download_status.setText(message)
        self.download_error.emit(error)

    def _on_download_worker_finished(self) -> None:
        if self._alive and self._llama_available:
            self.llama_download_btn.setEnabled(True)

    # ── limpieza de workers ─────────────────────────────────────────────────

    def abort_download(self) -> None:
        worker = self._download_worker
        if worker is None:
            return
        try:
            running = worker.isRunning()
        except RuntimeError:
            running = True
        if running:
            try:
                worker.request_cancel()
                worker.wait(3000)
            except RuntimeError:
                logger.debug("Download worker already gone", exc_info=True)

    def shutdown(self) -> None:
        """Cancela/desprende workers en ejecucion antes de cerrar el dialogo."""
        self._alive = False
        for attr, cancellable in (
            ("_download_worker", True),
            ("_check_worker", False),
            ("_discover_worker", False),
        ):
            worker = getattr(self, attr, None)
            if worker is None:
                continue
            try:
                running = worker.isRunning()
            except RuntimeError:
                running = False
            if not running:
                continue
            if cancellable and hasattr(worker, "request_cancel"):
                worker.request_cancel()
            worker.setParent(None)
            _PROVIDER_ORPHAN_WORKERS.add(worker)
            worker.finished.connect(
                lambda w=worker: _PROVIDER_ORPHAN_WORKERS.discard(w)
            )
            setattr(self, attr, None)
