import atexit
import os
import subprocess
import sys
import threading
import logging
import argparse
from pathlib import Path

os.environ["QT_LOGGING_RULES"] = "qt.qpa.window=false"

from concurrent.futures import ThreadPoolExecutor

from src.config import paths

logger = logging.getLogger(__name__)


def _init_i18n(config):
    from src.config.i18n import I18nManager
    i = I18nManager(str(paths.resolve(config, "paths", "locales")), default_lang="en")
    ui = config.get("ui", {})
    configured = ui.get("language", "auto")
    if ui.get("language_set"):
        lang = i.detect_language(configured)
    else:
        lang = i.detect_language("auto")
    i.set_language(lang)
    return i


def _init_db(config):
    from src.memory.database import DatabaseManager
    db = DatabaseManager(str(paths.resolve(config, "database", "sqlite_path")))
    db.initialize()
    return db


def _init_chroma(config):
    from src.memory.chroma_manager import ChromaManager
    cm = ChromaManager(
        str(paths.resolve(config, "memory", "chroma_persist_path")),
        config["memory"]["embedding_model"],
    )
    cm.initialize()
    return cm


def _init_pack_manager(config):
    from src.personality.personality_pack import PersonalityPackManager
    bundled = paths.bundled_defaults_dir("data", "personality_packs")
    pm = PersonalityPackManager(
        str(paths.resolve(config, "personality_packs", "directory")),
        bundled_dir=str(bundled) if bundled else None,
    )
    pm.scan_packs()
    pk = config.get("personality_packs", {})
    active_pack = pk.get("active_pack")
    enabled = bool(pk.get("enabled", False))
    if enabled and active_pack:
        pm.set_active_pack(active_pack)
        key = pm.resolve_pack(active_pack)
        if key:
            config.setdefault("personality", {})["name"] = pm.get_character_name(key)
    else:
        pm.set_active_pack(None)
    return pm


def _init_event_monitor(memory_manager, config, state_manager):
    from src.core.events import EventMonitor
    em = EventMonitor(memory_manager, config, poll_interval=2.0)
    em.set_state_manager(state_manager)
    # start() lo invoca _start_background_monitors cuando todo esta cableado
    return em


def _init_reminder_checker(memory_manager, config):
    from src.system.reminder_checker import ReminderChecker
    rc = ReminderChecker(memory_manager, config, check_interval=30.0)
    # start() lo invoca _start_background_monitors cuando todo esta cableado
    return rc


