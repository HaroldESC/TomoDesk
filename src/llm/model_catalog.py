"""Catalogo del modelo GGUF curado para el proveedor local llama.cpp."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CuratedModel:
    """Metadatos del GGUF recomendado para una instalacion nueva."""

    repo: str
    filename: str
    display_name: str
    quantization: str
    license_name: str
    license_url: str = "https://llama.com/license/"
    approx_size_bytes: int = 800 * 1024 * 1024


CURATED_MODEL = CuratedModel(
    repo="bartowski/Llama-3.2-1B-Instruct-GGUF",
    filename="Llama-3.2-1B-Instruct-Q4_K_M.gguf",
    display_name="Llama 3.2 1B",
    quantization="Q4_K_M",
    license_name="Llama Community License",
)
