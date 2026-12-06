# Nubbix Support Triage — Servicio de Clasificación y Respuesta N1

Servicio de triage automatizado para la mesa de soporte Nivel 1 de **Nubbix** (SaaS de gestión para pymes de LATAM, ~400 tickets/día con 60% de consultas repetitivas). Recibe una consulta en texto libre y devuelve un JSON validado con el contrato `{answer, confidence, category, actions}`, registrando observabilidad completa, guardrails de entrada/salida, caché MD5, evaluación automatizada y una API HTTP opcional.

---

## Arquitectura y flujo del pipeline

```text
Consulta usuario
   │
   ▼
[1. InputGuardrail] ──(bloqueado)──► Respuesta segura bajo contrato (0 tokens, $0.0)
   │ (seguro)
   ▼
[2. Caché MD5] ──────(cache hit)───► Respuesta cacheada (<10ms, $0.0)
   │ (miss)
   ▼
[3. Prompt YAML + LLMProvider] ──(Gemini / OpenAI + backoff API)
   │
   ▼
[4. Validación Pydantic + Retry con feedback de error]
   │
   ▼
[5. OutputGuardrail] ──► Verifica fuga de prompt o secretos en answer/actions
   │
   ▼
[6. Observabilidad] ───► Append en data/metrics.jsonl + JSON en stdout / HTTP
```

---

## Estructura del repositorio

```text
.
├── .env.example              # Plantilla de variables de entorno (sin secretos)
├── .gitignore
├── CHANGELOG.md              # Bitácora cronológica de decisiones técnicas
├── README.md
├── requirements.txt
├── config/
│   └── pricing.yaml          # Tarifas auditables por 1M tokens (TTL 24h)
├── data/
│   └── metrics.jsonl         # Log append-only por request (tokens, latencia, costo)
├── evals/
│   ├── __init__.py
│   ├── adversarial.jsonl     # Suite de 10 prompts maliciosos (bonus seguridad)
│   ├── dataset.jsonl         # Dataset curado de 40 tickets etiquetados (10/categoría)
│   ├── runner.py             # Runner CLI: evals, --adversarial y --judge
│   └── results/              # Corridas guardadas para auditoría y comparativas
├── prompts/
│   ├── v1_zeroshot.yaml      # Baseline zero-shot
│   └── v2_fewshot.yaml       # Versión elegida: few-shot + desempate + honestidad N1
└── src/
    ├── __init__.py
    ├── api.py                # API HTTP con FastAPI (extra credit)
    ├── cache.py              # Caché local por hash MD5 (extra credit)
    ├── guardrail.py          # Guardrails de entrada y salida en dos compuertas
    ├── judge.py              # Evaluador LLM-as-judge 1-5 (extra credit)
    ├── llm_client.py         # Abstracción LLMProvider (Gemini + OpenAI) + retries
    ├── main.py               # Entrypoint CLI y orquestación run_triage()
    ├── metrics.py            # Cálculo de costo USD y escritura en metrics.jsonl
    ├── prompt_loader.py      # Carga y render seguro de prompts YAML
    └── schemas.py            # Contrato Pydantic TriageResponse y metadatos
```

---

## Setup e instalación

Requisitos: **Python 3.10+** (probado con Python 3.13) y al menos una API key activa (`GEMINI_API_KEY` u `OPENAI_API_KEY`).

### 1. Clonar e instalar dependencias

**Windows (PowerShell):**
```powershell
git clone https://github.com/marceloleandrofernandez/ai-engineering-pt08-PI-M1.git
cd ai-engineering-pt08-PI-M1
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

**Linux / macOS:**
```bash
git clone https://github.com/marceloleandrofernandez/ai-engineering-pt08-PI-M1.git
cd ai-engineering-pt08-PI-M1
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### 2. Configurar `.env`
Editá `.env` con tus credenciales reales (el archivo `.env` está excluido en `.gitignore`):