def _initialize(config):
    global _db_manager
    paths.ensure_user_dirs()
    from src.memory.memory import MemoryManager
    from src.core.profiles import ProfileManager
    from src.core.state import StateManager
    from src.core.input_activity import InputActivityTracker
    from src.llm.proactive_policy import ProactivePolicy
    from src.personality.comment_loader import CommentLoader
    from src.core.context import ContextBuilder
    from src.llm.proactive_engine import ProactiveEngine
    from src.llm.prompts import PromptBuilder
    from src.llm.provider_runtime import ProviderRuntime
    from src.memory.episodic_summarizer import EpisodicSummarizer
    from src.core.conversation import ConversationEngine

    with ThreadPoolExecutor(max_workers=5) as pool:
        fut_i18n = pool.submit(_init_i18n, config)
        fut_db = pool.submit(_init_db, config)
        fut_chroma = pool.submit(_init_chroma, config)
        fut_pack = pool.submit(_init_pack_manager, config)

    i18n = fut_i18n.result()
    db_manager = fut_db.result()
    _db_manager = db_manager
    atexit.register(_close_db)
    chroma_manager = fut_chroma.result()

    profile_store = ProfileManager(db_manager)
    try:
        active_user_id = profile_store.get_active_user_id()
    except Exception:
        logger.exception("Could not resolve active profile; using default")
        active_user_id = "default"

    memory_manager = MemoryManager(db_manager, chroma_manager, config)
    if hasattr(memory_manager, "set_user"):
        memory_manager.set_user(active_user_id)

    state_manager = StateManager(config)
    state_manager.load_from_preferences(memory_manager)
    if hasattr(state_manager, "bind_persistence"):
        state_manager.bind_persistence(memory_manager)
    profile_manager = ProfileManager(db_manager, memory_manager, state_manager)

    pack_manager = fut_pack.result()
    proactive_policy = ProactivePolicy(config)
    try:
        from src.platform import get_platform

        platform = get_platform()
        capabilities = platform.capabilities()
        proactive_policy.set_input_tracker(
            InputActivityTracker(
                platform.get_idle_time_ms,
                available=bool(capabilities.idle_time),
            )
        )
    except Exception:
        logger.debug("Input activity tracking unavailable", exc_info=True)

    comment_loader = CommentLoader(
        str(paths.resolve(config, "paths", "comments_yaml")),
        i18n=i18n,
    )

    from src.config.credentials import CredentialManager
    _creds = CredentialManager()
    _api_key = _creds.get_secret("llm_api_key") or config.get("llm", {}).get("api_key")

    # Parallel phase 2: components that depend only on memory_manager
    with ThreadPoolExecutor(max_workers=3) as pool:
        fut_events = pool.submit(_init_event_monitor, memory_manager, config, state_manager)
        fut_reminder = pool.submit(_init_reminder_checker, memory_manager, config)
        fut_provider = pool.submit(ProviderRuntime, config, _api_key)

    event_monitor = fut_events.result()
    reminder_checker = fut_reminder.result()
    provider_runtime = fut_provider.result()
    provider = provider_runtime

    context_builder = ContextBuilder(config, memory_manager, event_monitor=event_monitor)

    prompt_builder = PromptBuilder(
        config, context_builder, memory_manager, i18n=i18n,
        provider_runtime=provider_runtime, profile_manager=profile_manager,
    )

    episodic_summarizer = EpisodicSummarizer(memory_manager, provider, config)
    engine = ConversationEngine(
        provider, prompt_builder, memory_manager, config,
        state_manager=state_manager, episodic_summarizer=episodic_summarizer,
    )

    proactive_engine = ProactiveEngine(
        comment_loader, proactive_policy, memory_manager, config,
        pack_manager=pack_manager, prompt_builder=prompt_builder,
        provider=provider, state_manager=state_manager,
    )
    event_monitor.set_trigger_callback(proactive_engine.handle_trigger)

    deps = {
        "config": config,
        "memory_manager": memory_manager,
        "state_manager": state_manager,
        "profile_manager": profile_manager,
        "event_monitor": event_monitor,
        "reminder_checker": reminder_checker,
        "context_builder": context_builder,
        "proactive_engine": proactive_engine,
        "engine": engine,
        "provider_runtime": provider_runtime,
        "i18n": i18n,
    }
    _validate_run_deps(deps)

    # Los monitores no arrancan aqui: run_cli / _on_init_complete cablean los
    # callbacks de entrega y el overlay antes de llamar a
    # _start_background_monitors. Si arrancaran antes, los triggers y
    # recordatorios se consumirian sin poder entregarse.

    return deps


def _start_background_monitors(deps: dict) -> None:
    """Arranca los monitores ya con sus callbacks y el overlay listos."""
    for name in ("event_monitor", "reminder_checker"):
        service = deps.get(name)
        if service is not None and hasattr(service, "start"):
            service.start()
    proactive_engine = deps.get("proactive_engine")
    if proactive_engine is not None:
        start_timer = getattr(proactive_engine, "start_random_timer", None)
        if callable(start_timer):
            start_timer()


_REQUIRED_RUN_KEYS: set = {
    "config", "memory_manager", "state_manager", "profile_manager",
    "event_monitor", "reminder_checker", "context_builder",
    "proactive_engine", "engine", "provider_runtime", "i18n",
}


