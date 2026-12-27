import base64
import datetime
import logging
import os
import threading

from PySide6.QtCore import QByteArray, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QFontMetrics
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QMenuBar, QMessageBox, QPushButton, QStatusBar, QVBoxLayout, QWidget,
)

from src.system.commands import handle_command, format_proactive_status
from src.gui.styles import icons
from src.gui.widgets.chat_widget import ChatWidget
from src.gui.windows.memories_dialog import MemoriesDialog
from src.gui.windows.notes_dialog import NotesDialog
from src.gui.windows.profiles_dialog import ProfilesDialog
from src.gui.windows.reminders_dialog import RemindersDialog
from src.gui.windows.settings_dialog import SettingsDialog
from src.gui.styles.styles import get_style_set
from src.llm.provider_specs import build_provider_info, get_provider_label
from src import __version__

logger = logging.getLogger(__name__)

#: Clave de la preferencia donde se persiste el tamano/posicion de la ventana.
_WINDOW_GEOMETRY_KEY = "window_geometry"


class MainWindow(QMainWindow):
    _assistant_message_signal = Signal(str)
    _system_message_signal = Signal(str)
    _provider_status_signal = Signal()

    #: Iconos en la barra de estado (``ui.status_icons``), desactivados por
    #: defecto. Se fija por instancia en ``_setup_status_bar``.
    _status_icons_enabled: bool = False

    def __init__(
        self,
        config,
        memory_manager,
        event_monitor=None,
        context_builder=None,
        proactive_engine=None,
        state_manager=None,
        engine=None,
        reminder_checker=None,
        i18n=None,
        overlay=None,
        provider_runtime=None,
        profile_manager=None,
    ):
        super().__init__()
        self.config = config
        self.memory_manager = memory_manager
        self.profile_manager = profile_manager
        self.event_monitor = event_monitor
        self.context_builder = context_builder
        self.proactive_engine = proactive_engine
        self.state_manager = state_manager
        self.engine = engine
        self.reminder_checker = reminder_checker
        self.i18n = i18n
        self.overlay = overlay
        self.provider_runtime = provider_runtime

        name = config['personality']['name']
        self.setWindowTitle(self.i18n.t("app.title", name=name))
        self.setMinimumSize(900, 550)
        self.resize(1000, 700)

        # Centrado solo en la primera aparicion: despues manda la posicion
        # que el usuario haya dejado (p.ej. al restaurar desde la bandeja).
        self._positioned = False
        self._restore_geometry()

        theme = config.get("ui", {}).get("theme", "light")
        self._styles = get_style_set(theme)
        self.setStyleSheet(self._styles["main"])
        self._setup_menu()
        self._setup_central()
        self._setup_status_bar()
        self._start_timers()

        self._quit_on_close = False
        self._chat_poller = None

        self._assistant_message_signal.connect(self.add_assistant_message)
        self._system_message_signal.connect(self.add_system_message)
        self._provider_status_signal.connect(self._update_provider_status)

        self.add_system_message(self.i18n.t("status.ready_message", name=name))

    def _setup_menu(self):
        menubar = self.menuBar()
        name = self.config["personality"]["name"]

        # ── Menu: Character name ──
        self._char_menu = menubar.addMenu(name)

        self.toggle_overlay_action = QAction(self.i18n.t("menu.char.show_overlay"), self)
        self.toggle_overlay_action.triggered.connect(self._toggle_overlay)
        self._char_menu.addAction(self.toggle_overlay_action)

        self.focus_mode_action = QAction(self.i18n.t("menu.char.focus_mode"), self)
        self.focus_mode_action.setCheckable(True)
        self.focus_mode_action.setShortcut("Ctrl+F")
        self.focus_mode_action.triggered.connect(self._toggle_focus)
        self._char_menu.addAction(self.focus_mode_action)

        self._clear_chat_action = QAction(self.i18n.t("menu.char.clear_chat"), self)
        self._clear_chat_action.triggered.connect(self._clear_chat)
        self._char_menu.addAction(self._clear_chat_action)

        self._char_menu.addSeparator()
        self._exit_action = QAction(self.i18n.t("menu.char.exit"), self)
        self._exit_action.setShortcut("Ctrl+Q")
        self._exit_action.triggered.connect(self.quit_application)
        self._char_menu.addAction(self._exit_action)

        # ── Menu: Conversation ──
        self._conv_menu = menubar.addMenu(self.i18n.t("menu.conversation.title"))

        self._notes_action = QAction(self.i18n.t("menu.conversation.notes"), self)
        self._notes_action.setShortcut("Ctrl+N")
        self._notes_action.triggered.connect(self.open_notes)
        self._conv_menu.addAction(self._notes_action)

        self._reminders_action = QAction(self.i18n.t("menu.conversation.reminders"), self)
        self._reminders_action.setShortcut("Ctrl+R")
        self._reminders_action.triggered.connect(self.open_reminders)
        self._conv_menu.addAction(self._reminders_action)

        self._episodic_action = QAction(self.i18n.t("menu.conversation.episodic"), self)
        self._episodic_action.setShortcut("Ctrl+E")
        self._episodic_action.triggered.connect(self._open_memories)
        self._conv_menu.addAction(self._episodic_action)

        # ── Profile (top-level action) ──
        self._profile_action = QAction(self.i18n.t("menu.profile"), self)
        self._profile_action.triggered.connect(self._open_profiles)
        menubar.addAction(self._profile_action)

        # ── Settings (top-level action) ──
        self._settings_action = QAction(self.i18n.t("menu.settings"), self)
        self._settings_action.setShortcut("Ctrl+,")
        self._settings_action.triggered.connect(self._open_settings)
        menubar.addAction(self._settings_action)

        # ── Menu: Help ──
        self._help_menu = menubar.addMenu(self.i18n.t("menu.help.title"))

        self._guide_action = QAction(self.i18n.t("menu.help.guide"), self)
        self._guide_action.triggered.connect(self._show_interaction_guide)
        self._help_menu.addAction(self._guide_action)

        self._about_action = QAction(self.i18n.t("menu.help.about"), self)
        self._about_action.triggered.connect(self._show_about)
        self._help_menu.addAction(self._about_action)

    def _setup_central(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(10, 10, 10, 10)

        theme = self.config.get("ui", {}).get("theme", "light")
        self.chat = ChatWidget(i18n=self.i18n, theme=theme)
        layout.addWidget(self.chat, stretch=1)

        input_layout = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText(self.i18n.t("chat.input_placeholder"))
        self.input.setToolTip(self.i18n.t("chat.commands_tooltip"))
        self.input.returnPressed.connect(self._send_message)
        input_layout.addWidget(self.input, stretch=1)

        self.send_btn = QPushButton(self.i18n.t("chat.send_button"))
        self.send_btn.clicked.connect(self._send_message)
        input_layout.addWidget(self.send_btn)
        self._fix_send_button_width()

        layout.addLayout(input_layout)

    def _fix_send_button_width(self):
        """Da al boton de enviar un ancho fijo, el de su texto mas ancho.

        El boton pasa a "Pensando..." mientras llega la respuesta: si el
        ancho lo decide el texto, el input de al lado se encoge y ensancha
        a cada mensaje. Se mide el mas ancho de los dos textos y se aplica
        como ancho minimo y fijo.
        """
        metrics = QFontMetrics(self.send_btn.font())
        texts = (self.i18n.t("chat.send_button"), self.i18n.t("chat.thinking"))
        widest = max(metrics.horizontalAdvance(text) for text in texts)
        # ``padding: 7px 18px`` del QSS + holgura para el borde redondeado.
        width = max(70, widest + 36 + 4)
        self.send_btn.setFixedWidth(width)

    def _setup_status_bar(self):
        self.status = QStatusBar()
        self.setStatusBar(self.status)

        self._status_icons_enabled = bool(
            self.config.get("ui", {}).get("status_icons", False)
        )

        self.mood_label = QLabel("")
        self.mood_label.setStyleSheet("padding-right: 8px;")
        self.status.addWidget(self.mood_label, stretch=1)

        self._provider_label = QLabel("")
        self._provider_label.setStyleSheet("padding-left: 4px; padding-right: 8px;")
        self.status.addPermanentWidget(self._provider_label)
        self._update_provider_status()

        self._mode_label = QLabel("")
        self._mode_label.setStyleSheet("padding-left: 4px;")
        self.status.addPermanentWidget(self._mode_label)

        self._update_status_message()

    def set_status_icons_enabled(self, enabled: bool):
        """Activa o desactiva en caliente los iconos de la barra de estado.

        Lo llama el dialogo de Ajustes al guardar Apariencia, para que el
        cambio se vea sin reiniciar la aplicacion.
        """
        self._status_icons_enabled = bool(enabled)
        self._update_status_message()

    def _tr(self, key: str, fallback: str, **kwargs) -> str:
        text = self.i18n.t(key, **kwargs)
        if text != key:
            return text
        return fallback.format(**kwargs) if kwargs else fallback

    def _provider_info(self):
        if self.provider_runtime is not None:
            try:
                return self.provider_runtime.describe()
            except Exception:
                logger.debug("Could not describe active provider", exc_info=True)
        return build_provider_info(self.config)

    def _provider_name(self, provider_id: str) -> str:
        fallback = get_provider_label(provider_id)
        return self._tr(f"providers.{provider_id}", fallback)

    def _provider_tooltip(self, info) -> str:
        lines = [
            self._tr(
                "providers.tooltip_provider",
                "Provider: {value}",
                value=self._provider_name(info.kind),
            ),
            self._tr(
                "providers.tooltip_model",
                "Model: {value}",
                value=info.model or "-",
            ),
        ]
        if info.endpoint:
            lines.append(
                self._tr(
                    "providers.tooltip_endpoint",
                    "Endpoint: {value}",
                    value=info.endpoint,
                )
            )
        temperature = (
            self._tr("providers.temperature_default", "Provider default")
            if info.temperature is None
            else f"{info.temperature:g}"
        )
        context = (
            self._tr("providers.context_managed", "Managed by provider")
            if info.context_length is None
            else str(info.context_length)
        )
        if info.available is True:
            availability = self._tr("providers.available", "Available")
        elif info.available is False:
            availability = self._tr("providers.unavailable", "Unavailable")
        else:
            availability = self._tr("providers.checking", "Not checked yet")
        lines.extend([
            self._tr(
                "providers.tooltip_temperature",
                "Temperature: {value}",
                value=temperature,
            ),
            self._tr(
                "providers.tooltip_context",
                "Context: {value}",
                value=context,
            ),
            self._tr(
                "providers.tooltip_status",
                "Status: {value}",
                value=availability,
            ),
        ])
        return "\n".join(lines)

    def _update_provider_status(self):
        if not hasattr(self, "_provider_label"):
            return
        info = self._provider_info()
        provider_name = self._provider_name(info.kind)
        text = self._tr(
            "status.provider_indicator",
            "{provider} · {model}",
            provider=provider_name,
            model=info.model or "-",
        )
        self._provider_label.setText(text)
        self._provider_label.setToolTip(self._provider_tooltip(info))

    def _on_provider_changed(self, info=None):
        self._update_provider_status()
        runtime = self.provider_runtime
        if runtime is None:
            return

        def _check():
            try:
                runtime.is_available()
            except Exception:
                logger.debug("Provider availability check failed", exc_info=True)

        # El estado se refresca en el siguiente tick del temporizador de la
        # barra de estado; no se emiten senales Qt desde un hilo Python.
        threading.Thread(target=_check, daemon=True).start()

    def _update_status_message(self):
        if not self.state_manager:
            return
        state = self.state_manager.get_state()
        name = self.config["personality"]["name"]
        idle_sec = 0
        if self.event_monitor:
            try:
                snap = self.event_monitor.get_latest()
                if snap:
                    idle_sec = snap.get("idle_time_seconds", 0)
            except Exception:
                pass

        sleep_timeout = self.config.get("ui", {}).get("sleep_timeout_seconds", 300)
        if idle_sec > sleep_timeout:
            status_key = "sleeping"
            msg = self.i18n.t("status.sleeping", name=name)
        elif state["connection"] < 0.2:
            status_key = "distant"
            msg = self.i18n.t("status.distant", name=name)
        elif state["energy"] < 0.3:
            status_key = "tired"
            msg = self.i18n.t("status.tired", name=name)
        elif state["happiness"] > 0.8:
            status_key = "radiant"
            msg = self.i18n.t("status.radiant", name=name)
        elif state["curiosity"] > 0.7:
            status_key = "curious"
            msg = self.i18n.t("status.curious", name=name)
        else:
            status_key = "listening"
            msg = self.i18n.t("status.listening", name=name)

        # Sin iconos activados el texto es exactamente el de antes: ni un
        # espacio inicial que desalinee la barra.
        icon_prefix = icons.status_icon(status_key) if self._status_icons_enabled else ""
        self.mood_label.setText(f"{icon_prefix} {msg}" if icon_prefix else msg)
        tooltip_lines = [
            self.i18n.t(f"status.mood_{key}", value=state[key])
            for key in ("happiness", "energy", "curiosity", "closeness", "connection")
        ]
        if self.profile_manager is not None:
            try:
                profile = self.profile_manager.get_profile(
                    self.profile_manager.get_active_user_id()
                ) or {}
                profile_name = (
                    profile.get("preferred_name")
                    or profile.get("display_name")
                    or ""
                ).strip()
                if profile_name:
                    tooltip_lines.append(
                        self.i18n.t("status.active_profile", name=profile_name)
                    )
            except Exception:
                pass
        self.mood_label.setToolTip("\n".join(tooltip_lines))
        self._update_provider_status()

        if self.proactive_engine:
            try:
                enabled = self.proactive_engine.policy.is_enabled()
                focus = self.proactive_engine.policy.focus_mode
                if focus:
                    mode_key = "focus"
                    mode_text = self.i18n.t("status.focus_mode_indicator")
                elif not enabled:
                    mode_key = "dnd"
                    mode_text = self.i18n.t("status.dnd_mode_indicator")
                else:
                    mode_key = "proactive"
                    mode_text = ""
                mode_icon = (
                    icons.icon("mode", mode_key) if self._status_icons_enabled else ""
                )
                self._mode_label.setText(f"{mode_icon} {mode_text}".strip()
                                         if mode_icon else mode_text)
            except Exception:
                pass

    def _start_timers(self):
        self.status_timer = QTimer()
        self.status_timer.timeout.connect(self._update_status_message)
        self.status_timer.start(5000)

    def add_system_message(self, text: str):
        # La respuesta (o el error) ya está: se retira "escribiendo...".
        self.chat.set_typing(False)
        self.chat.add_message("system", text)

    def add_user_message(self, text: str):
        self.chat.add_message("user", text)

    def add_assistant_message(self, text: str):
        self.chat.set_typing(False)
        self.chat.add_message("assistant", text)

    def _send_message(self):
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self.add_user_message(text)

        if text.startswith("/"):
            self._handle_command(text)
        else:
            self._handle_chat(text)

    def _handle_command(self, cmd: str):
        try:
            msg, continue_loop = handle_command(
                cmd,
                self.memory_manager,
                self.config,
                self.event_monitor,
                self.context_builder,
                self.proactive_engine,
                self.state_manager,
                i18n=self.i18n,
                overlay=self.overlay,
            )
            if msg:
                self.add_assistant_message(msg)
            if not continue_loop:
                self.close()
        except Exception as e:
            logger.error(f"Command error: {e}", exc_info=True)
            self.add_system_message(self.i18n.t("chat.error_prefix", error=str(e)))

    def process_command(self, cmd: str):
        try:
            msg, continue_loop = handle_command(
                cmd, self.memory_manager, self.config,
                self.event_monitor, self.context_builder,
                self.proactive_engine, self.state_manager,
                i18n=self.i18n, overlay=self.overlay,
            )
            if msg:
                self.add_assistant_message(msg)
            if not continue_loop:
                self.close()
            return msg
        except Exception as e:
            logger.error(f"Command error: {e}", exc_info=True)
            self.add_system_message(self.i18n.t("chat.error_prefix", error=str(e)))
            return None

    def _handle_chat(self, text: str):
        if self.proactive_engine:
            self.proactive_engine.note_user_message()
        if self.overlay:
            self.overlay.show_bubble_thinking()

        def do_chat():
            try:
                response = self.engine.chat(text)
                self._assistant_message_signal.emit(response)
                if self.overlay:
                    self.overlay._bubble_text_signal.emit(response, True)
                    self.overlay._assistant_response_signal.emit(response)
            except Exception as e:
                logger.error(f"Chat error: {e}", exc_info=True)
                self._system_message_signal.emit(self.i18n.t("chat.error_prefix", error=str(e)))
                if self.overlay:
                    self.overlay._bubble_text_signal.emit(
                        self.i18n.t("chat.error_prefix", error=str(e)), False
                    )

        self.send_btn.setEnabled(False)
        self.send_btn.setText(self.i18n.t("chat.thinking"))
        self.input.setEnabled(False)
        # Indicador de espera en el propio registro del chat; se retira en
        # add_assistant_message / add_system_message (éxito o error).
        self.chat.set_typing(True)

        if self._chat_poller:
            self._chat_poller.stop()
        self._chat_poller = QTimer(self)
        self._chat_poller.setSingleShot(False)
        t = threading.Thread(target=do_chat, daemon=True)
        t.start()

        def poll():
            if not t.is_alive():
                self._chat_poller.stop()
                self._chat_poller = None
                self.send_btn.setText(self.i18n.t("chat.send_button"))
                self.send_btn.setEnabled(True)
                self.input.setEnabled(True)
                self.input.setFocus()

        self._chat_poller.timeout.connect(poll)
        self._chat_poller.start(100)

    def open_notes(self):
        dialog = NotesDialog(self.memory_manager, self, self.i18n, styles=self._styles)
        dialog.exec()

    def open_reminders(self):
        dialog = RemindersDialog(self.memory_manager, self, self.i18n, styles=self._styles)
        dialog.exec()

    def _open_memories(self):
        dialog = MemoriesDialog(self.memory_manager, self, self.i18n, styles=self._styles)
        dialog.exec()

    def _open_profiles(self):
        if self.profile_manager is None:
            return
        if self._chat_poller is not None:
            self.add_system_message(self.i18n.t("dialogs.profiles.wait_for_reply"))
            return
        dialog = ProfilesDialog(
            self.profile_manager, self, self.i18n, styles=self._styles
        )
        dialog.exec()
        if dialog.switched:
            self.chat.clear()
            profile = self.profile_manager.get_profile(
                self.profile_manager.get_active_user_id()
            ) or {}
            self.add_system_message(
                self.i18n.t(
                    "dialogs.profiles.switched",
                    name=profile.get("display_name", "User"),
                )
            )
            self._update_status_message()

    def _open_settings(self):
        if hasattr(self, '_settings_dialog') and self._settings_dialog and self._settings_dialog.isVisible():
            self._settings_dialog.raise_()
            self._settings_dialog.activateWindow()
            return
        dialog = SettingsDialog(self.config, self.proactive_engine, self, self.i18n,
                                styles=self._styles,
                                context_manager=self.overlay.context_manager if self.overlay else None,
                                provider_runtime=self.provider_runtime,
                                memory_manager=self.memory_manager)
        dialog.sprite_changed.connect(self.reload_sprite)
        dialog.language_changed.connect(self._apply_language)
        dialog.character_changed.connect(self._apply_character_name)
        dialog.provider_changed.connect(self._on_provider_changed)
        dialog.finished.connect(lambda: self._on_settings_closed(dialog))
        self._settings_dialog = dialog
        dialog.show()

    def _on_settings_closed(self, dialog):
        if hasattr(self, '_settings_dialog') and self._settings_dialog is dialog:
            self._settings_dialog = None
        self._apply_character_name()
        self._sync_sitting_suppression()

    def _apply_character_name(self, name=None):
        name = name or self.config.get("personality", {}).get("name", "Tomo")
        self.config.setdefault("personality", {})["name"] = name
        self.setWindowTitle(self.i18n.t("app.title", name=name))
        if hasattr(self, "_char_menu"):
            self._char_menu.setTitle(name)
        self._update_status_message()

    def _show_about(self):
        info = self._provider_info()
        QMessageBox.about(
            self,
            self.i18n.t("app.about_title"),
            f"<h3>TomoDesk v{__version__}</h3>"
            f"<p>{self.i18n.t('app.about_text', name=self.config['personality']['name'], model=info.model or self.config.get('llm', {}).get('model', ''), version=__version__)}</p>"
            f"<p>{self.i18n.t('app.about_provider', provider=self._provider_name(info.kind))}</p>"
            f"<hr><p><small>{self.i18n.t('app.about_powered_by')}</small></p>"
            f"<p><small>{self.i18n.t('app.model_license_note')}</small></p>",
        )

    def _toggle_overlay(self):
        if not self.overlay:
            return
        visible = not self.overlay.isVisible()
        self.overlay.setVisible(visible)
        self.toggle_overlay_action.setText(
            self.i18n.t("menu.char.show_overlay")
        )
        self._update_status_message()

    def _toggle_focus(self, checked: bool):
        if self.proactive_engine:
            self.proactive_engine.policy.set_focus_mode(checked)
        self._sync_sitting_suppression()
        self._update_status_message()

    def _sync_sitting_suppression(self):
        """Suspend sitting while focus or DND mode is active."""
        if not self.overlay:
            return
        policy = getattr(self.proactive_engine, "policy", None)
        suppress = bool(
            policy and (getattr(policy, "_focus_mode", False)
                        or getattr(policy, "_dnd_mode", False))
        )
        self.overlay.set_focus_mode(suppress)

    def _show_interaction_guide(self):
        msg = (
            f"<b>{self.i18n.t('hints.drag')}</b><br><br>"
            f"<b>{self.i18n.t('hints.click')}</b><br><br>"
            f"<b>{self.i18n.t('hints.double_click')}</b><br><br>"
            f"<b>{self.i18n.t('hints.right_click')}</b><br><br>"
            f"<b>{self.i18n.t('hints.bubble_click')}</b>"
        )
        QMessageBox.information(
            self,
            self.i18n.t("menu.help.guide"),
            msg,
        )

    def play_tutorial(self) -> None:
        """Replay the onboarding hints anchored to the overlay.

        Settings calls this from "Play initial tutorial". The hints are
        shown one at a time over the overlay so the user sees where to
        interact, instead of reading a static dialog.
        """
        if self.overlay is None:
            self._show_interaction_guide()
            return

        hint_manager = getattr(self.overlay, "hint_manager", None)
        if hint_manager is None:
            self._show_interaction_guide()
            return

        hint_manager.reset_hints()
        if not self.overlay.isVisible():
            self._toggle_overlay()

        center = self.overlay.mapToGlobal(self.overlay.rect().center())

        def _step(delay: int, show) -> None:
            QTimer.singleShot(delay, lambda: show(center, self.overlay))

        _step(0, hint_manager.show_drag_hint)
        _step(3500, hint_manager.show_click_hint)
        _step(7000, hint_manager.show_double_click_hint)
        _step(10500, hint_manager.show_right_click_hint)
        _step(14000, hint_manager.show_bubble_click_hint)
        logger.info("Tutorial replayed")

    def _clear_chat(self):
        self.chat.set_typing(False)
        self.chat.clear()
        self.memory_manager.clear_short_term()
        self.add_system_message(self.i18n.t("chat.clear_system_msg"))

    def _apply_language(self):
        name = self.config["personality"]["name"]
        self.setWindowTitle(self.i18n.t("app.title", name=name))
        self.input.setPlaceholderText(self.i18n.t("chat.input_placeholder"))
        self.input.setToolTip(self.i18n.t("chat.commands_tooltip"))
        self.send_btn.setText(self.i18n.t("chat.send_button"))
        self._fix_send_button_width()
        self.toggle_overlay_action.setText(self.i18n.t("menu.char.show_overlay"))
        self.focus_mode_action.setText(self.i18n.t("menu.char.focus_mode"))
        self._clear_chat_action.setText(self.i18n.t("menu.char.clear_chat"))
        self._exit_action.setText(self.i18n.t("menu.char.exit"))
        self._char_menu.setTitle(name)
        self._conv_menu.setTitle(self.i18n.t("menu.conversation.title"))
        self._notes_action.setText(self.i18n.t("menu.conversation.notes"))
        self._reminders_action.setText(self.i18n.t("menu.conversation.reminders"))
        self._episodic_action.setText(self.i18n.t("menu.conversation.episodic"))
        self._profile_action.setText(self.i18n.t("menu.profile"))
        self._settings_action.setText(self.i18n.t("menu.settings"))
        self._help_menu.setTitle(self.i18n.t("menu.help.title"))
        self._guide_action.setText(self.i18n.t("menu.help.guide"))
        self._about_action.setText(self.i18n.t("menu.help.about"))
        self._update_provider_status()
        self._update_status_message()

    def showEvent(self, event):
        """Centra la ventana solo en su primera aparicion (``Design.md`` §5.3).

        En reaperturas posteriores (restaurar desde la bandeja, volver a
        mostrar tras cerrar) se respeta la posicion que haya dejado el
        usuario. ``availableGeometry`` evita solapar la barra de tareas.
        """
        super().showEvent(event)
        if self._positioned:
            return
        self._positioned = True

        screen = QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        self.move(
            area.x() + (area.width() - self.width()) // 2,
            area.y() + (area.height() - self.height()) // 2,
        )

    def _save_geometry(self) -> None:
        """Persiste posicion y tamano de la ventana como texto (base64).

        ``saveGeometry()`` devuelve un ``QByteArray`` binario: se codifica en
        base64 para poder guardarlo en la tabla de preferencias, que solo
        admite texto. Nunca lanza: perder la geometria no debe impedir cerrar
        la aplicacion.
        """
        # Sin centrar todavia (o minimizada) la geometria no representa lo que
        # el usuario eligio: guardarla impediria el centrado de la primera
        # aparicion en el proximo arranque.
        if not self._positioned or self.isMinimized():
            return
        try:
            encoded = base64.b64encode(bytes(self.saveGeometry())).decode("ascii")
            self.memory_manager.set_preference(_WINDOW_GEOMETRY_KEY, encoded)
            logger.debug("Saved main window geometry")
        except Exception:
            logger.debug("Failed to save main window geometry", exc_info=True)

    def _restore_geometry(self) -> None:
        """Restaura la geometria guardada, si existe y es valida.

        Solo cuando Qt acepta los datos se marca ``_positioned``, de modo que
        ``showEvent`` respeta la posicion del usuario en lugar de volver a
        centrar. Sin preferencia o con datos corruptos se mantiene el centrado
        de la primera aparicion.
        """
        try:
            stored = self.memory_manager.get_preference(_WINDOW_GEOMETRY_KEY)
            if not stored:
                return
            data = QByteArray(base64.b64decode(stored, validate=True))
            if self.restoreGeometry(data):
                self._positioned = True
                logger.debug("Restored main window geometry")
            else:
                logger.debug("Stored main window geometry was rejected by Qt")
        except Exception:
            logger.debug("Failed to restore main window geometry", exc_info=True)

    def closeEvent(self, event):
        self._save_geometry()
        if self._quit_on_close:
            logger.info("Main window closing permanently")
            event.accept()
        else:
            logger.info("Hiding to system tray")
            self.hide()
            event.ignore()

    def reload_sprite(self, sprite_name: str = None):
        if self.overlay:
            self.overlay.reload_sprite(sprite_name)

    def apply_theme(self, theme_name: str, character_size: int | None = None):
        styles = get_style_set(theme_name)
        self._styles = styles
        self.setStyleSheet(styles["main"])
        if hasattr(self, "chat") and hasattr(self.chat, "set_theme"):
            self.chat.set_theme(theme_name)
        if character_size is None:
            character_size = self.config.get("ui", {}).get("character_size", 150)
        if self.overlay:
            self.overlay.apply_theme(theme_name)
            self.overlay.set_character_size(character_size)
        if hasattr(self, '_tray_icon'):
            self._tray_icon.set_menu_style(styles["overlay_menu"])

    def quit_application(self):
        self._save_geometry()
        self._quit_on_close = True
        QApplication.quit()
