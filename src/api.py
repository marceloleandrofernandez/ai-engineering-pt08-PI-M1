"""
API HTTP con FastAPI para el servicio de triage de soporte de Nubbix.
Reutiliza exactamente el mismo pipeline (guardrails, caché MD5, prompts YAML,
cliente LLM multi-proveedor y registro en metrics.jsonl) que la CLI.

Ejecución local:
    uvicorn src.api:app --reload
"""

from contextlib import asynccontextmanager
import os
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from src.llm_client import ContractValidationError, LLMProviderError
from src.main import _load_project_env, run_triage
from src.metrics import calculate_cost_usd
from src.schemas import (
    TriageExecutionMetadata,
    TriageResponse,
    TriageResult,
)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Carga variables de entorno al iniciar el servidor."""
    _load_project_env()
    yield


app = FastAPI(
    title="Nubbix Support Triage API",
    description="Servicio de clasificación, respuesta y sugerencia de acciones para tickets de soporte N1.",
    version="1.0.0",
    lifespan=lifespan,
)


class TriageRequest(BaseModel):
    """Payload de entrada para el endpoint de triage."""

    model_config = ConfigDict(
        str_strip_whitespace=True,
        json_schema_extra={
            "examples": [
                {
                    "query": "No me llega la factura de este mes y la necesito para contabilidad.",
                    "provider": None,
                    "prompt_version": None,
                    "model": None,
                    "use_cache": True,
                }
            ]
        },
    )

    query: str = Field(..., min_length=1, description="Consulta del cliente en texto libre.")
    provider: str | None = Field(default=None, description="Proveedor LLM (gemini | openai).")
    prompt_version: str | None = Field(default=None, description="Versión del prompt YAML.")
    model: str | None = Field(default=None, description="Modelo específico del proveedor.")
    use_cache: bool = Field(default=True, description="Habilita caché MD5 para consultas repetidas.")


def _execute_triage(payload: TriageRequest):
    _load_project_env()
    try:
        return run_triage(
            query=payload.query,
            provider_name=payload.provider,
            prompt_version=payload.prompt_version,
            model=payload.model,
            log_metrics=True,
            use_cache=payload.use_cache,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (LLMProviderError, ContractValidationError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    """Redirige la raíz a la documentación interactiva Swagger."""
    return RedirectResponse(url="/docs")


@app.get("/health")
def health_check() -> dict[str, str]:
    """Verifica que el servicio HTTP esté activo."""
    return {"status": "ok", "service": "nubbix-support-triage"}


@app.post("/triage", response_model=TriageResponse)
def triage_ticket(payload: TriageRequest, response: Response) -> TriageResponse:
    """
    Ejecuta el triage y devuelve estrictamente el contrato {answer, confidence, category, actions}.
    Expone metadatos operativos en headers HTTP.
    """
    result = _execute_triage(payload)
    response.headers["X-Provider"] = result.provider
    response.headers["X-Model"] = result.model
    response.headers["X-Cached"] = str(result.cached).lower()
    if result.guardrail_triggered:
        response.headers["X-Guardrail-Triggered"] = result.guardrail_triggered
    return result.triage


@app.post("/triage/detailed", response_model=TriageResult)
def triage_ticket_detailed(payload: TriageRequest) -> TriageResult:
    """Devuelve el contrato de triage junto con metadatos completos de observabilidad."""
    result = _execute_triage(payload)
    cost_usd = (
        0.0
        if result.cached or result.provider == "guardrail"
        else calculate_cost_usd(
            model=result.model,
            prompt_tokens=result.usage.prompt_tokens,
            completion_tokens=result.usage.completion_tokens,
        )
    )
    metadata = TriageExecutionMetadata(
        provider=result.provider,
        model=result.model,
        prompt_version=payload.prompt_version or os.getenv("DEFAULT_PROMPT_VERSION") or "v2_fewshot",
        tokens=result.usage,
        latency_seconds=round(result.latency_seconds, 4),
        cost_usd=cost_usd,
        cached=result.cached,
        retries_used=result.retries_used,
        guardrail_triggered=result.guardrail_triggered,
    )
    return TriageResult(response=result.triage, metadata=metadata)
