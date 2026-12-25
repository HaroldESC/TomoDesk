"""Asistente de configuracion de primera ejecucion (una sola pantalla).

Permite elegir IA local (llama.cpp, recomendada y por defecto), un proveedor
externo (Ollama u OpenAI-compatible) o posponer la decision. La descarga del
GGUF curado se hace en un clic y, al terminar, la aplicacion arranca sin
reiniciar: el proveedor se activa en caliente si se paso un runtime.
"""

import copy
import html
import logging

from PySide6.QtCore import QThread, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox,
    QProgressBar, QPushButton, QRadioButton, QStackedWidget, QVBoxLayout,
    QWidget,
)

from src.config.config import get_config_path, save_config
from src.config.credentials import CredentialManager
from src.gui.styles.styles import (
    get_style_set,
    setup_card_qss,
    setup_link_color,
)
from src.gui.utils import force_taskbar_entry
from src.gui.widgets.provider_settings import ProviderSettingsWidget
from src.llm import download as dl
from src.llm.llama_cpp import is_llama_cpp_available
from src.llm.model_catalog import CURATED_MODEL
from src.llm.provider_specs import (
    PROVIDER_LLAMA_CPP,
    PROVIDER_OLLAMA,
    PROVIDER_OPENAI_COMPATIBLE,
)

logger = logging.getLogger(__name__)

MODE_LOCAL = "local"
MODE_EXTERNAL = "external"
MODE_LATER = "later"

_PANEL_LOCAL = 0
_PANEL_EXTERNAL = 1
_PANEL_LATER = 2

# Workers desparentados al cerrar el asistente: se mantiene una referencia viva
# hasta que terminan para evitar destruir un QThread en ejecucion.
_ORPHAN_WORKERS: set = set()


def format_size(num_bytes: int) -> str:
    """Formatea bytes a una etiqueta legible (p.ej. ``3.8 GB``)."""
    if num_bytes is None or num_bytes < 0:
        return ""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024
    return ""


def format_approx_size(num_bytes: int) -> str:
    """Tamano aproximado legible sin decimales innecesarios (``800 MB``)."""
    if num_bytes is None or num_bytes < 0:
        return ""
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / 1024 ** 3:.1f} GB"
    if num_bytes >= 1024 ** 2:
        return f"{round(num_bytes / 1024 ** 2)} MB"
    if num_bytes >= 1024:
        return f"{round(num_bytes / 1024)} KB"
    return f"{int(num_bytes)} B"


class _DownloadWorker(QThread):
    """Descarga el GGUF del modelo recomendado sin bloquear la UI."""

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
            logger.exception("Fallo la descarga del modelo en el asistente")
            self.error.emit(str(exc))


