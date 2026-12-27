import logging
import threading
import time
from datetime import datetime
from threading import Lock
from typing import Dict, List, Tuple

from src.platform import get_platform

logger = logging.getLogger(__name__)


def _get_idle_time_ms() -> int:
    """Idle del usuario en ms via el adapter de plataforma; degradado: 0."""
    return get_platform().get_idle_time_ms()


def _minutes_to_seconds(value, default_minutes: float) -> float:
    """Convierte minutos de config a segundos; valores inválidos usan el default."""
    try:
        minutes = float(value)
    except (TypeError, ValueError):
        minutes = float(default_minutes)
    return max(0.0, minutes) * 60.0


def _cpu_percent() -> float:
    """CPU percentage; 0.0 when psutil is missing (never raises)."""
    try:
        import psutil

        return round(psutil.cpu_percent(interval=0), 1)
    except Exception:
        return 0.0


def _ram_percent() -> float:
    """RAM percentage; 0.0 when psutil is missing (never raises)."""
    try:
        import psutil

        return round(psutil.virtual_memory().percent, 1)
    except Exception:
        return 0.0


# Terminos acotados a froneras de palabra para no disparar con substrings
# genericos ("code" tambien coincide con "Unicode", "cmd" con "cmdline").
_MUSIC_TERMS = ("spotify", "youtube music", "itunes", "music")
_CODING_TERMS = (
    "visual studio",
    "visual studio code",
    "vs code",
    "vim",
    "neovim",
    "intellij",
    "pycharm",
    "terminal",
    "command prompt",
)


def _matches_any(window_lower: str, terms: tuple[str, ...]) -> bool:
    """Coincidencia por palabra completa (o prefijo de termino compuesto).

    ``"cmd"`` ya no hace substring sobre ``"cmdline"`` y ``"code"`` no
    coincide con ``"Unicode"``; si acaso, con ``"vs code"``.
    """
    padded = f" {window_lower} "
    for term in terms:
        if f" {term}" in padded:
            return True
    return False


class SystemMonitor:
    def __init__(self, config=None):
        self._config = config

    def poll(self) -> Dict:
        enabled = True
        if self._config:
            enabled = bool(self._config.get("privacy", {}).get("monitor_active_window", True))
        # Con la monitorizacion desactivada no se lee la ventana activa: el
        # titulo puede contener informacion sensible (documentos, URLs, etc.).
        if enabled:
            try:
                info = get_platform().get_active_window()
                active_window = info.title if info else "Unknown"
            except Exception:
                active_window = "Unknown"
        else:
            active_window = "Unknown"

        idle_ms = _get_idle_time_ms()

        return {
            "timestamp": datetime.now().isoformat(),
            "active_window": active_window,
            "idle_time_seconds": idle_ms // 1000,
            "cpu_percent": _cpu_percent(),
            "ram_percent": _ram_percent(),
        }


