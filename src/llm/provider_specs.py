"""Especificaciones y metadatos seguros de los proveedores LLM.

Este modulo es la fuente unica de verdad para:
- la lista de proveedores soportados y sus capacidades,
- el modelo/contexto/temperatura efectivos,
- la saneacion de endpoints antes de mostrarlos en UI o logs.

Nunca incluye secretos: los endpoints se muestran sin credenciales, query ni
fragmento, y la API key no forma parte de ``ProviderInfo``.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from src.llm import download as download_mod

PROVIDER_OLLAMA = "ollama"
PROVIDER_OPENAI_COMPATIBLE = "openai_compatible"
PROVIDER_LLAMA_CPP = "llama_cpp"

PROVIDER_ORDER = (
    PROVIDER_OLLAMA,
    PROVIDER_OPENAI_COMPATIBLE,
    PROVIDER_LLAMA_CPP,
)

DEFAULT_TEMPERATURE = 0.8
DEFAULT_TIMEOUT = 60

#: Etiqueta neutra para logs/debug. La UI traduce con ``providers.<kind>``.
PROVIDER_LABELS: dict[str, str] = {
    PROVIDER_OLLAMA: "Ollama",
    PROVIDER_OPENAI_COMPATIBLE: "OpenAI-compatible",
    PROVIDER_LLAMA_CPP: "llama.cpp",
}

#: Campos que la UI muestra para cada proveedor.
PROVIDER_FIELDS: dict[str, tuple[str, ...]] = {
    PROVIDER_OLLAMA: ("endpoint", "model", "num_ctx", "timeout"),
    PROVIDER_OPENAI_COMPATIBLE: ("endpoint", "model", "api_key", "timeout"),
    PROVIDER_LLAMA_CPP: ("model_path", "n_ctx"),
}


@dataclass(frozen=True)
class ProviderInfo:
    """Descripcion inmutable y sin secretos del proveedor activo."""

    kind: str
    model: str
    endpoint: str | None = None
    temperature: float | None = None
    context_length: int | None = None
    available: bool | None = None

    @property
    def label(self) -> str:
        """Nombre legible del proveedor (sin traducir)."""
        return PROVIDER_LABELS.get(self.kind, self.kind)

    @property
    def display_name(self) -> str:
        """Etiqueta compacta tipo ``Ollama · modelo``."""
        return f"{self.label} · {self.model}" if self.model else self.label


def get_provider_label(provider_id: str) -> str:
    """Devuelve la etiqueta neutra de un proveedor (o su id si es custom)."""
    return PROVIDER_LABELS.get(provider_id, provider_id)


def sanitize_endpoint(url: str | None) -> str:
    """Elimina credenciales, query y fragmento de un endpoint.

    Los endpoints personalizados pueden incluir tokens como query string o
    usuario:password. La UI y los logs solo muestran esquema, host y ruta.
    """
    if not url:
        return ""
    raw = str(url).strip()
    if not raw:
        return ""
    # Aunque la URL no sea valida, nunca devolvemos la query/fragmento.
    raw = raw.split("#", 1)[0].split("?", 1)[0]
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return raw
    if not parsed.scheme or not parsed.netloc:
        return raw
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def effective_temperature(config: dict) -> float | None:
    """Temperatura efectiva; ``None`` significa valor por defecto del proveedor."""
    llm = config.get("llm", {}) if isinstance(config, dict) else {}
    value: Any = llm.get("temperature", DEFAULT_TEMPERATURE)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return DEFAULT_TEMPERATURE


def effective_context_length(config: dict, provider_id: str | None = None) -> int | None:
    """Ventana de contexto efectiva, o ``None`` si la gestiona el proveedor."""
    llm = config.get("llm", {}) if isinstance(config, dict) else {}
    provider_id = provider_id or llm.get("provider", PROVIDER_OLLAMA)
    if provider_id == PROVIDER_LLAMA_CPP:
        llm_cpp = llm.get("llama_cpp", {}) or {}
        raw = llm_cpp.get("n_ctx", 4096)
    elif provider_id == PROVIDER_OLLAMA:
        ollama_cfg = llm.get("ollama", {}) or {}
        raw = ollama_cfg.get("num_ctx")
    else:
        return None
    if raw is None or raw == "" or raw == 0:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def effective_model(config: dict, provider=None) -> str:
    """Modelo que realmente usa el proveedor activo."""
    llm = config.get("llm", {}) if isinstance(config, dict) else {}
    provider_id = llm.get("provider", PROVIDER_OLLAMA)
    if provider_id == PROVIDER_LLAMA_CPP:
        if provider is not None:
            model_name = getattr(provider, "model", None)
            if model_name:
                return str(model_name)
        raw = (llm.get("llama_cpp", {}) or {}).get("model_path")
        if raw:
            return Path(str(raw)).name
        return Path(download_mod.DEFAULT_MODEL_FILE).name
    return str(llm.get("model", "") or "")


def build_provider_info(
    config: dict,
    provider=None,
    available: bool | None = None,
) -> ProviderInfo:
    """Construye ``ProviderInfo`` a partir de config + proveedor vivo."""
    llm = config.get("llm", {}) if isinstance(config, dict) else {}
    kind = str(llm.get("provider", PROVIDER_OLLAMA))
    endpoint = None
    if kind in (PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE):
        endpoint = sanitize_endpoint(llm.get("endpoint", ""))
    return ProviderInfo(
        kind=kind,
        model=effective_model(config, provider),
        endpoint=endpoint,
        temperature=effective_temperature(config),
        context_length=effective_context_length(config, kind),
        available=available,
    )
