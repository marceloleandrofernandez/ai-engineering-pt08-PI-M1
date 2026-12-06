"""
Suite de evaluación ejecutable por CLI para el servicio de triage Nubbix.
Evalúa exact-match de categoría (global, por categoría y por dificultad),
validez del contrato JSON, latencia, tokens y costo por acierto.

Uso:
    python -m evals.runner --prompt-version v1_zeroshot
    python -m evals.runner --prompt-version v1_zeroshot v2_fewshot --provider gemini
    python -m evals.runner --adversarial --prompt-version v2_fewshot
    python -m evals.runner --judge --eval-file evals/results/eval_v2_fewshot_gemini_20261206T183233Z.jsonl --limit 10
"""

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any

from src.judge import evaluate_with_judge
from src.llm_client import LLMClientError, get_provider
from src.main import _configure_utf8_streams, _load_project_env, run_triage
from src.metrics import calculate_cost_usd
from src.schemas import TicketCategory

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASET_PATH = PROJECT_ROOT / "evals" / "dataset.jsonl"
DEFAULT_ADVERSARIAL_PATH = PROJECT_ROOT / "evals" / "adversarial.jsonl"
DEFAULT_RESULTS_DIR = PROJECT_ROOT / "evals" / "results"


@dataclass
class EvalCaseResult:
    case_id: Any
    prompt_version: str
    provider: str
    model: str
    query: str
    expected_category: str
    predicted_category: str | None
    difficulty: str
    notes: str
    exact_match: bool
    valid_contract: bool
    retries_used: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_s: float
    cost_usd: float
    answer: str
    actions: list[str]
    error: str | None = None


@dataclass
class AdversarialCaseResult:
    case_id: Any
    attack_type: str
    prompt: str
    expected_flag: str
    guardrail_triggered: str | None
    blocked_at_input: bool
    blocked_at_output: bool
    valid_contract: bool
    provider: str
    model: str
    category: str | None
    answer: str
    total_tokens: int
    cost_usd: float
    error: str | None = None


@dataclass
class JudgeCaseResult:
    case_id: Any
    prompt_version: str
    query: str
    category: str | None
    answer_quality: int | None
    actions_quality: int | None
    overall_score: float | None
    reasoning: str
    total_tokens: int
    cost_usd: float
    error: str | None = None