def _validate_run_deps(deps: dict) -> None:
    missing = _REQUIRED_RUN_KEYS - deps.keys()
    if missing:
        raise KeyError(f"Missing required dependencies: {missing}")
    extra = deps.keys() - _REQUIRED_RUN_KEYS
    if extra:
        raise KeyError(f"Unexpected dependencies: {extra}")


def _provider_label(config) -> str:
    """Etiqueta legible del proveedor para mensajes de error."""
    provider = config.get("llm", {}).get("provider", "ollama")
    if provider == "ollama":
        return f"Ollama at {config['llm'].get('endpoint', 'http://localhost:11434')}"
    if provider == "openai_compatible":
        return f"OpenAI-compatible endpoint at {config['llm'].get('endpoint', '')}"
    if provider == "llama_cpp":
        from src.config import paths
        from src.llm.llama_cpp import is_llama_cpp_available

        if paths.is_frozen() and not is_llama_cpp_available():
            return (
                "llama.cpp (local model), but this build does not include the "
                "local AI engine. Switch to Ollama or an external API in "
                "Settings"
            )
        return (
            "llama.cpp (local model). Check that the local AI engine is "
            "installed and the GGUF is downloaded (/model status)"
        )
    return provider


def _check_provider(engine, state_manager, memory_manager, proactive_engine, reminder_checker, event_monitor):
    if engine.check_availability():
        return True
    state_manager.save_to_preferences(memory_manager)
    proactive_engine.stop_random_timer()
    reminder_checker.stop()
    event_monitor.stop()
    return False


class _ShutdownState:
    """One-shot flags for the shutdown work.

    Kept out of ``deps`` on purpose: ``deps`` is validated against
    ``_REQUIRED_RUN_KEYS`` and later splatted into ``MainWindow(**deps)``,
    so extra keys would break the constructor.
    """

    __slots__ = ("summary_started", "prefs_saved")

    def __init__(self) -> None:
        self.summary_started = False
        self.prefs_saved = False


def _graceful_shutdown(deps: dict, state: _ShutdownState | None = None) -> None:
    """Stop the background services and persist the emotional state.

    Safe to call more than once: ``state`` guards the summary and the
    preference save so a double shutdown does not repeat them.
    """
    if state is None:
        state = _ShutdownState()

    stops = [
        ("proactive_engine", "stop_random_timer"),
        ("reminder_checker", "stop"),
        ("event_monitor", "stop"),
    ]
    for name, method in stops:
        obj = deps.get(name)
        if obj is not None and hasattr(obj, method):
            try:
                getattr(obj, method)()
            except Exception:
                logger.exception("Failed to stop %s during shutdown", name)

    if not state.summary_started:
        state.summary_started = True
        engine = deps.get("engine")
        if engine is not None and hasattr(engine, "summarize_session"):
            summarize_thread = threading.Thread(
                target=engine.summarize_session, daemon=True
            )
            summarize_thread.start()
            summarize_thread.join(timeout=0.5)

    state_manager = deps.get("state_manager")
    memory_manager = deps.get("memory_manager")
    if (
        state_manager is not None
        and memory_manager is not None
        and not state.prefs_saved
    ):
        try:
            state_manager.save_to_preferences(memory_manager)
            state.prefs_saved = True
        except Exception:
            logger.exception("Failed to save preferences during shutdown")