class EventMonitor:
    def __init__(self, memory_manager, config: Dict, poll_interval: float = 2.0):
        self._memory_manager = memory_manager
        self._config = config
        self._poll_interval = poll_interval
        self._system_monitor = SystemMonitor(self._config)
        self._running = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._latest_snapshot: Dict | None = None
        self._lock = Lock()
        modes = config.get("modes", {}) if isinstance(config, dict) else {}
        self._idle_threshold_seconds = _minutes_to_seconds(
            modes.get("proactive_idle_minutes", 10), 10
        )
        self._prolonged_context_seconds = _minutes_to_seconds(
            modes.get("proactive_prolonged_context_minutes", 30), 30
        )
        self._last_window = None
        self._last_activity_time = time.time()
        self._dwell_window: str | None = None
        self._dwell_started_at: float | None = None
        self._prolonged_context_signaled = False
        self._window_open_times: Dict[str, float] = {}
        self._app_switch_count = 0
        self._app_switch_window_start = time.time()
        self._first_app_today: set = set()
        self._trigger_callback = None
        self._state_manager = None

        # Guardias de "ya disparado" para los triggers que antes saltaban en
        # cada poll; ver _check_triggers.
        self._last_music_window: str | None = None
        self._last_coding_window: str | None = None
        self._late_night_signaled = False
        self._resources_triggered = False

        self._event_buffer: List[Tuple[str, Dict | None]] = []
        self._buffer_lock = Lock()
        self._flush_interval = 30.0
        self._max_buffer_size = 50
        self._flush_thread: threading.Thread | None = None

    def set_state_manager(self, state_manager):
        self._state_manager = state_manager

    def set_trigger_callback(self, callback):
        self._trigger_callback = callback

    def start(self) -> None:
        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._flush_thread = threading.Thread(target=self._flush_loop, daemon=True)
        self._flush_thread.start()
        logger.info("EventMonitor started")

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                snapshot = self._system_monitor.poll()
                with self._lock:
                    self._latest_snapshot = snapshot
                with self._buffer_lock:
                    self._event_buffer.append(("system_event", snapshot))
                    if len(self._event_buffer) >= self._max_buffer_size:
                        self._flush_events()
                self._check_triggers(snapshot)
            except Exception:
                logger.warning("Error during event polling", exc_info=True)
            self._stop_event.wait(self._poll_interval)

    def _check_triggers(self, snapshot: Dict) -> None:
        if self._trigger_callback is None:
            return

        current_window = snapshot["active_window"]
        idle_seconds = snapshot["idle_time_seconds"]
        current_time = time.time()

        # --- App opened (window changed to something new) ---
        if current_window != self._last_window and current_window != "Unknown":
            if self._state_manager:
                self._state_manager.update("window_change")
            if self._last_window is not None:
                if current_window not in self._window_open_times:
                    self._window_open_times[current_window] = current_time
                    if self._state_manager:
                        self._state_manager.update("new_app", intensity=0.8)
                    self._trigger_callback("app_opened", {"window": current_window})

                if self._last_window in self._window_open_times:
                    duration = current_time - self._window_open_times[self._last_window]
                    if duration > 1800:
                        self._trigger_callback(
                            "app_closed_after_long",
                            {
                                "window": self._last_window,
                                "duration_minutes": int(duration / 60),
                            },
                        )

                self._app_switch_count += 1
                if current_time - self._app_switch_window_start > 10:
                    if self._app_switch_count >= 5:
                        self._trigger_callback(
                            "app_switching_frequent",
                            {"count": self._app_switch_count},
                        )
                    self._app_switch_count = 0
                    self._app_switch_window_start = current_time
            else:
                self._window_open_times[current_window] = current_time
                if self._state_manager:
                    self._state_manager.update("new_app", intensity=0.8)
                self._trigger_callback("app_opened", {"window": current_window})

        # --- First app of day ---
        if current_window != "Unknown" and current_window not in self._first_app_today:
            self._first_app_today.add(current_window)
            if len(self._first_app_today) <= 5:
                self._trigger_callback("first_app_of_day", {"window": current_window})

        # --- Prolonged focus on the same window ---
        if current_window != "Unknown":
            if current_window != self._dwell_window:
                self._dwell_window = current_window
                self._dwell_started_at = current_time
                self._prolonged_context_signaled = False
            if (
                self._prolonged_context_seconds > 0
                and not self._prolonged_context_signaled
                and self._dwell_started_at is not None
            ):
                dwell_seconds = current_time - self._dwell_started_at
                if dwell_seconds >= self._prolonged_context_seconds:
                    self._trigger_callback(
                        "app_focus_prolonged",
                        {
                            "window": current_window,
                            "minutes": int(dwell_seconds // 60),
                        },
                    )
                    self._prolonged_context_signaled = True
        else:
            self._dwell_window = None
            self._dwell_started_at = None
            self._prolonged_context_signaled = False

        # --- Idle thresholds ---
        if (
            idle_seconds > self._idle_threshold_seconds
            and self._last_activity_time is not None
        ):
            if self._state_manager:
                self._state_manager.update("idle", intensity=min(1.0, idle_seconds / 3600))
            self._trigger_callback("idle_long", {"idle_minutes": int(idle_seconds / 60)})
            self._last_activity_time = None

        if idle_seconds < 5 and self._last_activity_time is None:
            if self._state_manager:
                self._state_manager.update("return_from_idle")
            self._trigger_callback("session_return", {"idle_minutes": 0})
            self._last_activity_time = current_time

        if idle_seconds < 5:
            self._last_activity_time = current_time

        # --- App-specific detection ---
        # Solo se dispara en la TRANSICION a una app de ese tipo: sin esta
        # guardia el trigger salta en cada poll (~cada 2 s) mientras la
        # ventana siga abierta.
        window_lower = current_window.lower()
        if _matches_any(window_lower, _MUSIC_TERMS):
            if self._last_music_window != current_window:
                self._trigger_callback("music_detected", {"window": current_window})
            self._last_music_window = current_window
        else:
            self._last_music_window = None

        if _matches_any(window_lower, _CODING_TERMS):
            if self._last_coding_window != current_window:
                self._trigger_callback("coding_detected", {"window": current_window})
            self._last_coding_window = current_window
        else:
            self._last_coding_window = None

        # --- Late night ---
        # Una vez por franja nocturna (se resetea al salir de ella).
        hour = datetime.now().hour
        is_late_night = hour >= 23 or hour < 5
        if is_late_night and not self._late_night_signaled:
            self._trigger_callback("late_night", {"hour": hour})
            self._late_night_signaled = True
        elif not is_late_night:
            self._late_night_signaled = False

        # --- System resources ---
        # Cooldown: no repetir mientras no baje de los umbrales.
        cpu = snapshot.get("cpu_percent", 0)
        ram = snapshot.get("ram_percent", 0)
        if cpu > 80 or ram > 85:
            if not self._resources_triggered:
                self._trigger_callback("system_resources", {
                    "cpu": f"{cpu:.0f}",
                    "ram": f"{ram:.0f}",
                    "window": snapshot.get("active_window", "Unknown"),
                })
                self._resources_triggered = True
        else:
            self._resources_triggered = False

        self._last_window = current_window

    def _flush_loop(self) -> None:
        while not self._stop_event.is_set():
            self._stop_event.wait(self._flush_interval)
            with self._buffer_lock:
                if self._event_buffer:
                    self._flush_events()

    def _flush_events(self) -> None:
        if not self._event_buffer:
            return
        batch = self._event_buffer.copy()
        self._event_buffer.clear()
        try:
            self._memory_manager.log_interactions_batch(batch)
        except Exception:
            logger.warning("Failed to flush event batch", exc_info=True)
            self._event_buffer.extend(batch)

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        with self._buffer_lock:
            if self._event_buffer:
                self._flush_events()
        if self._thread:
            self._thread.join(timeout=1)
        if self._flush_thread:
            self._flush_thread.join(timeout=1)
        logger.info("EventMonitor stopped")

    def get_latest(self) -> Dict | None:
        with self._lock:
            return dict(self._latest_snapshot) if self._latest_snapshot else None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def window_monitoring_enabled(self) -> bool:
        return bool(self._config.get("privacy", {}).get("monitor_active_window", True))
