"""
Cálculo auditable de costos por token y registro append-only de métricas en data/metrics.jsonl.
Lee las tarifas desde config/pricing.yaml para evitar valores hardcodeados en el código.
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from typing import Any

import yaml

from src.schemas import TokenUsage

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_METRICS_PATH = PROJECT_ROOT / "data" / "metrics.jsonl"
DEFAULT_PRICING_PATH = PROJECT_ROOT / "config" / "pricing.yaml"
DEFAULT_TTL_HOURS = 24

# Evita repetir la advertencia de tarifas vencidas en ejecuciones batch (ej. evals).
_stale_warning_emitted = False


def _parse_updated_at(raw_value: Any) -> datetime | None:
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw_value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _warn_if_pricing_stale(updated_at_raw: Any, ttl_hours: int) -> None:
    global _stale_warning_emitted
    if _stale_warning_emitted:
        return

    updated_at = _parse_updated_at(updated_at_raw)
    if updated_at is None:
        print(
            "Advertencia: config/pricing.yaml no tiene un 'updated_at' válido; "
            "no se puede verificar la vigencia de las tarifas.",
            file=sys.stderr,
        )
        _stale_warning_emitted = True
        return

    age = datetime.now(timezone.utc) - updated_at
    if age > timedelta(hours=ttl_hours):
        hours_old = round(age.total_seconds() / 3600, 1)
        print(
            f"Advertencia: las tarifas en config/pricing.yaml tienen {hours_old}h de antigüedad "
            f"(TTL: {ttl_hours}h). Considerá actualizar los precios.",
            file=sys.stderr,
        )
        _stale_warning_emitted = True


def load_pricing_table(
    pricing_path: Path | None = None,
) -> dict[str, tuple[float, float]]:
    """
    Carga la tabla de tarifas desde config/pricing.yaml y verifica su vigencia (TTL 24h).

    TODO (Nivel 2 - futuro): implementar un script o sincronizador con caché local TTL 24h
    que consulte un catálogo comunitario actualizado (ej. model_prices_and_context_window.json
    de LiteLLM en GitHub, o librerías como tokencost / genai-prices) y actualice el caché
    local manteniendo config/pricing.yaml como fallback offline si no hay conexión.
    """
    target_path = pricing_path or DEFAULT_PRICING_PATH
    if not target_path.exists():
        print(
            f"Advertencia: no se encontró {target_path}; los costos se registrarán en 0.0.",
            file=sys.stderr,
        )
        return {}

    with target_path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}

    if not isinstance(data, dict):
        raise ValueError(f"Formato inválido en {target_path}: se esperaba un diccionario YAML.")

    ttl_hours = int(data.get("ttl_hours", DEFAULT_TTL_HOURS))
    _warn_if_pricing_stale(data.get("updated_at"), ttl_hours=ttl_hours)

    raw_models = data.get("models") or {}
    pricing: dict[str, tuple[float, float]] = {}
    for model_name, rates in raw_models.items():
        if isinstance(rates, dict) and "input_per_1m" in rates and "output_per_1m" in rates:
            pricing[str(model_name)] = (
                float(rates["input_per_1m"]),
                float(rates["output_per_1m"]),
            )
    return pricing


def calculate_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    pricing_path: Path | None = None,
) -> float:
    """
    Calcula el costo estimado en USD para una llamada según config/pricing.yaml.
    Si el modelo no está registrado, devuelve 0.0 con aviso en stderr.
    """
    if prompt_tokens <= 0 and completion_tokens <= 0:
        return 0.0

    pricing_table = load_pricing_table(pricing_path=pricing_path)
    rates = pricing_table.get(model)
    if rates is None:
        print(
            f"Advertencia: modelo '{model}' sin tarifa registrada en config/pricing.yaml; cost_usd=0.0.",
            file=sys.stderr,
        )
        return 0.0

    input_rate, output_rate = rates
    input_cost = (max(0, prompt_tokens) / 1_000_000.0) * input_rate
    output_cost = (max(0, completion_tokens) / 1_000_000.0) * output_rate
    return round(input_cost + output_cost, 8)


def build_metric_entry(
    provider: str,
    model: str,
    prompt_version: str,
    usage: TokenUsage,
    latency_seconds: float,
    retries: int = 0,
    status: str = "ok",
    error: str | None = None,
    guardrail_triggered: str | None = None,
    cached: bool = False,
    pricing_path: Path | None = None,
) -> dict[str, Any]:
    """Construye el registro estructurado listo para serializar en JSONL."""
    cost_usd = calculate_cost_usd(
        model=model,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        pricing_path=pricing_path,
    )
    entry: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "provider": provider,
        "model": model,
        "prompt_version": prompt_version,
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "total_tokens": usage.total_tokens,
        "latency_s": round(latency_seconds, 4),
        "cost_usd": cost_usd,
        "retries": retries,
        "cached": cached,
        "status": status,
    }
    if guardrail_triggered is not None:
        entry["guardrail_triggered"] = guardrail_triggered
    if error is not None:
        entry["error"] = error
    return entry


def record_metric(
    provider: str,
    model: str,
    prompt_version: str,
    usage: TokenUsage,
    latency_seconds: float,
    retries: int = 0,
    status: str = "ok",
    error: str | None = None,
    guardrail_triggered: str | None = None,
    cached: bool = False,
    metrics_path: Path | None = None,
    pricing_path: Path | None = None,
) -> dict[str, Any]:
    """Calcula el costo y agrega una línea JSON al archivo append-only data/metrics.jsonl."""
    target_path = metrics_path or DEFAULT_METRICS_PATH
    target_path.parent.mkdir(parents=True, exist_ok=True)

    entry = build_metric_entry(
        provider=provider,
        model=model,
        prompt_version=prompt_version,
        usage=usage,
        latency_seconds=latency_seconds,
        retries=retries,
        status=status,
        error=error,
        guardrail_triggered=guardrail_triggered,
        cached=cached,
        pricing_path=pricing_path,
    )
    with target_path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry
