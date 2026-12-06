"""
Entrypoint CLI para el servicio de triage de soporte de Nubbix.
Recibe una consulta en texto libre y devuelve el JSON validado en stdout.
"""

import argparse
import os
from pathlib import Path
import sys
import time

from dotenv import load_dotenv

from src.cache import TriageCache, build_cache_key
from src.guardrail import InputGuardrail, OutputGuardrail
from src.llm_client import (
    LLMClientError,
    ValidatedTriageResult,
    generate_validated_triage,
    get_provider,
)
from src.metrics import record_metric
from src.prompt_loader import load_prompt
from src.schemas import TokenUsage

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_project_env() -> None:
    """Carga el .env de la raíz del repositorio sin depender del cwd."""
    env_path = PROJECT_ROOT / ".env"
    if env_path.exists():
        load_dotenv(env_path)


def _get_env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return float(raw) if raw else default


def _get_env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw else default


def run_triage(
    query: str,
    provider_name: str | None = None,
    prompt_version: str | None = None,
    model: str | None = None,
    log_metrics: bool = True,
    use_cache: bool = True,
) -> ValidatedTriageResult:
    """
    Ejecuta el pipeline completo de triage para una consulta y devuelve
    la respuesta validada junto con sus metadatos de consumo.
    """
    if not query or not query.strip():
        raise ValueError("La consulta no puede estar vacía.")

    resolved_prompt_name = (
        prompt_version or os.getenv("DEFAULT_PROMPT_VERSION") or "v2_fewshot"
    )

    input_guard = InputGuardrail()
    output_guard = OutputGuardrail()
    is_safe_input, input_flag, sanitized_query = input_guard.evaluate(query)
    if not is_safe_input:
        _, _, safe_triage = output_guard.validate_and_sanitize(
            response=output_guard.build_blocked_response(input_flag or "BLOCKED"),
            flagged_reason=input_flag,
        )
        if log_metrics:
            record_metric(
                provider="guardrail",
                model="guardrail",
                prompt_version=resolved_prompt_name,
                usage=TokenUsage(),
                latency_seconds=0.0,
                retries=0,
                status="blocked",
                guardrail_triggered=input_flag,
            )
        return ValidatedTriageResult(
            triage=safe_triage,
            usage=TokenUsage(),
            latency_seconds=0.0,
            retries_used=0,
            provider="guardrail",
            model="guardrail",
            guardrail_triggered=input_flag,
        )

    prompt = load_prompt(resolved_prompt_name)
    provider = get_provider(provider_name=provider_name, model=model)
    resolved_model = getattr(provider, "model", model or "unknown")

    cache = TriageCache()
    cache_key = build_cache_key(
        query=sanitized_query,
        provider=provider.provider_name,
        model=resolved_model,
        prompt_version=resolved_prompt_name,
    )
    if use_cache:
        cache_start = time.perf_counter()
        cached_triage = cache.get(cache_key)
        if cached_triage is not None:
            cache_latency = time.perf_counter() - cache_start
            if log_metrics:
                record_metric(
                    provider=provider.provider_name,
                    model=resolved_model,
                    prompt_version=resolved_prompt_name,
                    usage=TokenUsage(),
                    latency_seconds=cache_latency,
                    retries=0,
                    status="cache_hit",
                    cached=True,
                )
            return ValidatedTriageResult(
                triage=cached_triage,
                usage=TokenUsage(),
                latency_seconds=cache_latency,
                retries_used=0,
                provider=provider.provider_name,
                model=resolved_model,
                cached=True,
            )

    temperature = (
        prompt.temperature
        if prompt.temperature is not None
        else _get_env_float("LLM_TEMPERATURE", 0.1)
    )
    max_tokens = (
        prompt.max_tokens
        if prompt.max_tokens is not None
        else _get_env_int("LLM_MAX_TOKENS", 300)
    )
    max_retries = _get_env_int("MAX_RETRIES", 2)

    user_message = prompt.render_user_message(sanitized_query)
    try:
        result = generate_validated_triage(
            provider=provider,
            system_prompt=prompt.system,
            user_message=user_message,
            temperature=temperature,
            max_tokens=max_tokens,
            max_contract_retries=max_retries,
        )
    except LLMClientError as exc:
        if log_metrics:
            record_metric(
                provider=provider.provider_name,
                model=resolved_model,
                prompt_version=resolved_prompt_name,
                usage=TokenUsage(),
                latency_seconds=0.0,
                retries=0,
                status="error",
                error=str(exc),
            )
        raise

    is_safe_output, output_flag, final_triage = output_guard.validate_and_sanitize(
        result.triage
    )
    if use_cache and is_safe_output:
        cache.set(cache_key, final_triage)

    final_result = ValidatedTriageResult(
        triage=final_triage,
        usage=result.usage,
        latency_seconds=result.latency_seconds,
        retries_used=result.retries_used,
        provider=result.provider,
        model=result.model,
        guardrail_triggered=None if is_safe_output else output_flag,
        cached=False,
    )

    if log_metrics:
        record_metric(
            provider=final_result.provider,
            model=final_result.model,
            prompt_version=resolved_prompt_name,
            usage=final_result.usage,
            latency_seconds=final_result.latency_seconds,
            retries=final_result.retries_used,
            status="ok" if is_safe_output else "blocked_output",
            guardrail_triggered=final_result.guardrail_triggered,
            cached=False,
        )
    return final_result


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="CLI de triage automático de tickets de soporte Nubbix."
    )
    parser.add_argument(
        "query",
        nargs="?",
        help="Consulta del cliente en texto libre.",
    )
    parser.add_argument(
        "-q",
        "--query",
        dest="query_flag",
        help="Consulta del cliente (alternativa al argumento posicional).",
    )
    parser.add_argument(
        "-p",
        "--provider",
        default=None,
        help="Proveedor LLM a utilizar (gemini | openai). Por defecto usa DEFAULT_PROVIDER.",
    )
    parser.add_argument(
        "--prompt-version",
        default=None,
        help="Nombre del archivo YAML en prompts/ (ej. v1_zeroshot).",
    )
    parser.add_argument(
        "-m",
        "--model",
        default=None,
        help="Sobrescribe el modelo configurado para el proveedor.",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Imprime el JSON en una sola línea sin indentación.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Desactiva la caché MD5 para esta ejecución.",
    )
    return parser


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def main() -> int:
    _configure_utf8_streams()
    _load_project_env()

    parser = _build_parser()
    args = parser.parse_args()
    query = args.query_flag if args.query_flag is not None else args.query

    if not query or not query.strip():
        print(
            "Error: debes proporcionar una consulta por argumento o con --query.",
            file=sys.stderr,
        )
        return 1

    try:
        result = run_triage(
            query=query,
            provider_name=args.provider,
            prompt_version=args.prompt_version,
            model=args.model,
            use_cache=not args.no_cache,
        )
    except (ValueError, FileNotFoundError, LLMClientError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    indent = None if args.compact else 2
    print(result.triage.model_dump_json(indent=indent))
    return 0


if __name__ == "__main__":
    sys.exit(main())
