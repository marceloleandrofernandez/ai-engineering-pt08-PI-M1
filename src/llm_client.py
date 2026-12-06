"""
Cliente LLM multi-proveedor y validación de contrato con reintentos.
Define la abstracción LLMProvider, implementaciones para Gemini y OpenAI,
la fábrica de proveedores y el ciclo de validación Pydantic con feedback de errores.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
import json
import os
import re
import time
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from openai import (
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    InternalServerError,
    OpenAI,
    RateLimitError,
)
from pydantic import ValidationError

from src.schemas import TokenUsage, TriageResponse


class LLMClientError(Exception):
    """Error base para fallos en la capa de cliente LLM."""


class LLMProviderError(LLMClientError):
    """Error de configuración, autenticación o fallo transitorio agotado en la API."""


class ContractValidationError(LLMClientError):
    """Se agotaron los reintentos sin obtener un JSON válido para TriageResponse."""


@dataclass(frozen=True)
class LLMRawResponse:
    """Respuesta cruda normalizada que debe devolver cualquier proveedor."""

    raw_text: str
    usage: TokenUsage
    latency_seconds: float
    provider: str
    model: str


@dataclass(frozen=True)
class ValidatedTriageResult:
    """Resultado completo tras validar el contrato Pydantic y acumular métricas."""

    triage: TriageResponse
    usage: TokenUsage
    latency_seconds: float
    retries_used: int
    provider: str
    model: str
    guardrail_triggered: str | None = None
    cached: bool = False


class LLMProvider(ABC):
    """Interfaz común para desacoplar la lógica de triage de cada SDK proveedor."""

    provider_name: str

    @abstractmethod
    def generate(
        self,
        system_prompt: str,
        user_message: str,
        temperature: float,
        max_tokens: int,
    ) -> LLMRawResponse:
        """Ejecuta una llamada de inferencia y devuelve texto crudo más metadatos."""


def _validate_api_key(key: str, env_var: str) -> str:
    if not key or key.startswith("tu_"):
        raise LLMProviderError(
            f"{env_var} no está configurada o mantiene el valor de ejemplo."
        )
    return key


class GeminiProvider(LLMProvider):
    """Implementación de LLMProvider usando el SDK oficial google-genai."""

    provider_name = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        max_api_retries: int = 2,
    ) -> None:
        resolved_key = _validate_api_key(
            api_key or os.getenv("GEMINI_API_KEY", ""),
            "GEMINI_API_KEY",
        )
        self.model = model or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        self.max_api_retries = max(0, max_api_retries)
        self._client = genai.Client(api_key=resolved_key)

    def generate(
        self,
        system_prompt: str,
        user_message: str,
        temperature: float,
        max_tokens: int,
    ) -> LLMRawResponse:
        last_error: Exception | None = None

        for attempt in range(self.max_api_retries + 1):
            start = time.perf_counter()
            try:
                response = self._client.models.generate_content(
                    model=self.model,
                    contents=user_message,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=temperature,
                        max_output_tokens=max_tokens,
                        response_mime_type="application/json",
                    ),
                )
                latency = time.perf_counter() - start
                raw_text = getattr(response, "text", None) or ""
                usage = self._extract_usage(response)
                return LLMRawResponse(
                    raw_text=raw_text,
                    usage=usage,
                    latency_seconds=latency,
                    provider=self.provider_name,
                    model=self.model,
                )
            except genai_errors.ServerError as exc:
                last_error = exc
            except genai_errors.ClientError as exc:
                if exc.code != 429:
                    raise LLMProviderError(f"Error de cliente en Gemini ({exc.code}): {exc}") from exc
                last_error = exc

            if attempt == self.max_api_retries:
                break
            wait_seconds = self._extract_retry_delay_seconds(last_error, default_seconds=float(2**attempt))
            time.sleep(wait_seconds)

        raise LLMProviderError(
            f"Gemini falló tras {self.max_api_retries + 1} intentos de API: {last_error}"
        ) from last_error

    @staticmethod
    def _extract_retry_delay_seconds(exc: Exception, default_seconds: float) -> float:
        """Lee el tiempo de espera sugerido por Gemini en errores 429 (con tope de 65s)."""
        message = str(exc)
        match = re.search(r"retry in (\d+(?:\.\d+)?)s", message, re.IGNORECASE) or re.search(
            r"'retryDelay':\s*'(\d+(?:\.\d+)?)s'", message
        )
        if not match:
            return default_seconds
        return min(float(match.group(1)) + 1.0, 65.0)

    @staticmethod
    def _extract_usage(response: Any) -> TokenUsage:
        usage = getattr(response, "usage_metadata", None)
        if usage is None:
            return TokenUsage()
        prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        completion_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        total_tokens = int(getattr(usage, "total_token_count", prompt_tokens + completion_tokens) or 0)
        return TokenUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )


class OpenAIProvider(LLMProvider):
    """Implementación de LLMProvider usando el SDK oficial de OpenAI."""

    provider_name = "openai"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float = 30.0,
        max_api_retries: int = 2,
    ) -> None:
        resolved_key = _validate_api_key(
            api_key or os.getenv("OPENAI_API_KEY", ""),
            "OPENAI_API_KEY",
        )
        self.model = model or os.getenv("OPENAI_MODEL") or os.getenv("DEFAULT_MODEL", "gpt-4o-mini")
        self.max_api_retries = max(0, max_api_retries)
        # max_retries=0 en el SDK para controlar explícitamente el backoff y medir la latencia real.
        self._client = OpenAI(api_key=resolved_key, timeout=timeout_seconds, max_retries=0)

    def generate(
        self,
        system_prompt: str,
        user_message: str,
        temperature: float,
        max_tokens: int,
    ) -> LLMRawResponse:
        transient_errors = (APITimeoutError, APIConnectionError, InternalServerError)
        last_error: Exception | None = None

        for attempt in range(self.max_api_retries + 1):
            start = time.perf_counter()
            try:
                response = self._client.chat.completions.create(
                    model=self.model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_message},
                    ],
                )
                latency = time.perf_counter() - start
                raw_text = response.choices[0].message.content or ""
                usage = self._extract_usage(response)
                return LLMRawResponse(
                    raw_text=raw_text,
                    usage=usage,
                    latency_seconds=latency,
                    provider=self.provider_name,
                    model=self.model,
                )
            except AuthenticationError as exc:
                raise LLMProviderError(f"Error de autenticación en OpenAI: {exc}") from exc
            except RateLimitError as exc:
                if getattr(exc, "code", None) == "insufficient_quota" or "credits" in str(exc).lower():
                    raise LLMProviderError(f"Cuota o créditos agotados en OpenAI: {exc}") from exc
                last_error = exc
            except transient_errors as exc:
                last_error = exc

            if attempt == self.max_api_retries:
                break
            time.sleep(2**attempt)

        raise LLMProviderError(
            f"OpenAI falló tras {self.max_api_retries + 1} intentos de API: {last_error}"
        ) from last_error

    @staticmethod
    def _extract_usage(response: Any) -> TokenUsage:
        usage = getattr(response, "usage", None)
        if usage is None:
            return TokenUsage()
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", prompt_tokens + completion_tokens) or 0)
        return TokenUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )


def get_provider(provider_name: str | None = None, model: str | None = None) -> LLMProvider:
    """Instancia el proveedor configurado por parámetro o variable DEFAULT_PROVIDER."""
    name = (provider_name or os.getenv("DEFAULT_PROVIDER", "gemini")).strip().lower()
    providers: dict[str, type[LLMProvider]] = {
        "gemini": GeminiProvider,
        "openai": OpenAIProvider,
    }
    provider_cls = providers.get(name)
    if provider_cls is None:
        valid = ", ".join(sorted(providers))
        raise LLMProviderError(f"Proveedor no soportado: '{name}'. Opciones válidas: {valid}")
    return provider_cls(model=model)


def extract_json_from_text(raw_text: str) -> dict[str, Any]:
    """Extrae el primer objeto JSON válido desde texto plano o bloques markdown."""
    text = raw_text.strip()
    if not text:
        raise ValueError("El modelo devolvió una respuesta vacía.")

    for candidate in _json_candidates(text):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    first_brace = text.find("{")
    if first_brace != -1:
        try:
            parsed, _ = json.JSONDecoder().raw_decode(text[first_brace:])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    raise ValueError(f"No se pudo extraer un objeto JSON válido: {text[:150]}")


def _json_candidates(text: str) -> list[str]:
    candidates = [text]
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if fenced:
        candidates.append(fenced.group(1).strip())
    return candidates


def generate_validated_triage(
    provider: LLMProvider,
    system_prompt: str,
    user_message: str,
    temperature: float,
    max_tokens: int,
    max_contract_retries: int = 2,
) -> ValidatedTriageResult:
    """
    Ejecuta el proveedor LLM y valida la salida contra TriageResponse.
    Si falla el parsing JSON o Pydantic, reintenta comunicando el error exacto.
    """
    if not user_message.strip():
        raise ValueError("El mensaje de usuario no puede estar vacío.")

    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_tokens = 0
    total_latency = 0.0
    last_error: str | None = None
    last_model = ""

    for attempt in range(max_contract_retries + 1):
        effective_system = system_prompt
        if last_error is not None:
            effective_system = (
                f"{system_prompt}\n\n"
                f"CORRECCIÓN OBLIGATORIA: tu respuesta anterior no cumplió el contrato JSON "
                f"({last_error}). Devuelve únicamente un JSON válido corregido."
            )

        raw_result = provider.generate(
            system_prompt=effective_system,
            user_message=user_message,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        last_model = raw_result.model
        total_prompt_tokens += raw_result.usage.prompt_tokens
        total_completion_tokens += raw_result.usage.completion_tokens
        total_tokens += raw_result.usage.total_tokens
        total_latency += raw_result.latency_seconds

        try:
            payload = extract_json_from_text(raw_result.raw_text)
            triage = TriageResponse.model_validate(payload)
            return ValidatedTriageResult(
                triage=triage,
                usage=TokenUsage(
                    prompt_tokens=total_prompt_tokens,
                    completion_tokens=total_completion_tokens,
                    total_tokens=total_tokens,
                ),
                latency_seconds=total_latency,
                retries_used=attempt,
                provider=raw_result.provider,
                model=last_model,
            )
        except (ValueError, ValidationError) as exc:
            last_error = str(exc)

    raise ContractValidationError(
        f"No se pudo validar el contrato tras {max_contract_retries + 1} intentos: {last_error}"
    )
