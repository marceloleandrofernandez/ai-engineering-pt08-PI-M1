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