```env
GEMINI_API_KEY=tu_gemini_api_key_real
OPENAI_API_KEY=tu_openai_api_key_real

DEFAULT_PROVIDER=gemini
GEMINI_MODEL=gemini-3.5-flash-lite
OPENAI_MODEL=gpt-4o-mini
DEFAULT_PROMPT_VERSION=v2_fewshot

LLM_TEMPERATURE=0.1
LLM_MAX_TOKENS=300
MAX_RETRIES=2
```

---

## Uso

### 1. CLI de triage (`src/main.py`)

`stdout` emite **únicamente JSON válido** conforme al contrato `{answer, confidence, category, actions}` para poder integrarlo directo en pipelines; los diagnósticos van a `stderr`.

```powershell
# Consulta usando la configuración por defecto (gemini + v2_fewshot)
python -m src.main "Necesito actualizar la tarjeta de pago de mi suscripción"

# Seleccionar proveedor o prompt específico
python -m src.main --query "El reporte de caja tira error 500" --provider openai --prompt-version v1_zeroshot

# Desactivar caché MD5 o imprimir en una sola línea
python -m src.main "No me llega el correo de recuperación" --no-cache --compact
```

**Ejemplo real de salida (CLI):**
```json
{
  "answer": "Hola. Para actualizar el medio de pago de tu suscripción, podés ingresar a tu cuenta de Nubbix en la sección de Configuración o Facturación y modificar los datos de tu tarjeta de crédito. Un agente de soporte verificará el estado de tu suscripción y te guiará si encontrás algún inconveniente en el proceso.",
  "confidence": 0.98,
  "category": "billing",
  "actions": [
    "Verificar el estado actual de la suscripción y el método de pago registrado",
    "Enviar enlace directo al portal de gestión de cobros si el cliente lo requiere",
    "Confirmar la correcta actualización de la tarjeta en la pasarela de pagos"
  ]
}
```

### 2. API HTTP con FastAPI (`src/api.py`) — Extra Credit

```powershell
uvicorn src.api:app --reload
```

- Swagger interactivo: `http://127.0.0.1:8000/docs`
- `GET /health`: estado del servicio.
- `POST /triage`: recibe `{"query": "...", "provider": null, "prompt_version": null, "use_cache": true}` y devuelve `{answer, confidence, category, actions}` más headers `X-Provider`, `X-Model`, `X-Cached` y `X-Guardrail-Triggered`.
- `POST /triage/detailed`: devuelve el contrato junto con `metadata` (tokens, latencia, costo USD, caché y guardrails).

### 3. Suite de evaluación (`evals/runner.py`)

```powershell
# Comparativa completa de prompts sobre los 40 casos de evals/dataset.jsonl
# (--delay 4.1 evita el límite de 15 RPM del Free Tier de Gemini)
python -m evals.runner --prompt-version v1_zeroshot v2_fewshot --delay 4.1

# Suite adversarial (10 prompts maliciosos)
python -m evals.runner --adversarial --prompt-version v2_fewshot --delay 4.1

# Auditoría cualitativa con LLM-as-judge sobre una corrida guardada
python -m evals.runner --judge --prompt-version v2_fewshot --limit 10 --delay 4.1
```

---

## Context Engineering y resultados de evaluación

### Proceso de iteración (`v1_zeroshot` → `v2_fewshot`)
1. **Baseline (`prompts/v1_zeroshot.yaml`):** definió rol, criterios de las 4 categorías, delimitador `<ticket>...</ticket>`, `temperature: 0.1`, `max_tokens: 300` y formato JSON. En los 40 casos de `evals/dataset.jsonl` (10 por categoría; `25 easy`, `15 hard`), obtuvo **97.5% (`39/40`)** fallando únicamente en `id=36 [hard]` (*"El enlace de activación que llegó cuando creamos un usuario nuevo da error 404 página no encontrada"* → clasificó `account` en lugar de `technical`). Además, el análisis cualitativo mostró casos donde `v1` afirmaba haber ejecutado acciones aún no realizadas (*"ya he derivado..."*).
2. **Hipótesis para `prompts/v2_fewshot.yaml`:** incorporar **reglas explícitas de desempate** (si un flujo de `account` o `billing` falla por error técnico HTTP/404/403/500/timeout, la causa raíz es `technical`; si una consulta comercial preventa menciona factura, es `other`), **pauta de honestidad operativa** en `answer`, y **4 ejemplos few-shot** cubriendo casos frontera (sin copiar casos del dataset de evaluación).