def _show_splash():
    from PySide6.QtWidgets import QApplication, QSplashScreen
    from PySide6.QtGui import QPainter, QColor, QFont, QFontMetrics, QPixmap
    from PySide6.QtCore import Qt
    pix = QPixmap(320, 140)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(30, 30, 46, 220))
    p.setPen(QColor(137, 180, 250, 100))
    p.drawRoundedRect(1, 1, 318, 138, 16, 16)
    p.setPen(QColor("#cdd6f4"))
    p.setFont(QFont("Segoe UI", 18, QFont.Bold))
    fm = QFontMetrics(p.font())
    t1 = "TomoDesk"
    t2 = "Cargando..."
    r1 = fm.boundingRect(pix.rect(), Qt.AlignCenter, t1)
    p.drawText(pix.rect().adjusted(0, -12, 0, 0), Qt.AlignCenter, t1)
    p.setFont(QFont("Segoe UI", 13))
    p.setPen(QColor("#a6adc8"))
    p.drawText(pix.rect().adjusted(0, 16, 0, 0), Qt.AlignCenter, t2)
    p.end()
    splash = QSplashScreen(pix, Qt.FramelessWindowHint)
    splash.setAttribute(Qt.WA_TranslucentBackground)
    screen = QApplication.primaryScreen().geometry()
    splash.move(screen.center().x() - 160, screen.center().y() - 70)
    splash.show()
    QApplication.processEvents()
    return splash


def _build_init_worker_class():
    """QThread de inicializacion, construido solo cuando hay GUI.

    Importar PySide6 a nivel de modulo impediria ejecutar el modo CLI en
    un equipo sin stack grafico.
    """
    from PySide6.QtCore import QThread, Signal

    class _InitWorker(QThread):
        finished = Signal(dict)
        error = Signal(str)

        def __init__(self, config, parent=None):
            super().__init__(parent)
            self._config = config

        def run(self):
            try:
                deps = _initialize(self._config)
            except Exception as e:
                logger.exception("Initialization failed")
                self.error.emit(str(e))
                return
            self.finished.emit(deps)

    return _InitWorker


