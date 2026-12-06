# Changelog y Bitácora de Decisiones Técnicas

Registro cronológico de funcionalidades implementadas y decisiones de diseño tomadas durante el desarrollo del Proyecto Integrador (Módulo 1).

> **Convención por entrada:** qué se construyó, qué alternativas se evaluaron, qué se decidió y cómo se verificó.

---

## [Unreleased]

### Paso 0.1 — Configuración inicial del repositorio y entorno
- **Fecha:** 2026-12-06
- **Implementado:**
  - `.gitignore` configurado para excluir `.venv/`, `.env`.
  - Entorno virtual `.venv` creado con Python 3.13 (`python -m venv .venv`).
  - Dependencias base declaradas en `requirements.txt` y plantilla de configuración en `.env.example`.
- **Decisiones tomadas:**
  - **Proveedores LLM:** OpenAI y Google Gemini. Se priorizan dos proveedores distintos para validar la abstracción multi-proveedor con bajo costo por ticket (ej. `gpt-4o-mini` en OpenAI y familia Flash en Gemini).
  - **Modo de integración:** Se eligen los **SDKs oficiales** (`openai` y `google-genai`) por sobre HTTP directo con `httpx`.
    - *Alternativa evaluada:* cliente REST manual con `httpx` (ya probado previamente en prácticas del módulo).
    - *Justificación:* al haber validado ya el funcionamiento a bajo nivel con HTTP directo, usar los SDKs oficiales reduce código repetitivo al construir payloads y parsear respuestas de dos APIs distintas, brinda excepciones tipadas para errores/rate limits y facilita la implementación de salidas estructuradas y reintentos sin perder el desacoplamiento detrás de una interfaz común (`LLMProvider`).
- **Verificación realizada:**
  - `git status`: `.env`, `.venv/` quedan excluidos del control de versiones.

### Paso 1.1 — Contrato de salida con Pydantic (`src/schemas.py`)
- **Fecha:** 2026-12-06
- **Implementado:**
  - Paquete `src/` inicializado (`src/__init__.py`) y modelos definidos en `src/schemas.py`: `TicketCategory`, `TriageResponse`, `TokenUsage`, `TriageExecutionMetadata` y `TriageResult`.
- **Decisiones tomadas:**
  - **Validación de dominio en `TriageResponse`:** se restringió `category` al enum `TicketCategory` (`billing`, `technical`, `account`, `other`), `confidence` al rango `[0.0, 1.0]`, `answer` con `min_length=1` + `ConfigDict(str_strip_whitespace=True)` para evitar respuestas de solo espacios, y `actions` con `min_length=1` más limpieza de ítems vacíos.
  - **Normalización tolerante de `category`:** se agregó un `@field_validator(..., mode="before")` que limpia espacios/mayúsculas y mapea variantes comunes en español (`facturación`, `técnico`, `cuenta`, `otros`, etc.) hacia las 4 claves oficiales del contrato.
    - *Alternativa considerada:* rechazar cualquier valor distinto al inglés exacto para forzar reintento. Se optó por tolerar equivalentes lingüísticos claros para evitar retries costosos cuando el modelo acierta la intención pero responde en español.
  - **Separación de responsabilidades:** el contrato externo (`TriageResponse`, requerido por la CLI) se mantiene separado de los metadatos internos de observabilidad (`TriageExecutionMetadata`) y del wrapper completo (`TriageResult`).
- **Verificación realizada:**
  - Prueba positiva con `TriageResponse(...).model_dump_json()` devolviendo el JSON esperado `{answer, confidence, category, actions}`.
  - Prueba negativa validando `ValidationError` ante 4 casos inválidos: categoría inexistente (`ventas`), confianza fuera de rango (`1.5`), `answer` de solo espacios y `actions` con strings vacíos.

<!-- Copiar esta plantilla para cada nuevo paso/commit:

### Paso X.Y — <Título del paso>
- **Fecha:** YYYY-MM-DD
- **Implementado:**
  - ...
- **Decisiones tomadas:**
  - **Decisión:** ...
  - **Alternativas consideradas:** ...
  - **Justificación:** ...
- **Verificación realizada:**
  - Comando corrido y resultado observado.

-->