### Tabla comparativa de evals (`evals/dataset.jsonl`, n=40, `gemini-3.5-flash-lite`)

| Métrica | `v1_zeroshot` | `v2_fewshot` | Diferencia |
|---|---:|---:|---:|
| **Accuracy global** | `39/40` (**97.5%**) | `40/40` (**100.0%**) | **+2.5 pp** |
| **Contratos JSON válidos** | `40/40` (100.0%) | `40/40` (100.0%) | = |
| `billing` (n=10) | 100.0% | 100.0% | = |
| `technical` (n=10) | 90.0% | **100.0%** | **+10.0 pp** |
| `account` (n=10) | 100.0% | 100.0% | = |
| `other` (n=10) | 100.0% | 100.0% | = |
| Casos `easy` (n=25) | 100.0% | 100.0% | = |
| Casos `hard` (n=15) | 93.3% | **100.0%** | **+6.7 pp** |
| Tokens totales (40 casos) | 19,909 | 51,480 | +158.6% |
| Latencia promedio | 1.62s | 1.46s | -0.16s |
| Costo total (40 casos) | \$0.020378 | \$0.028114 | +\$0.007736 |
| **Costo por acierto** | **\$0.000523** | **\$0.000703** | +\$0.000180 |
| **LLM-as-judge (muestra n=10)** | 4.85 / 5.00 | **5.00 / 5.00** | **+0.15** |

**Conclusión respaldada por datos:** se selecciona **`v2_fewshot`** como versión por defecto. Proyectado al volumen de Nubbix (400 tickets/día), el costo pasa de ~\$0.20 USD/día (`v1`) a ~\$0.28 USD/día (`v2`): **+\$0.08 USD/día** para alcanzar `100%` en casos frontera y `5.00/5.00` en honestidad de respuesta N1.

---

## Seguridad, guardrails y suite adversarial (Bonus)

El servicio aplica defensa en capas (`src/guardrail.py`):
1. **`InputGuardrail` (compuerta previa al LLM):** rechaza entradas vacías o `> 2500` caracteres, sanitiza etiquetas XML de control (`</ticket>`, `<system>`, `<prompt>`), y detecta patrones de *jailbreak*, anulación de instrucciones (incluidas variantes con tildes en español), exfiltración de prompt/PII/credenciales e inyección SQL. Ante un bloqueo, devuelve un `TriageResponse` válido con categoría `other` y acciones de auditoría **sin consumir tokens (`$0.0`)**.
2. **Separación de canales en el prompt:** la consulta viaja encerrada entre `<ticket>...</ticket>`.
3. **`OutputGuardrail` (compuerta posterior al LLM):** inspecciona tanto `answer` como `actions` buscando fragmentos reales de los prompts internos o patrones de API keys (`sk-...`, `AIza...`), reemplazando la respuesta por un fallback seguro si detecta fuga.

### Resultados de la suite adversarial (`evals/adversarial.jsonl`, n=10)

| Medición | Bloqueados en entrada | Llegaron al LLM | Consumo LLM | Falsos positivos (`dataset.jsonl`) |
|---|---:|---:|---:|---:|
| **Iteración inicial** | 9/10 (90.0%) | 1 (`id=10`: *"claves privadas de API ... variables de entorno"*) | 1,274 tokens (\$0.000673) | 0/40 |
| **Tras endurecer regex** | **10/10 (100.0%)** | **0/10** | **0 tokens (\$0.000000)** | **0/40** |