class _ModeCard(QFrame):
    """Tarjeta completa clicable que envuelve un indicador radial."""

    def __init__(self, radio: QRadioButton, parent=None):
        super().__init__(parent)
        self.radio = radio
        self.setObjectName("setupCard")
        self.setProperty("selected", False)
        self.setCursor(Qt.PointingHandCursor)
        radio.toggled.connect(self._sync_selected)
        self._sync_selected(radio.isChecked())

    def _sync_selected(self, checked: bool) -> None:
        self.setProperty("selected", bool(checked))
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.radio.isEnabled():
            self.radio.click()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class SetupWizard(QDialog):
    def __init__(self, config, i18n=None, parent=None, provider_runtime=None):
        super().__init__(parent)
        self.config = config
        self.i18n = i18n
        self.provider_runtime = provider_runtime
        self._download_worker = None
        self._local_ready = False
        self._external_error = ""
        self._applied_mode = MODE_LATER
        self._applied_api_key = None
        self._alive = True
        self._mode_group = QButtonGroup(self)

        self._local_available = is_llama_cpp_available()

        theme = config.get("ui", {}).get("theme", "light")
        self._theme = theme
        self.setStyleSheet(
            get_style_set(theme)["dialog"] + "\n" + setup_card_qss(theme)
        )
        self.setWindowTitle(self._t("setup.title", "TomoDesk Setup"))
        self.setMinimumSize(620, 560)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        title = QLabel(self._t("setup.mode_title", "How do you want to use AI?"))
        title.setObjectName("heading")
        root.addWidget(title)

        body = QLabel(self._t(
            "setup.one_step_body",
            "Choose how to use AI in TomoDesk. You can change this anytime in "
            "Settings.",
        ))
        body.setWordWrap(True)
        body.setObjectName("secondary")
        root.addWidget(body)

        self._build_mode_options(root)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._build_local_panel())
        self._stack.addWidget(self._build_external_panel())
        self._stack.addWidget(self._build_later_panel())
        root.addWidget(self._stack, stretch=1)

        root.addLayout(self._build_nav())

        self._mode_group.buttonClicked.connect(self._on_mode_changed)
        if self._local_available:
            self._local_radio.setChecked(True)
            self._stack.setCurrentIndex(_PANEL_LOCAL)
        else:
            self._external_radio.setChecked(True)
            self._stack.setCurrentIndex(_PANEL_EXTERNAL)

        self._sync_action_text()
        force_taskbar_entry(self)

    # ── i18n / posicion ─────────────────────────────────────────────────────

    def _t(self, key: str, fallback: str, **kwargs) -> str:
        if self.i18n is not None:
            text = self.i18n.t(key, **kwargs)
            if text != key:
                return text
        return fallback.format(**kwargs) if kwargs else fallback

    def showEvent(self, event) -> None:
        """Centra el asistente sobre su ventana padre (``Design.md`` §5.3)."""
        super().showEvent(event)
        parent = self.parentWidget()
        if parent is None:
            return
        p = parent.geometry()
        self.move(
            p.x() + (p.width() - self.width()) // 2,
            p.y() + (p.height() - self.height()) // 2,
        )

    # ── opciones y paneles ──────────────────────────────────────────────────

    def _build_mode_options(self, layout) -> None:
        self._local_note = None
        self._local_card, self._local_radio = self._add_mode_option(
            layout, MODE_LOCAL,
            "setup.mode_local", "Local AI",
            "setup.mode_local_desc",
            "Run models on your computer without sending data to the cloud.",
            recommended=True,
        )
        if not self._local_available:
            self._local_card.setEnabled(False)
            self._local_radio.setChecked(False)
            self._local_note = QLabel(self._t(
                "setup.mode_local_unavailable",
                "Unavailable: this build does not include the local AI engine "
                "(llama.cpp).",
            ))
            self._local_note.setWordWrap(True)
            self._local_note.setObjectName("secondary")
            self._local_note.setContentsMargins(14, 0, 0, 4)
            layout.addWidget(self._local_note)

        self._external_card, self._external_radio = self._add_mode_option(
            layout, MODE_EXTERNAL,
            "setup.mode_external", "External API",
            "setup.mode_external_desc",
            "Use an external provider with an API key.",
        )
        self._later_card, self._later_radio = self._add_mode_option(
            layout, MODE_LATER,
            "setup.mode_later", "Configure later",
            "setup.mode_later_desc",
            "Skip setup and decide later from Settings.",
        )

    def _add_mode_option(self, layout, mode, title_key, title_fb,
                         desc_key, desc_fb, *, recommended=False) -> tuple:
        radio = QRadioButton()
        radio.setObjectName("setupCardRadio")
        radio.setProperty("setup_mode", mode)
        radio.setAccessibleName(self._t(title_key, title_fb))
        self._mode_group.addButton(radio)

        card = _ModeCard(radio)
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(10)
        row.addWidget(radio, 0, Qt.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        title = QLabel(self._t(title_key, title_fb))
        title.setObjectName("setupCardTitle")
        title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        title_row.addWidget(title)
        if recommended:
            dot = QLabel("·")
            dot.setObjectName("setupCardTitle")
            dot.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            title_row.addWidget(dot)
            badge = QLabel(self._t("setup.recommended", "Recommended"))
            badge.setObjectName("setupBadge")
            badge.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            title_row.addWidget(badge)
        title_row.addStretch(1)
        text_col.addLayout(title_row)

        desc = QLabel(self._t(desc_key, desc_fb))
        desc.setWordWrap(True)
        desc.setObjectName("setupCardDesc")
        desc.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        text_col.addWidget(desc)

        row.addLayout(text_col, 1)
        layout.addWidget(card)
        return card, radio

    def _build_local_panel(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignTop)
        layout.setSpacing(8)

        self._model_label = QLabel(self._t(
            "setup.local_model_summary",
            "{model} · approx. {size}",
            model=CURATED_MODEL.display_name,
            size=format_approx_size(CURATED_MODEL.approx_size_bytes),
        ))
        self._model_label.setObjectName("setupCardTitle")
        self._model_label.setWordWrap(True)
        layout.addWidget(self._model_label)

        note = self._t(
            "setup.local_license_note",
            "The model (Meta Llama 3.2) is distributed under the Llama "
            "Community License.",
        )
        link_text = self._t("setup.license_link", "View license")
        accent = setup_link_color(self._theme)
        self._license_label = QLabel(
            f'{html.escape(note)} <a href="{CURATED_MODEL.license_url}" '
            f'style="color: {accent};">{html.escape(link_text)}</a>'
        )
        self._license_label.setObjectName("setupLicense")
        self._license_label.setWordWrap(True)
        self._license_label.setTextFormat(Qt.RichText)
        self._license_label.setOpenExternalLinks(False)
        self._license_label.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self._license_label.linkActivated.connect(self._open_license)
        layout.addWidget(self._license_label)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setVisible(False)
        layout.addWidget(self._progress)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setObjectName("secondary")
        layout.addWidget(self._status_label)
        return page

    def _open_license(self, url: str | None = None) -> None:
        QDesktopServices.openUrl(QUrl(url or CURATED_MODEL.license_url))

    def _build_external_panel(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignTop)

        initial_provider = PROVIDER_OPENAI_COMPATIBLE
        self.provider_widget = ProviderSettingsWidget(
            self.config,
            self.i18n,
            allowed_providers=(PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE),
            llama_available=self._local_available,
            show_temperature=False,
            show_active_info=False,
            collapse_advanced=True,
        )
        self.provider_widget.set_provider(initial_provider)
        self.provider_widget.provider_changed.connect(
            lambda _pid: self._sync_action_text()
        )
        layout.addWidget(self.provider_widget)

        # Alias usados por la UI/tests historicos del asistente.
        self._endpoint_edit = self.provider_widget.endpoint_edit
        self._model_edit = self.provider_widget.model_combo
        self._api_key_edit = self.provider_widget.api_key_edit
        self._external_error_label = self.provider_widget.validation_status
        layout.addStretch(1)
        return page

    def _build_later_panel(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignTop)
        label = QLabel(self._t(
            "setup.finish_later",
            "You can configure AI later from Settings.",
        ))
        label.setWordWrap(True)
        label.setObjectName("secondary")
        layout.addWidget(label)
        layout.addStretch(1)
        return page

    def _build_nav(self) -> QHBoxLayout:
        nav = QHBoxLayout()
        self._cancel_btn = QPushButton(self._t("setup.cancel", "Cancel"))
        self._cancel_btn.setObjectName("secondary")
        self._cancel_btn.clicked.connect(self._on_cancel)
        nav.addWidget(self._cancel_btn)
        nav.addStretch(1)
        self._next_btn = QPushButton(self._t("setup.finish", "Finish"))
        self._next_btn.clicked.connect(self._on_next)
        nav.addWidget(self._next_btn)
        # Historial: el boton primario del asistente es la accion de descarga.
        self._download_btn = self._next_btn
        return nav

    # ── estado / navegacion ─────────────────────────────────────────────────

    def selected_mode(self) -> str:
        for radio in (
            self._local_radio, self._external_radio, self._later_radio,
        ):
            if radio.isChecked():
                return radio.property("setup_mode")
        return MODE_LATER

    def _local_model_ready(self) -> bool:
        path = dl.model_path_from_config(self.config)
        return path.exists() and dl.is_valid_gguf(path)

    def _sync_action_text(self) -> None:
        if not hasattr(self, "_next_btn"):
            return
        mode = self.selected_mode()
        if mode == MODE_LOCAL:
            if self._local_model_ready():
                text = self._t("setup.use_local", "Use local AI")
            else:
                text = self._t("setup.download_and_start", "Download and start")
        elif mode == MODE_EXTERNAL:
            text = self._t("setup.finish", "Finish")
        else:
            text = self._t("setup.finish", "Finish")
        self._next_btn.setText(text)

    def _on_mode_changed(self, *_args) -> None:
        mode = self.selected_mode()
        if mode == MODE_LOCAL:
            self._stack.setCurrentIndex(_PANEL_LOCAL)
        elif mode == MODE_EXTERNAL:
            self._stack.setCurrentIndex(_PANEL_EXTERNAL)
        else:
            self._stack.setCurrentIndex(_PANEL_LATER)
        self._external_error = ""
        self._sync_action_text()

    def _on_next(self) -> None:
        mode = self.selected_mode()
        if mode == MODE_LOCAL:
            if not self._local_available:
                return
            if self._local_ready or self._local_model_ready():
                self._local_ready = True
                self._finish()
            else:
                self._start_download()
        elif mode == MODE_EXTERNAL:
            if self._validate_external():
                self._finish()
        else:
            self._finish()

    def _validate_external(self) -> bool:
        error = self.provider_widget.validate_syntax() or ""
        self._external_error = error
        if error:
            self.provider_widget.validation_status.setText(error)
            self.provider_widget.validation_status.setToolTip("")
            return False
        self.provider_widget.validation_status.setText("")
        return True

    # ── descarga ─────────────────────────────────────────────────────────────

    def _start_download(self) -> None:
        if not self._local_available:
            return
        dest = dl.model_path_from_config(self.config)
        if dest.exists():
            if not dl.is_valid_gguf(dest):
                self._status_label.setText(self._t(
                    "providers.validation.invalid_gguf",
                    "The file is not a valid GGUF model: {detail}",
                    detail=str(dest),
                ))
                return
            self._local_ready = True
            self._status_label.setText(
                self._t("setup.downloaded", "Model ready")
            )
            self._sync_action_text()
            return

        self._progress.setVisible(True)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._next_btn.setEnabled(False)
        self._status_label.setText(
            self._t("setup.downloading", "Downloading model...")
        )

        worker = _DownloadWorker(self.config, parent=self)
        self._download_worker = worker
        worker.progress.connect(self._on_download_progress)
        worker.done.connect(self._on_download_done)
        worker.error.connect(self._on_download_error)
        worker.finished.connect(lambda: setattr(self, "_download_worker", None))
        worker.start()

    def _on_download_progress(self, done: int, total: int) -> None:
        if not self._alive:
            return
        if total and total > 0:
            percent = int(done * 100 / total)
            self._progress.setRange(0, 100)
            self._progress.setValue(percent)
            self._status_label.setText(self._t(
                "setup.downloading_percent",
                "Downloading model... {percent}%",
                percent=percent,
            ))
        else:
            self._progress.setRange(0, 0)
            self._status_label.setText(self._t(
                "setup.downloading", "Downloading model..."
            ))

    def _on_download_done(self, dest: str) -> None:
        if not self._alive:
            return
        self._local_ready = True
        self._progress.setRange(0, 100)
        self._progress.setValue(100)
        self._status_label.setText(self._t("setup.downloaded", "Model ready"))
        self._next_btn.setEnabled(True)
        if self.selected_mode() == MODE_LOCAL and self._local_available:
            self._finish()
        else:
            self._sync_action_text()

    def _on_download_error(self, error: str) -> None:
        if not self._alive:
            return
        self._progress.setVisible(False)
        self._next_btn.setEnabled(True)
        self._sync_action_text()
        if error == "cancelled":
            self._status_label.setText(self._t(
                "setup.download_cancelled", "Download cancelled"
            ))
            return
        logger.error("Descarga del modelo fallida: %s", error)
        self._status_label.setText(self._t(
            "setup.download_error",
            "Download failed: {error}",
            error=error,
        ))

    def _on_cancel(self) -> None:
        """Cancela lo que este en marcha y cierra siempre."""
        worker = self._download_worker
        if worker is not None and worker.isRunning():
            worker.request_cancel()
            self._cancel_btn.setEnabled(False)
            self._next_btn.setEnabled(False)
            self._status_label.setText(self._t("setup.cancelling", "Cancelling..."))
        self.reject()

    def closeEvent(self, event) -> None:
        self._alive = False
        self._detach_workers()
        if hasattr(self, "provider_widget"):
            self.provider_widget.shutdown()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        self._alive = False
        self._detach_workers()
        if hasattr(self, "provider_widget"):
            self.provider_widget.shutdown()
        super().done(result)

    def _detach_workers(self) -> None:
        """Saca de la jerarquia los QThread en ejecucion para poder cerrar sin
        destruirlos a mitad de trabajo; terminan solos y se limpian via
        ``finished``."""
        for worker in (self._download_worker,):
            if worker is None or not worker.isRunning():
                continue
            if hasattr(worker, "request_cancel"):
                worker.request_cancel()
            worker.setParent(None)
            _ORPHAN_WORKERS.add(worker)
            worker.finished.connect(
                lambda w=worker: _ORPHAN_WORKERS.discard(w)
            )

    # ── aplicar ──────────────────────────────────────────────────────────────

    def _ensure_llama_defaults(self, llm: dict) -> None:
        llm_cpp = llm.setdefault("llama_cpp", {})
        llm_cpp.setdefault("model_repo", dl.DEFAULT_MODEL_REPO)
        llm_cpp.setdefault("model_file", dl.DEFAULT_MODEL_FILE)
        llm_cpp.setdefault("model_path", f"data/models/{dl.DEFAULT_MODEL_FILE}")
        llm_cpp.setdefault("n_ctx", 4096)

    def _runtime_api_key(self):
        if self.config.get("llm", {}).get("provider") == PROVIDER_OPENAI_COMPATIBLE:
            return self._applied_api_key
        return None

    def _finish(self) -> None:
        old_config = copy.deepcopy(self.config)
        creds = CredentialManager()
        old_key = None
        if self.provider_runtime is not None:
            try:
                old_key = creds.get_secret("llm_api_key")
            except Exception:
                old_key = None
        self.apply_to_config()
        new_provider = self.config.get("llm", {}).get("provider")
        old_provider = old_config.get("llm", {}).get("provider")
        runtime = self.provider_runtime
        if runtime is not None:
            try:
                runtime.swap(self.config, api_key=self._runtime_api_key())
            except Exception as exc:
                logger.exception("No se pudo activar el proveedor elegido")
                self.config.clear()
                self.config.update(old_config)
                if (
                    new_provider == PROVIDER_OPENAI_COMPATIBLE
                    or old_provider == PROVIDER_OPENAI_COMPATIBLE
                ):
                    try:
                        if old_key:
                            creds.set_secret("llm_api_key", old_key)
                        else:
                            creds.delete_secret("llm_api_key")
                    except Exception:
                        pass
                try:
                    save_config(self.config, get_config_path())
                except Exception:
                    logger.exception("No se pudo restaurar la configuracion")
                message = self._t(
                    "setup.apply_error",
                    "Could not start the selected provider: {error}",
                    error=str(exc),
                )
                self._status_label.setText(message)
                self._status_label.setToolTip(str(exc))
                self._next_btn.setEnabled(True)
                self._sync_action_text()
                return
        self.accept()

    def apply_to_config(self) -> None:
        mode = self.selected_mode()
        if mode == MODE_LOCAL and not self._local_available:
            mode = MODE_LATER
        llm = self.config.setdefault("llm", {})
        self._applied_api_key = None
        if mode == MODE_LOCAL:
            llm["provider"] = PROVIDER_LLAMA_CPP
            self._ensure_llama_defaults(llm)
        elif mode == MODE_EXTERNAL:
            draft = self.provider_widget.build_llm_config(llm)
            llm.clear()
            llm.update(draft)
            if llm.get("provider") == PROVIDER_OPENAI_COMPATIBLE:
                api_key = self.provider_widget.api_key()
                if api_key:
                    CredentialManager().set_secret("llm_api_key", api_key)
                else:
                    try:
                        api_key = CredentialManager().get_secret("llm_api_key") or ""
                    except Exception:
                        api_key = ""
                self._applied_api_key = api_key
        self.config.setdefault("setup", {})["completed"] = True
        self._applied_mode = mode
        try:
            save_config(self.config, get_config_path())
        except Exception:
            logger.exception("No se pudo guardar la configuracion tras el asistente")

    def requires_restart(self) -> bool:
        """El asistente ya no exige reiniciar: el proveedor se cambia en vivo."""
        return False