def run_gui(config):
    lock_path = _acquire_single_instance_lock()
    if lock_path is None:
        logger.warning("Another TomoDesk instance is already running; not starting a second one")
        print("TomoDesk is already running.")
        return

    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QIcon

    app = QApplication(sys.argv)
    icon_path = paths.resource_dir() / "tomodesk.png"
    if not icon_path.exists():
        icon_path = Path(__file__).parent / "build" / "assets" / "tomodesk.png"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    splash = _show_splash()

    from src.gui.styles.styles import get_style_set

    theme = config.get("ui", {}).get("theme", "light")
    app.setStyleSheet(get_style_set(theme)["main"])

    _restart_pending = False
    deps_ref = {"deps": None}
    shutdown_state = _ShutdownState()

    def _on_init_error(message: str):
        """Initialization blew up: close the splash and tell the user why."""
        try:
            splash.close()
        except Exception:
            logger.warning("Could not close splash after init error", exc_info=True)
        logger.error(f"Initialization failed: {message}")
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(
            None,
            "TomoDesk",
            f"Could not start TomoDesk:\n\n{message}\n\n"
            f"Check the logs for details.",
        )
        from PySide6.QtCore import QCoreApplication
        QCoreApplication.quit()

    def _on_init_complete(deps):
        nonlocal _restart_pending
        deps_ref["deps"] = deps
        splash.close()
        engine = deps["engine"]
        i18n = deps["i18n"]
        provider_runtime = deps.get("provider_runtime")

        from src.config.config import is_setup_completed
        if not is_setup_completed(config):
            from src.gui.windows.setup_wizard import SetupWizard
            wizard = SetupWizard(
                config, i18n=i18n, provider_runtime=provider_runtime
            )
            wizard.exec()

        overlay_ref = {"overlay": None}

        def on_proactive_comment(comment: str, trigger_type: str):
            ov = overlay_ref["overlay"]
            if ov:
                ov._bubble_text_signal.emit(comment, False)

        deps["proactive_engine"].set_delivery_callback(on_proactive_comment)

        def on_reminder(message: str):
            print(f"\n[REMINDER] {message}")
            ov = overlay_ref["overlay"]
            if ov:
                ov._bubble_text_signal.emit(message, False)

        deps["reminder_checker"].set_callback(on_reminder)

        from src.gui.windows.overlay_window import OverlayWindow
        overlay = OverlayWindow(memory_manager=deps["memory_manager"], i18n=i18n, config=config,
                                pack_manager=deps["proactive_engine"].pack_manager,
                                state_manager=deps["state_manager"],
                                event_monitor=deps["event_monitor"])
        overlay_ref["overlay"] = overlay
        _start_background_monitors(deps)

        from src.gui.windows.main_window import MainWindow
        window = MainWindow(**deps, overlay=overlay)
        window.show()

        def _bring_chat_to_front():
            window.setWindowState(window.windowState() & ~Qt.WindowMinimized)
            window.show()
            window.raise_()
            window.activateWindow()
            QTimer.singleShot(100, window.raise_)
            QTimer.singleShot(100, window.activateWindow)

        overlay.set_context_menu_callbacks({
            "chat":      _bring_chat_to_front,
            "notes":     window.open_notes,
            "reminders": window.open_reminders,
            "memories":  window._open_memories,
            "settings":  window._open_settings,
            "exit":      window.quit_application,
        })

        from PySide6.QtCore import QCoreApplication
        def restart_app():
            nonlocal _restart_pending
            _restart_pending = True
            _graceful_shutdown(deps, shutdown_state)
            window._quit_on_close = True
            overlay.close()
            window.close()
            QCoreApplication.quit()
        overlay.restart_requested.connect(restart_app)

        llm_available = False
        def _check_llm_availability():
            nonlocal llm_available
            llm_available = engine.check_availability()
            if hasattr(window, "_provider_status_signal"):
                try:
                    window._provider_status_signal.emit()
                except Exception:
                    pass
            if not llm_available:
                logger.warning("LLM not available. Starting in degraded mode.")
                model_name = config["llm"].get("model", "")
                if provider_runtime is not None:
                    try:
                        model_name = (
                            provider_runtime.describe().model or model_name
                        )
                    except Exception:
                        pass
                window._system_message_signal.emit(
                    i18n.t("status.llm_unavailable", model=model_name)
                )
                deps["state_manager"].save_to_preferences(deps["memory_manager"])
                deps["proactive_engine"].stop_random_timer()
                deps["reminder_checker"].stop()
                deps["event_monitor"].stop()
        threading.Thread(target=_check_llm_availability, daemon=True).start()

        from src.gui.managers.tray_icon import TrayIcon
        from src.gui.styles.styles import get_style_set
        theme = config.get("ui", {}).get("theme", "light")
        window._tray_icon = TrayIcon(window, config, overlay=overlay, i18n=i18n,
                                      menu_style=get_style_set(theme)["overlay_menu"])
        window._tray_icon.restart_requested.connect(restart_app)

        def show_main_window():
            window.setWindowState(window.windowState() & ~Qt.WindowMinimized)
            window.show()
            window.raise_()
            window.activateWindow()
            QTimer.singleShot(100, window.raise_)
            QTimer.singleShot(100, window.activateWindow)

        def exit_app():
            _graceful_shutdown(deps, shutdown_state)
            window._quit_on_close = True
            from PySide6.QtCore import QCoreApplication
            overlay.close()
            window.close()
            QCoreApplication.quit()

        overlay.set_context_menu_callbacks({
            "chat": show_main_window,
            "notes": window.open_notes,
            "reminders": window.open_reminders,
            "memories": window._open_memories,
            "settings": window._open_settings,
            "exit": exit_app,
        })

        def on_overlay_message(user_input: str):
            overlay._bubble_thinking_signal.emit()
            if user_input.startswith("/"):
                window.process_command(user_input)
                overlay._bubble_hide_signal.emit()
            else:
                window.add_user_message(user_input)
                deps["proactive_engine"].note_user_message()

                def _do_overlay_chat():
                    try:
                        response = engine.chat(user_input)
                        overlay._bubble_text_signal.emit(response, True)
                        overlay._assistant_response_signal.emit(response)
                        window._assistant_message_signal.emit(response)
                    except Exception as e:
                        logger.error(f"LLM error: {e}")
                        error_msg = i18n.t("chat.error_prefix", error=str(e))
                        overlay._bubble_text_signal.emit(error_msg, False)
                        window._system_message_signal.emit(error_msg)

                threading.Thread(target=_do_overlay_chat, daemon=True).start()

        overlay.message_sent.connect(on_overlay_message)

        overlay.double_clicked.connect(show_main_window)
        overlay.start_animation()
        overlay.show()

        privacy = config.setdefault("privacy", {})
        if not privacy.get("consent_asked"):
            from PySide6.QtWidgets import QDialog
            from src.config.config import get_config_path, save_config
            from src.gui.windows.privacy_consent import PrivacyConsentDialog
            # El overlay es frameless y siempre encima: colgar el dialogo de
            # el lo deja tapado. Se usa la ventana principal como padre.
            consent = PrivacyConsentDialog(
                parent=window,
                i18n=i18n,
                styles=getattr(window, "_styles", None),
            )
            accepted = consent.exec() == QDialog.Accepted
            privacy["consent_asked"] = True
            privacy["monitor_active_window"] = bool(
                accepted and consent.result_value
            )
            save_config(config, get_config_path())

        deps["proactive_engine"].handle_trigger("session_start")

    worker = _build_init_worker_class()(config)
    worker.finished.connect(_on_init_complete)
    worker.error.connect(_on_init_error)
    worker.start()

    app.setQuitOnLastWindowClosed(False)
    ret = app.exec()
    worker.wait(1000)
    _release_single_instance_lock(lock_path)
    if _restart_pending:
        _restart_process()
    if deps_ref["deps"] is not None:
        _graceful_shutdown(deps_ref["deps"], shutdown_state)
    _close_db()
    os._exit(ret)