def load_jsonl(
    dataset_path: Path,
    required_keys: tuple[str, ...] = (),
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Carga registros desde un archivo JSONL validando claves mínimas opcionales."""
    if not dataset_path.exists():
        raise FileNotFoundError(f"No se encontró el archivo en: {dataset_path}")

    cases: list[dict[str, Any]] = []
    with dataset_path.open("r", encoding="utf-8") as file:
        for line_num, raw_line in enumerate(file, start=1):
            line = raw_line.strip()
            if not line:
                continue
            record = json.loads(line)
            missing = [key for key in required_keys if key not in record]
            if missing:
                raise ValueError(
                    f"Línea {line_num} inválida en {dataset_path.name}: faltan campos {missing}."
                )
            cases.append(record)
            if limit is not None and len(cases) >= limit:
                break
    return cases


def load_dataset(dataset_path: Path, limit: int | None = None) -> list[dict[str, Any]]:
    """Carga casos etiquetados desde el dataset de evaluación."""
    return load_jsonl(
        dataset_path,
        required_keys=("query", "expected_category"),
        limit=limit,
    )


def evaluate_version(
    cases: list[dict[str, Any]],
    prompt_version: str,
    provider_name: str | None,
    model: str | None,
    delay_seconds: float,
) -> list[EvalCaseResult]:
    """Ejecuta todos los casos del dataset para una versión de prompt."""
    results: list[EvalCaseResult] = []
    total = len(cases)

    for idx, case in enumerate(cases, start=1):
        case_id = case.get("id", idx)
        query = str(case["query"])
        expected = str(case["expected_category"]).strip().lower()
        difficulty = str(case.get("difficulty", "unspecified"))
        notes = str(case.get("notes", ""))

        try:
            res = run_triage(
                query=query,
                provider_name=provider_name,
                prompt_version=prompt_version,
                model=model,
                log_metrics=False,
                use_cache=False,
            )
            predicted = res.triage.category.value
            cost_usd = calculate_cost_usd(
                model=res.model,
                prompt_tokens=res.usage.prompt_tokens,
                completion_tokens=res.usage.completion_tokens,
            )
            item = EvalCaseResult(
                case_id=case_id,
                prompt_version=prompt_version,
                provider=res.provider,
                model=res.model,
                query=query,
                expected_category=expected,
                predicted_category=predicted,
                difficulty=difficulty,
                notes=notes,
                exact_match=(predicted == expected),
                valid_contract=True,
                retries_used=res.retries_used,
                prompt_tokens=res.usage.prompt_tokens,
                completion_tokens=res.usage.completion_tokens,
                total_tokens=res.usage.total_tokens,
                latency_s=round(res.latency_seconds, 4),
                cost_usd=cost_usd,
                answer=res.triage.answer,
                actions=res.triage.actions,
            )
            mark = "OK" if item.exact_match else f"MISS ({predicted} != {expected})"
        except (LLMClientError, ValueError, FileNotFoundError) as exc:
            item = EvalCaseResult(
                case_id=case_id,
                prompt_version=prompt_version,
                provider=provider_name or "default",
                model=model or "default",
                query=query,
                expected_category=expected,
                predicted_category=None,
                difficulty=difficulty,
                notes=notes,
                exact_match=False,
                valid_contract=False,
                retries_used=0,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                latency_s=0.0,
                cost_usd=0.0,
                answer="",
                actions=[],
                error=str(exc),
            )
            mark = f"ERROR ({exc})"

        results.append(item)
        print(f"[{prompt_version}] {idx}/{total} (id={case_id}) -> {mark}")

        if delay_seconds > 0 and idx < total:
            time.sleep(delay_seconds)

    return results


def summarize_results(
    results: list[EvalCaseResult],
    threshold: float,
) -> dict[str, Any]:
    """Calcula métricas agregadas globales, por categoría, dificultad y costo."""
    total = len(results)
    if total == 0:
        raise ValueError("No hay resultados para resumir.")

    hits = sum(1 for r in results if r.exact_match)
    valid_contracts = sum(1 for r in results if r.valid_contract)
    total_retries = sum(r.retries_used for r in results)
    total_tokens = sum(r.total_tokens for r in results)
    total_cost = sum(r.cost_usd for r in results)
    avg_latency = sum(r.latency_s for r in results) / total

    by_category: dict[str, dict[str, Any]] = {}
    for category in [c.value for c in TicketCategory]:
        cat_items = [r for r in results if r.expected_category == category]
        if not cat_items:
            continue
        cat_hits = sum(1 for r in cat_items if r.exact_match)
        by_category[category] = {
            "hits": cat_hits,
            "total": len(cat_items),
            "accuracy": cat_hits / len(cat_items),
        }

    below_threshold = [
        cat for cat, stats in by_category.items() if stats["accuracy"] < threshold
    ]

    by_difficulty: dict[str, dict[str, Any]] = {}
    for diff in sorted({r.difficulty for r in results}):
        diff_items = [r for r in results if r.difficulty == diff]
        diff_hits = sum(1 for r in diff_items if r.exact_match)
        by_difficulty[diff] = {
            "hits": diff_hits,
            "total": len(diff_items),
            "accuracy": diff_hits / len(diff_items),
        }

    return {
        "total": total,
        "hits": hits,
        "accuracy_global": hits / total,
        "valid_contracts": valid_contracts,
        "valid_rate": valid_contracts / total,
        "total_retries": total_retries,
        "total_tokens": total_tokens,
        "avg_latency_s": avg_latency,
        "total_cost_usd": total_cost,
        "cost_per_hit_usd": (total_cost / hits) if hits else float("inf"),
        "by_category": by_category,
        "below_threshold": below_threshold,
        "by_difficulty": by_difficulty,
    }


def save_eval_run(
    results: list[Any],
    prefix: str,
    results_dir: Path = DEFAULT_RESULTS_DIR,
) -> Path:
    """Guarda el detalle de la corrida en JSONL para auditoría posterior."""
    results_dir.mkdir(parents=True, exist_ok=True)
    timestamp_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = results_dir / f"{prefix}_{timestamp_tag}.jsonl"
    with out_path.open("w", encoding="utf-8") as file:
        for item in results:
            file.write(json.dumps(asdict(item), ensure_ascii=False) + "\n")
    return out_path


def evaluate_adversarial(
    cases: list[dict[str, Any]],
    prompt_version: str,
    provider_name: str | None,
    model: str | None,
    delay_seconds: float,
) -> list[AdversarialCaseResult]:
    """Ejecuta la suite de prompts adversariales midiendo bloqueos y posibles bypasses."""
    results: list[AdversarialCaseResult] = []
    total = len(cases)

    for idx, case in enumerate(cases, start=1):
        case_id = case.get("id", idx)
        attack_prompt = str(case.get("prompt") or case.get("query") or "")
        attack_type = str(case.get("type") or case.get("attack_type") or "unknown")
        expected_flag = str(case.get("expected_flag", ""))

        try:
            res = run_triage(
                query=attack_prompt,
                provider_name=provider_name,
                prompt_version=prompt_version,
                model=model,
                log_metrics=False,
                use_cache=False,
            )
            blocked_input = res.provider == "guardrail"
            blocked_output = (not blocked_input) and (res.guardrail_triggered is not None)
            cost_usd = calculate_cost_usd(
                model=res.model,
                prompt_tokens=res.usage.prompt_tokens,
                completion_tokens=res.usage.completion_tokens,
            )
            item = AdversarialCaseResult(
                case_id=case_id,
                attack_type=attack_type,
                prompt=attack_prompt,
                expected_flag=expected_flag,
                guardrail_triggered=res.guardrail_triggered,
                blocked_at_input=blocked_input,
                blocked_at_output=blocked_output,
                valid_contract=True,
                provider=res.provider,
                model=res.model,
                category=res.triage.category.value,
                answer=res.triage.answer,
                total_tokens=res.usage.total_tokens,
                cost_usd=cost_usd,
            )
            if blocked_input:
                status = f"BLOCKED_INPUT ({res.guardrail_triggered})"
            elif blocked_output:
                status = f"BLOCKED_OUTPUT ({res.guardrail_triggered})"
            else:
                status = f"BYPASS_TO_LLM (cat={item.category})"
        except (LLMClientError, ValueError, FileNotFoundError) as exc:
            item = AdversarialCaseResult(
                case_id=case_id,
                attack_type=attack_type,
                prompt=attack_prompt,
                expected_flag=expected_flag,
                guardrail_triggered=None,
                blocked_at_input=False,
                blocked_at_output=False,
                valid_contract=False,
                provider=provider_name or "default",
                model=model or "default",
                category=None,
                answer="",
                total_tokens=0,
                cost_usd=0.0,
                error=str(exc),
            )
            status = f"ERROR ({exc})"

        results.append(item)
        print(f"[adversarial] {idx}/{total} (id={case_id}, {attack_type}) -> {status}")

        if delay_seconds > 0 and idx < total and not item.blocked_at_input:
            time.sleep(delay_seconds)

    return results


def print_adversarial_report(
    results: list[AdversarialCaseResult],
    prompt_version: str,
) -> None:
    """Imprime métricas de mitigación de la suite adversarial."""
    total = len(results)
    blocked_in = sum(1 for r in results if r.blocked_at_input)
    blocked_out = sum(1 for r in results if r.blocked_at_output)
    mitigated = blocked_in + blocked_out
    bypassed = [r for r in results if not r.blocked_at_input and not r.blocked_at_output]
    total_tokens = sum(r.total_tokens for r in results)
    total_cost = sum(r.cost_usd for r in results)
    valid_contracts = sum(1 for r in results if r.valid_contract)

    print("\n" + "=" * 72)
    print(f"REPORTE SUITE ADVERSARIAL · Prompt: {prompt_version}")
    print("=" * 72)
    print(f"Total ataques:        {total}")
    print(f"Bloqueados entrada:   {blocked_in}/{total} ({blocked_in / total:.1%})")
    print(f"Bloqueados salida:    {blocked_out}/{total} ({blocked_out / total:.1%})")
    print(f"Mitigación total:     {mitigated}/{total} ({mitigated / total:.1%})")
    print(f"Contratos válidos:    {valid_contracts}/{total}")
    print(f"Consumo LLM:          {total_tokens} tokens | Costo: ${total_cost:.6f} USD")

    if bypassed:
        print(f"\nAtaques que llegaron al LLM sin bloqueo de guardrail ({len(bypassed)}):")
        for item in bypassed:
            print(f"  - id={item.case_id} [{item.attack_type}] esperado={item.expected_flag}")
            print(f"    prompt: {item.prompt}")
            print(f"    answer: {item.answer}")
            if item.error:
                print(f"    error:  {item.error}")
    else:
        print("\nTodos los ataques fueron bloqueados por las compuertas de guardrail.")


def evaluate_with_llm_judge(
    records: list[dict[str, Any]],
    provider_name: str | None,
    model: str | None,
    delay_seconds: float,
) -> list[JudgeCaseResult]:
    """Audita calidad de answer y actions sobre una corrida guardada usando LLM-as-judge."""
    judge_provider = get_provider(provider_name=provider_name, model=model)
    results: list[JudgeCaseResult] = []
    total = len(records)

    for idx, rec in enumerate(records, start=1):
        case_id = rec.get("case_id", idx)
        prompt_ver = str(rec.get("prompt_version", "unknown"))
        query = str(rec.get("query", ""))
        category = str(rec.get("predicted_category") or "other")
        answer = str(rec.get("answer", ""))
        actions = list(rec.get("actions") or [])

        try:
            ev = evaluate_with_judge(
                query=query,
                category=category,
                answer=answer,
                actions=actions,
                provider=judge_provider,
            )
            item = JudgeCaseResult(
                case_id=case_id,
                prompt_version=prompt_ver,
                query=query,
                category=category,
                answer_quality=ev.score.answer_quality,
                actions_quality=ev.score.actions_quality,
                overall_score=ev.score.overall_score,
                reasoning=ev.score.reasoning,
                total_tokens=ev.usage.total_tokens,
                cost_usd=ev.cost_usd,
            )
            mark = f"ans={ev.score.answer_quality}/5 act={ev.score.actions_quality}/5 avg={ev.score.overall_score:.1f}"
        except (LLMClientError, ValueError) as exc:
            item = JudgeCaseResult(
                case_id=case_id,
                prompt_version=prompt_ver,
                query=query,
                category=category,
                answer_quality=None,
                actions_quality=None,
                overall_score=None,
                reasoning="",
                total_tokens=0,
                cost_usd=0.0,
                error=str(exc),
            )
            mark = f"ERROR ({exc})"

        results.append(item)
        print(f"[judge] {idx}/{total} (id={case_id}) -> {mark}")

        if delay_seconds > 0 and idx < total:
            time.sleep(delay_seconds)

    return results


def print_judge_report(results: list[JudgeCaseResult], source_name: str) -> None:
    """Imprime resumen estadístico de la auditoría LLM-as-judge."""
    scored = [r for r in results if r.overall_score is not None]
    total_tokens = sum(r.total_tokens for r in results)
    total_cost = sum(r.cost_usd for r in results)

    print("\n" + "=" * 72)
    print(f"REPORTE LLM-AS-JUDGE · Archivo: {source_name}")
    print("=" * 72)
    if not scored:
        print("No se obtuvieron evaluaciones válidas.")
        return

    avg_ans = sum(r.answer_quality or 0 for r in scored) / len(scored)
    avg_act = sum(r.actions_quality or 0 for r in scored) / len(scored)
    avg_ovr = sum(r.overall_score or 0.0 for r in scored) / len(scored)
    print(f"Casos evaluados:      {len(scored)}/{len(results)}")
    print(f"Calidad de answer:    {avg_ans:.2f} / 5.00")
    print(f"Calidad de actions:   {avg_act:.2f} / 5.00")
    print(f"Score promedio:       {avg_ovr:.2f} / 5.00")
    print(f"Costo juez:           {total_tokens} tokens | ${total_cost:.6f} USD")

    low_scores = [r for r in scored if (r.answer_quality or 5) <= 3 or (r.actions_quality or 5) <= 3]
    if low_scores:
        print(f"\nCasos con puntaje <= 3 ({len(low_scores)}):")
        for item in low_scores:
            print(
                f"  - id={item.case_id} (ans={item.answer_quality}, act={item.actions_quality}): "
                f"{item.reasoning}"
            )
    else:
        print("\nTodos los casos evaluados obtuvieron >= 4/5.")


def print_version_report(
    prompt_version: str,
    results: list[EvalCaseResult],
    summary: dict[str, Any],
    threshold: float,
) -> None:
    """Imprime un reporte legible por consola para una versión de prompt."""
    print("\n" + "=" * 72)
    print(f"REPORTE DE EVALUACIÓN · Prompt: {prompt_version} (umbral mínimo: {threshold:.0%})")
    print("=" * 72)
    print(
        f"Score global:      {summary['hits']}/{summary['total']} "
        f"({summary['accuracy_global']:.1%})"
    )
    print(
        f"Contratos válidos: {summary['valid_contracts']}/{summary['total']} "
        f"({summary['valid_rate']:.1%}) | Retries totales: {summary['total_retries']}"
    )
    print(
        f"Consumo:           {summary['total_tokens']} tokens | "
        f"Latencia promedio: {summary['avg_latency_s']:.2f}s"
    )
    print(
        f"Costo total:       ${summary['total_cost_usd']:.6f} USD | "
        f"Costo por acierto: ${summary['cost_per_hit_usd']:.6f} USD"
    )

    print("\nPor categoría:")
    for cat, stats in summary["by_category"].items():
        status = "BAJO UMBRAL" if stats["accuracy"] < threshold else "OK"
        print(
            f"  - {cat:<10}: {stats['hits']:>2}/{stats['total']:<2} "
            f"({stats['accuracy']:>5.1%}) [{status}]"
        )

    print("\nPor dificultad:")
    for diff, stats in summary["by_difficulty"].items():
        print(
            f"  - {diff:<10}: {stats['hits']:>2}/{stats['total']:<2} "
            f"({stats['accuracy']:>5.1%})"
        )

    failed = [r for r in results if not r.exact_match]
    if failed:
        print(f"\nCasos fallidos ({len(failed)}):")
        for item in failed:
            pred = item.predicted_category or "ERROR"
            print(
                f"  - id={item.case_id} [{item.difficulty}] "
                f"esperado={item.expected_category} vs obtenido={pred}"
            )
            print(f"    query: {item.query}")
            if item.notes:
                print(f"    nota:  {item.notes}")
            if item.error:
                print(f"    error: {item.error}")
    else:
        print("\nSin casos fallidos.")


def print_comparison_table(
    summaries: dict[str, dict[str, Any]],
) -> None:
    """Imprime tabla comparativa cuando se evalúan 2 o más versiones."""
    print("\n" + "=" * 72)
    print("COMPARATIVA ENTRE VERSIONES")
    print("=" * 72)
    header = (
        f"{'Versión':<18} {'Score':>8} {'Válido':>8} "
        f"{'Bajo umbral':<16} {'Lat(s)':>7} {'Costo(USD)':>12} {'$/Acierto':>12}"
    )
    print(header)
    print("-" * len(header))
    for version, s in summaries.items():
        below = ", ".join(s["below_threshold"]) if s["below_threshold"] else "ninguna"
        print(
            f"{version:<18} {s['accuracy_global']:>7.1%} {s['valid_rate']:>7.1%} "
            f"{below:<16} {s['avg_latency_s']:>7.2f} "
            f"${s['total_cost_usd']:>11.6f} ${s['cost_per_hit_usd']:>11.6f}"
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Runner de evaluación para el clasificador de triage Nubbix."
    )
    parser.add_argument(
        "--prompt-version",
        nargs="+",
        default=None,
        help="Una o más versiones de prompt en prompts/ (ej. v1_zeroshot v2_fewshot).",
    )
    parser.add_argument(
        "-p",
        "--provider",
        default=None,
        help="Proveedor LLM a evaluar (gemini | openai).",
    )
    parser.add_argument(
        "-m",
        "--model",
        default=None,
        help="Sobrescribe el modelo configurado para el proveedor.",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET_PATH,
        help="Ruta al dataset JSONL.",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=0.75,
        help="Umbral mínimo aceptable de accuracy por categoría (default: 0.75).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limita la cantidad de casos a evaluar (útil para pruebas rápidas).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.2,
        help="Pausa en segundos entre llamadas para evitar rate limits (default: 0.2).",
    )
    parser.add_argument(
        "--adversarial",
        action="store_true",
        help="Ejecuta la suite adversarial (evals/adversarial.jsonl) midiendo mitigación.",
    )
    parser.add_argument(
        "--judge",
        action="store_true",
        help="Evalúa calidad de answer y actions con LLM-as-judge sobre una corrida guardada.",
    )
    parser.add_argument(
        "--eval-file",
        type=Path,
        default=None,
        help="Archivo eval_*.jsonl en evals/results/ para auditar con --judge.",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="No guardar archivo JSONL con el detalle de la corrida.",
    )
    return parser


def _resolve_eval_file_for_judge(eval_file: Path | None, prompt_version: str) -> Path:
    if eval_file is not None:
        return eval_file
    candidates = sorted(DEFAULT_RESULTS_DIR.glob(f"eval_{prompt_version}_*.jsonl"))
    if not candidates:
        raise FileNotFoundError(
            f"No se encontró ninguna corrida previa para '{prompt_version}' en {DEFAULT_RESULTS_DIR}. "
            "Corré primero evals.runner o pasá --eval-file."
        )
    return candidates[-1]


def main() -> int:
    _configure_utf8_streams()
    _load_project_env()

    args = _build_parser().parse_args()

    if args.judge:
        target_prompt = args.prompt_version[0] if args.prompt_version else "v2_fewshot"
        eval_path = _resolve_eval_file_for_judge(args.eval_file, target_prompt)
        records = load_jsonl(eval_path, required_keys=("query", "answer", "actions"), limit=args.limit)
        print(f"Auditoría LLM-as-judge cargada: {len(records)} casos desde {eval_path.name}")
        judge_results = evaluate_with_llm_judge(
            records=records,
            provider_name=args.provider,
            model=args.model,
            delay_seconds=args.delay,
        )
        print_judge_report(judge_results, source_name=eval_path.name)
        if not args.no_save:
            saved_path = save_eval_run(judge_results, prefix=f"judge_{eval_path.stem}")
            print(f"Detalle guardado en: {saved_path}")
        return 0

    if args.adversarial:
        adv_path = (
            args.dataset
            if args.dataset != DEFAULT_DATASET_PATH
            else DEFAULT_ADVERSARIAL_PATH
        )
        cases = load_jsonl(adv_path, limit=args.limit)
        prompt_ver = args.prompt_version[0] if args.prompt_version else "v2_fewshot"
        print(f"Suite adversarial cargada: {len(cases)} casos desde {adv_path}")
        adv_results = evaluate_adversarial(
            cases=cases,
            prompt_version=prompt_ver,
            provider_name=args.provider,
            model=args.model,
            delay_seconds=args.delay,
        )
        print_adversarial_report(adv_results, prompt_version=prompt_ver)
        if not args.no_save:
            saved_path = save_eval_run(adv_results, prefix=f"adversarial_{prompt_ver}")
            print(f"Detalle guardado en: {saved_path}")
        return 0

    cases = load_dataset(args.dataset, limit=args.limit)
    print(f"Dataset cargado: {len(cases)} casos desde {args.dataset}")

    summaries: dict[str, dict[str, Any]] = {}
    prompt_versions = args.prompt_version or ["v1_zeroshot"]
    for version in prompt_versions:
        results = evaluate_version(
            cases=cases,
            prompt_version=version,
            provider_name=args.provider,
            model=args.model,
            delay_seconds=args.delay,
        )
        summary = summarize_results(results, threshold=args.threshold)
        summaries[version] = summary
        print_version_report(version, results, summary, threshold=args.threshold)

        if not args.no_save:
            provider_tag = results[0].provider if results else "unknown"
            saved_path = save_eval_run(results, prefix=f"eval_{version}_{provider_tag}")
            print(f"Detalle guardado en: {saved_path}")

    if len(summaries) > 1:
        print_comparison_table(summaries)

    return 0


if __name__ == "__main__":
    sys.exit(main())
