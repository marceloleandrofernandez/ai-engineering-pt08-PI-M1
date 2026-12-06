"""
Caché local basada en hash MD5 para evitar llamadas repetidas al LLM ante consultas equivalentes.
Normaliza espacios y mayúsculas/minúsculas e incluye proveedor, modelo y versión de prompt en la clave.
"""

import hashlib
import json
from pathlib import Path

from src.schemas import TriageResponse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_DIR = PROJECT_ROOT / "data" / "cache"


def normalize_query(query: str) -> str:
    """Normaliza espacios múltiples y capitalización para mejorar tasa de cache hits."""
    return " ".join(query.strip().lower().split())


def build_cache_key(
    query: str,
    provider: str,
    model: str,
    prompt_version: str,
) -> str:
    """Genera un hash MD5 único por consulta normalizada y configuración del modelo."""
    raw_key = f"{provider}:{model}:{prompt_version}:{normalize_query(query)}"
    return hashlib.md5(raw_key.encode("utf-8")).hexdigest()


class TriageCache:
    """Almacenamiento simple en disco (un archivo JSON por hash MD5)."""

    def __init__(self, cache_dir: Path | None = None) -> None:
        self.cache_dir = cache_dir or DEFAULT_CACHE_DIR

    def get(self, cache_key: str) -> TriageResponse | None:
        """Devuelve una respuesta cacheada validada o None si no existe o está corrupta."""
        entry_path = self.cache_dir / f"{cache_key}.json"
        if not entry_path.exists():
            return None
        try:
            payload = json.loads(entry_path.read_text(encoding="utf-8"))
            return TriageResponse.model_validate(payload)
        except (OSError, ValueError):
            return None

    def set(self, cache_key: str, response: TriageResponse) -> None:
        """Persiste en caché una respuesta validada."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        entry_path = self.cache_dir / f"{cache_key}.json"
        entry_path.write_text(response.model_dump_json(indent=2), encoding="utf-8")
