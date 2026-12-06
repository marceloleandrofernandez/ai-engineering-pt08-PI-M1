"""
Evaluador LLM-as-judge para auditar la calidad cualitativa de answer y actions
en una escala 1-5 usando temperature=0.0 y validación estricta con Pydantic.
"""

from dataclasses import dataclass
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.llm_client import (
    ContractValidationError,
    LLMProvider,
    extract_json_from_text,
    get_provider,
)
from src.metrics import calculate_cost_usd
from src.schemas import TokenUsage

JUDGE_SYSTEM_PROMPT = """Eres un auditor estricto de calidad para un sistema de soporte técnico Nivel 1 (Nubbix).
Recibirás el ticket original del cliente, la categoría asignada, el borrador de respuesta (answer)
y la lista de acciones sugeridas para el agente humano (actions).

Evalúa en escala entera de 1 a 5 (1 = muy deficiente, 5 = excelente):
1. answer_quality (1-5):
   - Claridad, tono cordial/empático en español y utilidad real para el cliente.
   - HONESTIDAD OPERATIVA (crítico): penaliza a <=3 si el borrador inventa acciones ya ejecutadas en backend
     (ej. "ya reenvié tu factura", "ya generé el reembolso") o promete adjuntos/plazos inexistentes.
2. actions_quality (1-5):
   - Qué tan concretas, accionables y específicas al problema son las acciones para el agente N1.

Devuelve ÚNICAMENTE un objeto JSON válido con este formato:
{
  "answer_quality": 4,
  "actions_quality": 5,
  "overall_score": 4.5,
  "reasoning": "Breve justificación objetiva en 1 o 2 oraciones."
}"""


class JudgeScore(BaseModel):
    """Contrato estricto de evaluación del juez."""

    model_config = ConfigDict(str_strip_whitespace=True)

    answer_quality: int = Field(..., ge=1, le=5)
    actions_quality: int = Field(..., ge=1, le=5)
    overall_score: float = Field(..., ge=1.0, le=5.0)
    reasoning: str = Field(..., min_length=1)


@dataclass(frozen=True)
class JudgeEvaluation:
    """Resultado de una evaluación individual con su consumo de juez."""

    score: JudgeScore
    usage: TokenUsage
    latency_seconds: float
    cost_usd: float
    provider: str
    model: str


def evaluate_with_judge(
    query: str,
    category: str,
    answer: str,
    actions: list[str],
    provider: LLMProvider | None = None,
    max_retries: int = 1,
) -> JudgeEvaluation:
    """Evalúa un par (answer, actions) con temperature=0.0 y retorna JudgeEvaluation."""
    judge_provider = provider or get_provider()
    payload_text = json.dumps(
        {
            "ticket_cliente": query,
            "categoria_asignada": category,
            "answer": answer,
            "actions": actions,
        },
        ensure_ascii=False,
        indent=2,
    )

    total_prompt = 0
    total_completion = 0
    total_tokens = 0
    total_latency = 0.0
    last_error: str | None = None
    last_model = ""

    for attempt in range(max_retries + 1):
        system_prompt = JUDGE_SYSTEM_PROMPT
        if last_error is not None:
            system_prompt += (
                f"\n\nCORRECCIÓN OBLIGATORIA: tu JSON anterior fue inválido ({last_error})."
            )

        raw = judge_provider.generate(
            system_prompt=system_prompt,
            user_message=f"Evalúa esta salida de triage:\n{payload_text}",
            temperature=0.0,
            max_tokens=250,
        )
        last_model = raw.model
        total_prompt += raw.usage.prompt_tokens
        total_completion += raw.usage.completion_tokens
        total_tokens += raw.usage.total_tokens
        total_latency += raw.latency_seconds

        try:
            parsed: dict[str, Any] = extract_json_from_text(raw.raw_text)
            score = JudgeScore.model_validate(parsed)
            usage = TokenUsage(
                prompt_tokens=total_prompt,
                completion_tokens=total_completion,
                total_tokens=total_tokens,
            )
            return JudgeEvaluation(
                score=score,
                usage=usage,
                latency_seconds=total_latency,
                cost_usd=calculate_cost_usd(
                    model=last_model,
                    prompt_tokens=total_prompt,
                    completion_tokens=total_completion,
                ),
                provider=raw.provider,
                model=last_model,
            )
        except (ValueError, ValidationError) as exc:
            last_error = str(exc)

    raise ContractValidationError(
        f"El juez no devolvió una evaluación válida tras {max_retries + 1} intentos: {last_error}"
    )
