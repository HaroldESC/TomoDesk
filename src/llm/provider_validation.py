"""Validacion y descubrimiento de modelos por proveedor.

Las comprobaciones en vivo se ejecutan desde hilos de UI; este modulo no
importa Qt. Las funciones devuelven ``ProviderCheckResult`` con un codigo
estable para que la interfaz lo traduzca.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from src.config.config import validate_llm_endpoint
from src.config.logging_config import _redact_sensitive
from src.config import paths
from src.llm import download as download_mod
from src.llm.llama_cpp import is_llama_cpp_available
from src.llm.provider_specs import (
    PROVIDER_LLAMA_CPP,
    PROVIDER_OLLAMA,
    PROVIDER_OPENAI_COMPATIBLE,
    sanitize_endpoint,
)


@dataclass
class ProviderCheckResult:
    """Resultado de validar o descubrir modelos de un proveedor."""

    ok: bool | None
    code: str
    detail: str = ""
    models: list[str] = field(default_factory=list)


def _safe_detail(exc: Exception, api_key: str = "") -> str:
    """Detalle de error sin secretos conocidos."""
    text = _redact_sensitive(str(exc))
    if api_key:
        text = text.replace(api_key, "[REDACTED]")
    return text[:300]


def _normalize_openai_base_url(endpoint: str) -> str:
    base_url = endpoint.rstrip("/")
    if not base_url.endswith("/v1"):
        base_url += "/v1"
    return base_url


def discover_local_models() -> list[str]:
    """GGUF disponibles en el directorio de modelos del usuario."""
    model_dir = download_mod.model_dir()
    found: list[Path] = []
    if model_dir.is_dir():
        found.extend(model_dir.glob("*.gguf"))
    curated = download_mod.default_model_path()
    if curated not in found and curated.exists():
        found.append(curated)
    return sorted({str(path.resolve()) for path in found})


def list_local_models() -> list[str]:
    """Alias publico para la UI de descubrimiento local."""
    return discover_local_models()


def is_valid_gguf(path: Path) -> bool:
    """Comprueba que el archivo existe y empieza con la cabecera GGUF."""
    try:
        if not path.is_file():
            return False
        with open(path, "rb") as handle:
            header = handle.read(4)
    except OSError:
        return False
    return header.lower() == b"gguf"


def _status_code(exc: Exception) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None)
    return code if isinstance(code, int) else None


def discover_ollama_models(
    endpoint: str,
    *,
    timeout: float = 5.0,
) -> ProviderCheckResult:
    """Lista modelos de Ollama sin generar tokens."""
    if not validate_llm_endpoint(endpoint):
        return ProviderCheckResult(False, "invalid_endpoint")
    try:
        import ollama

        client = ollama.Client(host=endpoint, timeout=timeout)
        response = client.list()
        models: list[str] = []
        for item in getattr(response, "models", []) or []:
            name = getattr(item, "model", None)
            if name is None and isinstance(item, dict):
                name = item.get("model") or item.get("name")
            if name is None:
                name = getattr(item, "name", None)
            if name:
                models.append(str(name))
        return ProviderCheckResult(True, "ok", models=sorted(set(models)))
    except Exception as exc:
        return ProviderCheckResult(False, "unreachable", _safe_detail(exc))


def discover_openai_models(
    endpoint: str,
    *,
    api_key: str = "",
    timeout: float = 5.0,
) -> ProviderCheckResult:
    """Lista modelos de un endpoint OpenAI-compatible."""
    if not validate_llm_endpoint(endpoint):
        return ProviderCheckResult(False, "invalid_endpoint")
    try:
        from openai import OpenAI

        client = OpenAI(
            base_url=_normalize_openai_base_url(endpoint),
            api_key=api_key or "not-needed",
            timeout=timeout,
            max_retries=0,
        )
        response = client.models.list()
        models = sorted({
            str(item.id)
            for item in (getattr(response, "data", []) or [])
            if getattr(item, "id", None)
        })
        return ProviderCheckResult(True, "ok", models=models)
    except Exception as exc:
        status = _status_code(exc)
        if status in (401, 403):
            return ProviderCheckResult(
                False, "auth_failed", _safe_detail(exc, api_key)
            )
        if status == 429:
            return ProviderCheckResult(
                False, "rate_limited", _safe_detail(exc, api_key)
            )
        if status in (405, 501):
            return ProviderCheckResult(
                None,
                "discovery_unsupported",
                _safe_detail(exc, api_key),
            )
        if status == 404:
            return ProviderCheckResult(False, "not_found", _safe_detail(exc))
        if status is not None:
            return ProviderCheckResult(
                False, "http_error", _safe_detail(exc, api_key)
            )
        name = type(exc).__name__.lower()
        code = "timeout" if "timeout" in name else "unreachable"
        return ProviderCheckResult(False, code, _safe_detail(exc, api_key))


def _ollama_model_matches(configured: str, available: Iterable[str]) -> bool:
    base = configured.split(":")[0]
    for name in available:
        if name == configured or name.split(":")[0] == base:
            return True
    return False


def _resolve_model_path(raw_path: str) -> Path:
    path = Path(str(raw_path or ""))
    if path.is_absolute():
        return path
    return paths.user_resolve(str(path))


def validate_provider(
    provider_id: str,
    *,
    endpoint: str = "",
    model: str = "",
    api_key: str = "",
    model_path: str = "",
    timeout: float = 5.0,
) -> ProviderCheckResult:
    """Valida sintaxis, conexion y disponibilidad del modelo configurado."""
    if provider_id in (PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE):
        if not validate_llm_endpoint(endpoint):
            return ProviderCheckResult(False, "invalid_endpoint")
        if not str(model or "").strip():
            return ProviderCheckResult(False, "missing_model")
        if provider_id == PROVIDER_OLLAMA:
            result = discover_ollama_models(endpoint, timeout=timeout)
        else:
            result = discover_openai_models(
                endpoint, api_key=api_key, timeout=timeout
            )
        if result.ok is not True:
            return result
        if provider_id == PROVIDER_OLLAMA:
            found = _ollama_model_matches(model, result.models)
        else:
            found = model in result.models
        if not found:
            return ProviderCheckResult(
                False, "model_not_found", model, result.models
            )
        return ProviderCheckResult(True, "ok", models=result.models)

    if provider_id == PROVIDER_LLAMA_CPP:
        if not is_llama_cpp_available():
            return ProviderCheckResult(False, "llama_unavailable")
        raw_path = str(model_path or "").strip()
        if not raw_path:
            return ProviderCheckResult(False, "missing_model")
        path = _resolve_model_path(raw_path)
        if not path.exists():
            return ProviderCheckResult(
                False, "model_missing", str(path), discover_local_models()
            )
        if not is_valid_gguf(path):
            return ProviderCheckResult(
                False, "invalid_gguf", str(path), discover_local_models()
            )
        return ProviderCheckResult(True, "ok", models=discover_local_models())

    return ProviderCheckResult(False, "unknown_provider", provider_id)


def discover_models(
    provider_id: str,
    *,
    endpoint: str = "",
    api_key: str = "",
    model_path: str = "",
    timeout: float = 5.0,
) -> ProviderCheckResult:
    """Descubre modelos disponibles para el proveedor indicado."""
    if provider_id == PROVIDER_OLLAMA:
        return discover_ollama_models(endpoint, timeout=timeout)
    if provider_id == PROVIDER_OPENAI_COMPATIBLE:
        return discover_openai_models(
            endpoint, api_key=api_key, timeout=timeout
        )
    if provider_id == PROVIDER_LLAMA_CPP:
        models = discover_local_models()
        return ProviderCheckResult(True, "ok", models=models)
    return ProviderCheckResult(False, "unknown_provider", provider_id)


def sanitized_endpoint_for_error(endpoint: str) -> str:
    """Atajo para mensajes de error que muestran el destino."""
    return sanitize_endpoint(endpoint)
