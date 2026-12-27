"""Detección ligera de actividad de entrada del usuario.

Usa únicamente el tiempo de inactividad que expone la capa de plataforma
(``PlatformAdapter.get_idle_time_ms``) para inferir si el usuario está
escribiendo o interactuando de forma continua. No instala hooks globales ni
lee teclas: una ráfaga de reseteos del contador de inactividad se interpreta
como "escribiendo" durante unos segundos.

Limitación conocida: el contador de inactividad del sistema no distingue
teclado de ratón, así que mover el ratón de forma continua también cuenta
como actividad. Es un falso positivo conservador (evita interrupciones).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Callable, Optional

logger = logging.getLogger(__name__)


class InputActivityTracker:
    """Rastrea ráfagas de entrada mediante el contador de inactividad."""

    def __init__(
        self,
        idle_ms_provider: Optional[Callable[[], int]] = None,
        *,
        available: bool = True,
        clock: Callable[[], float] = time.monotonic,
        poll_interval: float = 0.5,
        typing_window: float = 2.5,
        typing_min_resets: int = 3,
        typing_grace: float = 2.0,
    ) -> None:
        self._idle_ms_provider = idle_ms_provider
        self._available = bool(available) and idle_ms_provider is not None
        self._clock = clock
        self._poll_interval = max(0.05, float(poll_interval))
        self._typing_window = max(0.1, float(typing_window))
        self._typing_min_resets = max(1, int(typing_min_resets))
        self._typing_grace = max(0.0, float(typing_grace))

        self._lock = threading.RLock()
        self._last_idle_ms: Optional[int] = None
        self._recent_inputs: deque[float] = deque()
        self._last_input_at: Optional[float] = None
        self._typing_until: float = 0.0

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def available(self) -> bool:
        """``True`` si la plataforma permite leer el tiempo de inactividad."""
        return self._available

    def poll_once(self) -> bool:
        """Toma una muestra; devuelve ``True`` si detectó una entrada nueva."""
        if not self._available:
            return False
        try:
            idle_ms = int(self._idle_ms_provider())
        except Exception:
            logger.debug("No se pudo leer el tiempo de inactividad", exc_info=True)
            return False
        idle_ms = max(0, idle_ms)

        with self._lock:
            now = self._clock()
            previous = self._last_idle_ms
            self._last_idle_ms = idle_ms
            if previous is None:
                return False
            # El contador de inactividad solo crece mientras no hay entrada;
            # una caída respecto a la muestra anterior implica entrada nueva.
            if idle_ms >= previous:
                return False

            self._last_input_at = now - (idle_ms / 1000.0)
            self._recent_inputs.append(now)
            cutoff = now - self._typing_window
            while self._recent_inputs and self._recent_inputs[0] < cutoff:
                self._recent_inputs.popleft()

            if len(self._recent_inputs) >= self._typing_min_resets:
                self._typing_until = now + self._typing_grace
            return True

    def is_typing(self) -> bool:
        """``True`` si hay una ráfaga de entrada reciente (proxy de tecleo)."""
        if not self._available:
            return False
        with self._lock:
            return self._clock() < self._typing_until

    def seconds_since_input(self) -> Optional[float]:
        """Segundos desde la última entrada conocida, o ``None`` si no hay dato."""
        if not self._available:
            return None
        with self._lock:
            if self._last_idle_ms is None:
                return None
            return self._last_idle_ms / 1000.0

    def start(self) -> None:
        """Arranca el hilo de sondeo si la plataforma lo permite."""
        if not self._available:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run, name="input-activity-tracker", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        """Detiene el hilo de sondeo."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.0)
        self._thread = None

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def _run(self) -> None:
        while not self._stop_event.is_set():
            self.poll_once()
            if self._stop_event.wait(self._poll_interval):
                return