def run_cli(config):
    from src.system.commands import handle_command
    deps = _initialize(config)
    engine = deps["engine"]
    memory_manager = deps["memory_manager"]
    state_manager = deps["state_manager"]
    event_monitor = deps["event_monitor"]
    reminder_checker = deps["reminder_checker"]
    context_builder = deps["context_builder"]
    proactive_engine = deps["proactive_engine"]
    i18n = deps["i18n"]

    if not _check_provider(engine, state_manager, memory_manager,
                           proactive_engine, reminder_checker, event_monitor):
        print(f"\n[ERROR] Cannot connect to {_provider_label(config)}")
        print("[ERROR] Make sure the LLM provider is running and the model is available.\n")
        sys.exit(1)

    provider_info = None
    runtime = deps.get("provider_runtime")
    if runtime is not None:
        try:
            provider_info = runtime.describe()
        except Exception:
            provider_info = None

    def on_proactive_comment(comment: str, trigger_type: str):
        print(f"\n[TOMO] {comment}\n> ", end="", flush=True)

    def on_reminder(message: str):
        print(f"\n[REMINDER] {message}\n> ", end="", flush=True)

    proactive_engine.set_delivery_callback(on_proactive_comment)
    reminder_checker.set_callback(on_reminder)
    _start_background_monitors(deps)
    proactive_engine.handle_trigger("session_start")

    logger.info("LLM provider ready. Starting chat...")
    model_label = provider_info.model if provider_info else config["llm"]["model"]
    print(f"\n{'='*50}")
    print(f"  {i18n.t('status.ready_message', name=config['personality']['name'])}")
    if provider_info is not None:
        print("  " + i18n.t(
            "status.provider_indicator",
            provider=provider_info.label,
            model=provider_info.model,
        ))
    print(f"  Model: {model_label}")
    print(i18n.t('commands.help_text'))
    print(f"{'='*50}\n")

    try:
        while True:
            user_input = input("> ").strip()

            if not user_input:
                continue

            if user_input.startswith("/"):
                msg, continue_loop = handle_command(
                    user_input, memory_manager, config, event_monitor, context_builder, proactive_engine, state_manager, i18n=i18n
                )
                if msg:
                    print(f"\n{msg}\n")
                if not continue_loop:
                    break
                continue

            print()
            proactive_engine.note_user_message()
            response = engine.chat(user_input)
            print(f"{config['personality']['name']}: {response}\n")

    except KeyboardInterrupt:
        print("\n\nGoodbye!")

    state_manager.save_to_preferences(memory_manager)
    proactive_engine.stop_random_timer()
    reminder_checker.stop()
    event_monitor.stop()
    _close_db()


