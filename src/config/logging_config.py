import logging
import re
import sys
from pathlib import Path

from src.config.paths import log_dir as default_log_dir


_initialized = False
_CONSOLE_HANDLER_ATTR = "_tomodesk_console_handler"
_CONSOLE_LEVELS: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}
_console_level: int = logging.INFO
_console_level_override: int | None = None

logger = logging.getLogger(__name__)


def _resolve_console_level(level: str) -> int:
    """Traduce ``logs.level`` al nivel de logging, cayendo a INFO si no es válido."""
    if isinstance(level, str):
        normalized = level.strip().upper()
        if normalized in _CONSOLE_LEVELS:
            return _CONSOLE_LEVELS[normalized]
    logger.warning(
        "Invalid logs.level %r; falling back to INFO", level
    )
    return logging.INFO


def set_console_level_override(level: str | None) -> None:
    """Fija el nivel de consola para esta sesion (``None`` lo desactiva).

    Lo usa ``--verbose``/``--debug``: el override tiene prioridad sobre
    ``logs.level`` aunque Ajustes vuelva a llamar a ``apply_log_level``.
    """
    global _console_level_override
    if level is None:
        _console_level_override = None
        return
    normalized = str(level).strip().upper()
    _console_level_override = _CONSOLE_LEVELS.get(normalized, logging.DEBUG)


def apply_log_level(level: str) -> None:
    """Aplica ``logs.level`` al handler de consola en caliente.

    El root logger y el fichero de log se mantienen en DEBUG para diagnóstico;
    solo la consola obedece el nivel configurado. Es seguro llamarla antes o
    después de ``setup_logging`` y cuando no hay ningún handler de consola.
    """
    global _console_level
    resolved = _resolve_console_level(level)
    if _console_level_override is not None:
        _console_level = _console_level_override
    else:
        _console_level = resolved
    for handler in logging.getLogger().handlers:
        if getattr(handler, _CONSOLE_HANDLER_ATTR, False):
            handler.setLevel(_console_level)


_SENSITIVE_PATTERNS: list[tuple[str, str]] = [
    (r'(api_key["\']?\s*[:=]\s*)["\']?[^"\';\s,}\]]+', r'\1[REDACTED]'),
    (r'(apikey["\']?\s*[:=]\s*)["\']?[^"\';\s,}\]]+', r'\1[REDACTED]'),
    (r'(authorization["\']?\s*[:=]\s*)["\']?[^"\';\s,}\]]+', r'\1[REDACTED]'),
    (r'(bearer\s+)[a-zA-Z0-9_\-.\/]{16,}', r'\1[REDACTED]'),
    (r'(token["\']?\s*[:=]\s*)["\']?[^"\';\s,}\]]+', r'\1[REDACTED]'),
    (r'(secret["\']?\s*[:=]\s*)["\']?[^"\';\s,}\]]+', r'\1[REDACTED]'),
    (r'(sk-[a-zA-Z0-9]{20,})', '[REDACTED]'),
    (r'(gsk_[a-zA-Z0-9]{20,})', '[REDACTED]'),
    (r'(hf_[a-zA-Z0-9]{20,})', '[REDACTED]'),
]


def _redact_sensitive(text: str) -> str:
    for pattern, replacement in _SENSITIVE_PATTERNS:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


class SensitiveDataFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _redact_sensitive(record.msg)
        if record.args:
            record.args = tuple(
                _redact_sensitive(str(a)) if isinstance(a, str) else a
                for a in record.args
            )
        return True


def _add_redaction_filter(*handlers: logging.Handler) -> None:
    """Adjunta ``SensitiveDataFilter`` a los handlers dados (idempotente).

    El filtro debe vivir en los handlers y no en los loggers: un filtro de
    logger solo ve los registros emitidos en ese logger, mientras que los
    registros propagados desde loggers hijos (``logging.getLogger(__name__)``)
    lo ignorarían y saldrían sin redactar.
    """
    for handler in handlers:
        has_filter = any(
            isinstance(f, SensitiveDataFilter)
            for f in handler.filters
        )
        if not has_filter:
            handler.addFilter(SensitiveDataFilter())


def setup_logging(log_dir: Path | None = None) -> None:
    global _initialized
    if _initialized:
        return
    _initialized = True

    if log_dir is None:
        log_dir = default_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "tomodesk.log"

    formatter = logging.Formatter(
        "[%(asctime)s] %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)
    handlers: list[logging.Handler] = []

    try:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)
        handlers.append(file_handler)
    except (PermissionError, OSError):
        pass

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(_console_level)
    setattr(console_handler, _CONSOLE_HANDLER_ATTR, True)
    console_handler.setFormatter(formatter)

    root_logger.addHandler(console_handler)
    handlers.append(console_handler)

    _add_redaction_filter(*handlers)
