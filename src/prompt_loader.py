"""
Carga y renderizado de prompts versionados desde archivos YAML en prompts/.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

# Se resuelve relativo al archivo actual para no depender del directorio de ejecución.
DEFAULT_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


@dataclass(frozen=True)
class PromptTemplate:
    """Representa un prompt versionado cargado desde YAML."""

    name: str
    version: str
    technique: str
    description: str
    system: str
    user_template: str
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None

    def render_user_message(self, query: str) -> str:
        """Inserta la consulta del usuario sin interpretar llaves literales en el texto."""
        return self.user_template.replace("{query}", query)


def load_prompt(
    prompt_name: str,
    prompts_dir: Optional[Path] = None,
) -> PromptTemplate:
    """
    Carga y valida un archivo YAML de prompt a partir de su nombre (sin extensión).

    Args:
        prompt_name: Nombre del archivo en prompts/ (ej. "v1_zeroshot").
        prompts_dir: Directorio alternativo de prompts (útil para pruebas).

    Raises:
        FileNotFoundError: Si el archivo YAML no existe.
        ValueError: Si faltan campos obligatorios o el formato YAML es inválido.
    """
    base_dir = prompts_dir or DEFAULT_PROMPTS_DIR
    clean_name = prompt_name.removesuffix(".yaml").removesuffix(".yml")
    prompt_path = base_dir / f"{clean_name}.yaml"

    if not prompt_path.exists():
        raise FileNotFoundError(f"No se encontró el prompt en: {prompt_path}")

    with prompt_path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file)

    if not isinstance(data, dict):
        raise ValueError(f"El archivo {prompt_path.name} no contiene un mapeo YAML válido.")

    system = data.get("system")
    user_template = data.get("user_template")
    if not isinstance(system, str) or not system.strip():
        raise ValueError(f"El prompt {prompt_path.name} debe definir un campo 'system' no vacío.")
    if not isinstance(user_template, str) or "{query}" not in user_template:
        raise ValueError(
            f"El prompt {prompt_path.name} debe definir 'user_template' con el placeholder '{{query}}'."
        )

    params = data.get("parameters") or {}
    if not isinstance(params, dict):
        raise ValueError(f"El campo 'parameters' en {prompt_path.name} debe ser un diccionario.")

    return PromptTemplate(
        name=str(data.get("name", clean_name)),
        version=str(data.get("version", "0.0.0")),
        technique=str(data.get("technique", "unknown")),
        description=str(data.get("description", "")),
        system=system.strip(),
        user_template=user_template.strip(),
        temperature=params.get("temperature"),
        max_tokens=params.get("max_tokens"),
    )