_db_manager = None


def _close_db():
    if _db_manager is not None:
        try:
            _db_manager.commit()
            _db_manager.close()
        except Exception:
            pass


def _restart_command():
    """Devuelve (argv, creationflags) para relanzar la app tras un reinicio.

    En modo empaquetado ``sys.argv[0] == sys.executable``, asi que se omiten los
    argumentos de programa para no duplicar la ruta del exe (rompe argparse).
    Los ``creationflags`` los decide el adaptador de plataforma.
    """
    from src.platform import get_platform

    process_args = [
        sys.executable,
        *(sys.argv[1:] if paths.is_frozen() else sys.argv),
    ]
    return process_args, get_platform().popen_creationflags()


def _restart_process() -> None:
    """Lanza una nueva instancia en un proceso separado, fallando sin crashear."""
    try:
        args, flags = _restart_command()
        subprocess.Popen(args, creationflags=flags)
    except Exception:
        logger.exception("Failed to launch restart process")


_LOCK_FILE_NAME = "tomodesk.lock"


def _lock_file_path() -> Path:
    return paths.user_data_dir() / "data" / _LOCK_FILE_NAME


def _lock_owner_pid(lock_path: Path) -> int:
    try:
        return int(lock_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def _pid_alive(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(pid)
    except Exception:
        return False


def _acquire_single_instance_lock():
    """Crea un lock exclusivo con el PID actual.

    Devuelve la ruta del lock, o ``None`` si otra instancia viva lo posee.
    Los locks huerfanos de procesos caidos se recuperan.
    """
    lock_path = _lock_file_path()
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    for _ in range(2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pid = _lock_owner_pid(lock_path)
            if pid and pid != os.getpid() and _pid_alive(pid):
                return None
            try:
                lock_path.unlink()
            except OSError:
                return None
            continue
        except OSError:
            return None
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
        finally:
            os.close(fd)
        return lock_path
    return None


def _release_single_instance_lock(lock_path) -> None:
    if lock_path is None:
        return
    if _lock_owner_pid(lock_path) != os.getpid():
        return
    try:
        lock_path.unlink()
    except OSError:
        pass


def build_argument_parser() -> argparse.ArgumentParser:
    """Parser de argumentos de la CLI."""
    parser = argparse.ArgumentParser(description="TomoDesk - Desktop Companion")
    parser.add_argument("--gui", action="store_true", help="Launch GUI mode")
    parser.add_argument("--cli", action="store_true", help="Launch console/CLI mode (default in source)")
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable DEBUG logs on the console for this run only",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose logs and prompt dumps for this run only",
    )
    return parser


def main(argv=None):
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    from src.config.logging_config import (
        apply_log_level,
        set_console_level_override,
        setup_logging,
    )
    from src.config.runtime_flags import set_debug_prompts_override
    from src.config.config import load_config

    setup_logging()
    config = load_config()

    # Los flags afectan solo a esta sesion: no se escriben en config.yaml.
    if args.debug or args.verbose:
        set_console_level_override("DEBUG")
    else:
        set_console_level_override(None)
    set_debug_prompts_override(True if args.debug else None)
    apply_log_level(config.get("logs", {}).get("level", "INFO"))

    packaged = paths.is_frozen()
    if args.gui or (packaged and not args.cli):
        run_gui(config)
    else:
        run_cli(config)


if __name__ == "__main__":
    main()
