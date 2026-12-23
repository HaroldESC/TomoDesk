"""Descarga del modelo GGUF (llama.cpp) desde HuggingFace.

La descarga es explicita (comando ``/model download`` o boton en Ajustes), no
automatica. Usa ``urllib.request`` de la stdlib para no anadir dependencias y
escribe a un archivo ``.part`` que se renombra al terminar, de modo que una
descarga interrumpida no corrompe el destino.

Nota de licencia: el modelo por defecto (Meta Llama 3.2) se distribuye bajo la
Licencia de Comunidad Llama (https://llama.com/license/), distinta de la MIT del
repositorio. Consulta su licencia antes de redistribuirlo.

El repo por defecto es el espejo publico ``bartowski``: el repositorio de ggml-org
se volvio *gated* en HuggingFace (responde HTTP 401 sin token) y los usuarios no
registrados ya no pueden descargar de él.
"""

import logging
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError

from src.config import paths
from src.llm.model_catalog import CURATED_MODEL

logger = logging.getLogger(__name__)


class DownloadCancelled(Exception):
    """El usuario cancelo una descarga en curso."""


# (repo, filename) del GGUF Q4_K_M curado (~800MB). Se hostea en HuggingFace
# y NO se sube a Git (licencia de Comunidad Llama). Espejo publico: el repo
# ggml-org es gated (HTTP 401) sin autenticacion.
DEFAULT_MODEL_REPO = CURATED_MODEL.repo
DEFAULT_MODEL_FILE = CURATED_MODEL.filename

# Perfil de un modelo valido para python-llama-cpp (placeholder doc).
MODEL_PROFILE = f"llama3.2-1B Instruct ({CURATED_MODEL.quantization})"


def model_dir() -> Path:
    """Directorio de modelos del usuario (creado por ensure_user_dirs)."""
    return paths.user_data_dir() / "data" / "models"


def default_model_path() -> Path:
    """Ruta por defecto del GGUF dentro de data/models/."""
    return model_dir() / DEFAULT_MODEL_FILE


def model_url_from_config(config: dict) -> str:
    """URL HuggingFace del modelo segun config (o la por defecto)."""
    llm = config.get("llm", {})
    llm_cpp = llm.get("llama_cpp", {})
    repo = llm_cpp.get("model_repo", DEFAULT_MODEL_REPO)
    filename = llm_cpp.get("model_file", DEFAULT_MODEL_FILE)
    return f"https://huggingface.co/{repo}/resolve/main/{filename}"


def model_path_from_config(config: dict) -> Path:
    """Ruta absoluta del .gguf segun config (relativa -> user data)."""
    llm = config.get("llm", {})
    llm_cpp = llm.get("llama_cpp", {})
    raw = llm_cpp.get("model_path") or str(default_model_path())
    path = Path(raw)
    if path.is_absolute():
        return path
    return paths.user_data_dir() / path


def model_exists(config: dict) -> bool:
    return model_path_from_config(config).exists()


def remote_content_length(url: str, *, timeout: int = 15) -> int:
    """Tamano en bytes del recurso remoto, o -1 si no se puede determinar.

    Usa una peticion HEAD ligera (HuggingFace la soporta y resuelve el
    redirect de LFS). Cualquier fallo de red devuelve -1 en lugar de lanzar,
    ya que solo alimenta la etiqueta informativa del asistente.
    """
    req = urllib.request.Request(
        url, method="HEAD", headers={"User-Agent": "TomoDesk/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.headers.get("Content-Length") or -1)
    except Exception as exc:
        logger.debug("No se pudo obtener Content-Length de %s: %s", url, exc)
        return -1


def _raise_friendly_http_error(exc: HTTPError) -> None:
    """Convierte un HTTPError de la descarga en un ValueError explicativo."""
    if exc.code in (401, 403):
        raise ValueError(
            "HTTP %s: el repositorio del modelo requiere autenticacion o "
            "aceptar su licencia (repos gated). Configura un model_repo "
            "publico en Ajustes." % exc.code
        ) from exc
    if exc.code == 404:
        raise ValueError(
            "HTTP 404: no se encontro el archivo del modelo en el repositorio."
        ) from exc
    raise ValueError("HTTP %s: %s" % (exc.code, exc.reason)) from exc


def download_file(
    url: str,
    dest: Path,
    progress: Callable[[int, int], None] | None = None,
    chunk_size: int = 1024 * 1024,
    *,
    timeout: int = 30,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Descarga ``url`` a ``dest`` con callback de progreso (bytes, total).

    Total es -1 si el servidor no reporta Content-Length.
    ``timeout`` es el timeout de conexion/lectura a nivel de socket en
    segundos de cada operacion de ``urlopen``. ``should_cancel`` se consulta
    antes de cada chunk; si devuelve ``True`` se aborta con
    :class:`DownloadCancelled` y se borra el archivo ``.part``.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "TomoDesk/1.0"})
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except HTTPError as exc:
        _raise_friendly_http_error(exc)
    try:
        with resp, open(part, "wb") as f:
            total = int(resp.headers.get("Content-Length") or -1)
            downloaded = 0
            while True:
                if should_cancel is not None and should_cancel():
                    raise DownloadCancelled()
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                if progress:
                    progress(downloaded, total)
    except DownloadCancelled:
        part.unlink(missing_ok=True)
        logger.info("Descarga de %s cancelada por el usuario", dest)
        raise
    part.replace(dest)
    logger.info("Modelo descargado en %s (%s bytes)", dest, downloaded)
    return dest


def is_valid_gguf(path: Path) -> bool:
    """True si ``path`` es un archivo con cabecera GGUF legible."""
    try:
        if not path.is_file():
            return False
        with open(path, "rb") as handle:
            return handle.read(4).lower() == b"gguf"
    except OSError:
        return False


def download_model(
    config: dict,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Descarga el GGUF configurado a su ruta destino y valida la cabecera."""
    url = model_url_from_config(config)
    dest = model_path_from_config(config)
    if dest.exists():
        if not is_valid_gguf(dest):
            raise ValueError(
                "El archivo de modelo existente no es un GGUF valido. "
                f"Eliminalo y vuelve a descargarlo: {dest}"
            )
        logger.info("El modelo ya existe en %s", dest)
        return dest
    logger.info("Descargando modelo desde %s", url)
    result = download_file(url, dest, progress, should_cancel=should_cancel)
    if not is_valid_gguf(result):
        try:
            result.unlink()
        except OSError:
            pass
        raise ValueError("El archivo descargado no es un GGUF valido.")
    return result


def local_gguf_models() -> list[Path]:
    """Lista los GGUF disponibles en el directorio de modelos del usuario."""
    directory = model_dir()
    found: list[Path] = []
    if directory.is_dir():
        found.extend(sorted(directory.glob("*.gguf")))
    default_path = default_model_path()
    if default_path.exists() and default_path not in found:
        found.append(default_path)
    return found
