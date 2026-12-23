"""Runtime del proveedor LLM activo.

Un unico objeto actua como ``LLMProvider`` hacia el resto de la aplicacion y
delega en la instancia activa. Cambiar de proveedor es un intercambio atomico:
las peticiones ya iniciadas terminan con la instancia anterior y esta se cierra
cuando su ultima llamada termina.
"""

import logging
import threading
from typing import Callable, Dict, Generator, List

from src.llm.provider_specs import ProviderInfo, build_provider_info

logger = logging.getLogger(__name__)

_KEEP_API_KEY = object()


class ProviderRuntime:
    """Propietario del proveedor activo con soporte de intercambio en caliente."""

    def __init__(
        self,
        config: dict,
        api_key: str | None = None,
        factory: Callable | None = None,
    ):
        self._factory = factory
        self._config = config
        self._api_key = api_key
        self._lock = threading.RLock()
        self._active_calls: Dict[int, int] = {}
        self._pending_close: Dict[int, object] = {}
        self._availability: bool | None = None
        self._closed = False
        self._provider = self._build(config, api_key)
        self._log_active("startup")

    # ── construccion / ciclo de vida ─────────────────────────────────────────

    def _create_factory(self):
        if self._factory is not None:
            return self._factory
        from src.llm.llm import create_provider

        return create_provider

    def _build(self, config: dict, api_key: str | None):
        factory = self._create_factory()
        return factory(config, api_key=api_key)

    @staticmethod
    def _close_provider(provider) -> None:
        try:
            provider.close()
        except Exception:
            logger.warning("Failed to close retired LLM provider", exc_info=True)

    def _log_active(self, reason: str) -> None:
        info = self.describe()
        logger.info(
            "Active LLM provider (%s): %s model=%s endpoint=%s "
            "temperature=%s context=%s",
            reason,
            info.kind,
            info.model or "-",
            info.endpoint or "-",
            "provider-default" if info.temperature is None else info.temperature,
            "provider-managed" if info.context_length is None else info.context_length,
        )

    def swap(
        self,
        config: dict,
        api_key=_KEEP_API_KEY,
    ) -> ProviderInfo:
        """Construye el proveedor de ``config`` y lo activa si tiene exito.

        Si la construccion falla, el proveedor anterior sigue activo y la
        excepcion se propaga al llamador.
        """
        new_key = self._api_key if api_key is _KEEP_API_KEY else api_key
        new_provider = self._build(config, new_key)
        with self._lock:
            if self._closed:
                raise RuntimeError("ProviderRuntime is closed")
            old = self._provider
            self._provider = new_provider
            self._config = config
            self._api_key = new_key
            self._availability = None
            if self._active_calls.get(id(old), 0) > 0:
                self._pending_close[id(old)] = old
                to_close = None
            else:
                to_close = old
        if to_close is not None:
            self._close_provider(to_close)
        self._log_active("swap")
        return self.describe()

    def close(self) -> None:
        """Cierra el proveedor activo y cualquier instancia retirada pendiente."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            providers = [self._provider, *self._pending_close.values()]
            self._pending_close.clear()
        for provider in providers:
            self._close_provider(provider)

    # ── prestamo de proveedor ───────────────────────────────────────────────

    def _acquire(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("ProviderRuntime is closed")
            provider = self._provider
            key = id(provider)
            self._active_calls[key] = self._active_calls.get(key, 0) + 1
            return provider

    def _release(self, provider) -> None:
        retired = None
        with self._lock:
            key = id(provider)
            remaining = self._active_calls.get(key, 0) - 1
            if remaining > 0:
                self._active_calls[key] = remaining
            else:
                self._active_calls.pop(key, None)
                retired = self._pending_close.pop(key, None)
        if retired is not None:
            self._close_provider(retired)

    # ── interfaz LLMProvider ─────────────────────────────────────────────────

    def generate(self, messages: List[Dict[str, str]]) -> str:
        provider = self._acquire()
        try:
            return provider.generate(messages)
        finally:
            self._release(provider)

    def generate_stream(
        self, messages: List[Dict[str, str]]
    ) -> Generator[str, None, None]:
        provider = self._acquire()
        try:
            yield from provider.generate_stream(messages)
        finally:
            self._release(provider)

    def is_available(self) -> bool:
        provider = self._acquire()
        try:
            result = bool(provider.is_available())
        except Exception:
            result = False
            logger.warning(
                "Provider availability check failed", exc_info=True
            )
        finally:
            self._release(provider)
        with self._lock:
            if self._provider is provider:
                self._availability = result
        return result

    # ── metadatos ─────────────────────────────────────────────────────────────

    @property
    def availability(self) -> bool | None:
        """Ultimo resultado conocido de disponibilidad (``None`` = sin comprobar)."""
        with self._lock:
            return self._availability

    @property
    def model(self) -> str:
        """Modelo efectivo del proveedor activo."""
        return self.describe().model

    def describe(self) -> ProviderInfo:
        """Descripcion segura del proveedor activo (nunca incluye secretos)."""
        with self._lock:
            config = self._config
            provider = self._provider
            available = self._availability
        return build_provider_info(config, provider, available=available)
