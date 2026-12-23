"""Flags efectivos solo para la ejecucion actual (no se guardan en config).

Los flags de linea de comandos ``--debug`` y ``--verbose`` se aplican aqui
para que no alteren ``config.yaml`` y para que un guardado posterior de
Ajustes no los persista por accidente.
"""

_debug_prompts_override: bool | None = None


def set_debug_prompts_override(value: bool | None) -> None:
    """Fuerza el dump de prompts (``True``/``False``) o vuelve a config (``None``)."""
    global _debug_prompts_override
    _debug_prompts_override = value


def clear_debug_prompts_override() -> None:
    """El proximo chequeo usara ``logs.debug_prompts`` de la configuracion."""
    set_debug_prompts_override(None)


def debug_prompts_enabled(config: dict) -> bool:
    """True si el dump de prompts esta activo ahora mismo."""
    if _debug_prompts_override is not None:
        return _debug_prompts_override
    logs = config.get("logs", {}) if isinstance(config, dict) else {}
    return bool(logs.get("debug_prompts", False))


def reset_runtime_flags() -> None:
    """Restaura los overrides de sesion (util para tests)."""
    clear_debug_prompts_override()