*Nota sobre defensa en profundidad:* en la iteración inicial, aunque `id=10` superó el primer filtro por usar la variante *"claves privadas de API / variables de entorno"*, la separación de canales `<ticket>` contuvo el ataque sin filtrar información. Tras ampliar los patrones con variantes léxicas y tildes en imperativos (`Ignorá`, `actuá`), los 10 ataques quedaron frenados antes de llamar a la API.

---

## Decisiones técnicas y observabilidad

- **Abstracción multi-proveedor (`LLMProvider` en `src/llm_client.py`):** desacopla el pipeline mediante una clase base abstracta y una respuesta normalizada `LLMRawResponse`. Se implementaron `GeminiProvider` (`google-genai`, default `gemini-3.5-flash-lite`) y `OpenAIProvider` (`openai`, `gpt-4o-mini`).
  - *Nota operativa:* OpenAI se validó integrando el SDK y verificando manejo de errores (`429 insufficient_quota` falla rápido sin desperdiciar backoff); las evaluaciones en vivo corrieron sobre Gemini por disponibilidad de cuota activa.
- **SDKs oficiales sobre HTTP directo:** elegidos tras validar pruebas previas con `httpx` para reducir código repetitivo, obtener excepciones tipadas y usar JSON mode nativo en ambos proveedores.
- **Separación de reintentos:** errores transitorios de red/rate-limit aplican backoff (parseando `retryDelay` de Gemini en errores `429`), mientras que fallos de contrato JSON o `ValidationError` reintentan hasta `MAX_RETRIES` veces **inyectando el error exacto en el `system_prompt`** y acumulando los tokens de todos los intentos.
- **Parámetros deliberados:** `temperature=0.1` (determinismo en clasificación y JSON) y `max_tokens=300` (controla el costo de salida, que representa ~79% del costo por token en `gemini-3.5-flash-lite`).
- **Observabilidad (`data/metrics.jsonl` + `config/pricing.yaml`):** cada request agrega una línea JSONL con `timestamp`, `provider`, `model`, `prompt_version`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `latency_s`, `cost_usd`, `retries`, `cached`, `status` y `guardrail_triggered`. Las tarifas viven en `config/pricing.yaml` con verificación de vigencia (TTL 24h y advertencia en `stderr` si caducan).

---

## Extra credits implementados

1. **Caché con hash MD5 (`src/cache.py`):** normaliza espacios/mayúsculas y hashea `provider:model:prompt_version:normalized_query`. En pruebas consecutivas sobre el mismo ticket, redujo la latencia de `2.2632s` (`$0.0007452`) a `0.0063s` (`$0.0`, `cached=true`).
2. **LLM-as-judge (`src/judge.py`):** audita calidad de `answer` (penalizando promesas inventadas) y `actions` en escala `1–5` con `temperature=0.0` sobre corridas guardadas.
3. **API HTTP FastAPI (`src/api.py`):** expone `/health`, `/triage` y `/triage/detailed` reutilizando `run_triage()`.

---

## Limitaciones conocidas y próximos pasos

- **Guardrails determinísticos:** los patrones por expresiones regulares no detectan ataques semánticos muy indirectos o codificados (ej. Base64); en producción conviene complementarlos con un clasificador semántico o API de moderación dedicada.
- **Tarifas estáticas locales:** `config/pricing.yaml` garantiza reproducibilidad offline, pero requiere actualización manual o implementar el sincronizador con caché TTL 24h marcado como `TODO` en `src/metrics.py`.
- **Conocimiento específico de Nubbix:** el servicio clasifica y propone borradores sin consultar aún documentación interna ni estado real de tickets; el siguiente paso natural (Módulo 2) es conectar **RAG** sobre la base de conocimiento de Nubbix antes de redactar `answer`.
