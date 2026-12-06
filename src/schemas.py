"""
Modelos de datos y esquemas Pydantic para el servicio de triage del Sistema de atención al cliente de Nubbix.
Define el contrato estricto de salida {answer, confidence, category, actions}.
"""

from enum import Enum
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field, field_validator, ConfigDict


class TicketCategory(str, Enum):
    """Categorías válidas de soporte para Nubbix."""
    BILLING = "billing"
    TECHNICAL = "technical"
    ACCOUNT = "account"
    OTHER = "other"


class TriageResponse(BaseModel):
    """
    Contrato estricto requerido por la consigna:
    {answer, confidence, category, actions}
    """
    model_config = ConfigDict(str_strip_whitespace=True)

    answer: str = Field(
        ...,
        min_length=1,
        description="Propuesta de respuesta cordial y profesional para el cliente en español."
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Nivel de certeza de la clasificación entre 0.0 y 1.0."
    )
    category: TicketCategory = Field(
        ...,
        description="Categoría del ticket: billing, technical, account u other."
    )
    actions: List[str] = Field(
        ...,
        min_length=1,
        description="Lista de acciones recomendadas y concretas para el agente humano de soporte."
    )
    
    @field_validator("actions")
    @classmethod
    def validate_actions(cls, v: List[str]) -> List[str]:
        cleaned = [item.strip() for item in v if item.strip()]
        if not cleaned:
            raise ValueError("actions debe contener al menos una acción no vacía.")
        return cleaned

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category(cls, v: Any) -> Any:
        if isinstance(v, str):
            v_clean = v.strip().lower()
            # Mapeo tolerante en caso de pequeñas variaciones lingüísticas
            mapping = {
                "facturacion": "billing",
                "facturación": "billing",
                "billing": "billing",
                "pago": "billing",
                "tecnico": "technical",
                "técnico": "technical",
                "technical": "technical",
                "cuenta": "account",
                "account": "account",
                "usuario": "account",
                "otro": "other",
                "otros": "other",
                "other": "other",
            }
            return mapping.get(v_clean, v_clean)
        return v


class TokenUsage(BaseModel):
    """Conteo de tokens consumidos."""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class TriageExecutionMetadata(BaseModel):
    """Metadatos de la ejecución para observabilidad."""
    provider: str
    model: str
    prompt_version: str
    tokens: TokenUsage
    latency_seconds: float
    cost_usd: float
    cached: bool = False
    retries_used: int = 0
    guardrail_triggered: Optional[str] = None


class TriageResult(BaseModel):
    """Resultado completo que combina el contrato de triage con metadatos de ejecución."""
    response: TriageResponse
    metadata: TriageExecutionMetadata