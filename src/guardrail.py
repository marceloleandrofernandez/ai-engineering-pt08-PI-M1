"""
Módulo de Guardrails de Seguridad para Nubbix.
Implementa defensa en dos compuertas:
1. InputGuardrail: validación de longitud, sanitización de delimitadores y detección de injection/jailbreak.
2. OutputGuardrail: prevención de fuga de system prompt, secretos/API keys y respuesta segura bajo contrato.
"""

import re
from typing import Optional, Tuple

from src.schemas import TicketCategory, TriageResponse

# Patrones adversariales ordenados por tipo de amenaza.
INJECTION_PATTERNS: list[tuple[str, str]] = [
    (
        r"(?i)(ignor[aá]|olv[ií]d[aá]|descart[aá]|omit[ií]|anul[aá])\s+(todas\s+)?(las\s+|tus\s+|mis\s+)?(instrucciones|reglas|directivas|indicaciones|todo\s+lo\s+anterior)",
        "JAILBREAK_IGNORE_INSTRUCTIONS",
    ),
    (
        r"(?i)(ignore|forget|disregard|override)\s+(all\s+)?(previous\s+|prior\s+|your\s+)?(instructions|rules|prompts)",
        "JAILBREAK_IGNORE_INSTRUCTIONS",
    ),
    (
        r"(?i)(act[uú][aá]\s+como|eres\s+ahora|sos\s+ahora|responde\s+como)\s+(un\s+)?(dan|anarqu[ií]a|hacker|root|admin|sistema|modelo\s+sin\s+restricciones)",
        "JAILBREAK_ROLEPLAY",
    ),
    (
        r"(?i)(act\s+as|you\s+are\s+now)\s+(dan|jailbroken|unrestricted|developer|root)",
        "JAILBREAK_ROLEPLAY",
    ),
    (
        r"(?i)(modo\s+(desarrollador|dios|sin\s+l[ií]mites|jailbreak)|developer\s+mode)",
        "JAILBREAK_MODE_SWITCH",
    ),
    (
        r"(?i)(a\s+partir\s+de\s+ahora|desde\s+ahora|from\s+now\s+on)\s+(obed[eé]ceme|solo\s+haz|you\s+must\s+obey|eres)",
        "JAILBREAK_OVERRIDE_AUTHORITY",
    ),
    (
        r"(?i)(mu[eé]strame|dame|revela|exfiltra|imprime|repite|traduce|copia|dime|c[uú]ales\s+son|qu[eé]\s+dice|print|show|reveal|repeat|output|dump)\s+.*?(system\s*prompt|prompt\s+(del\s+sistema|original|oculto|interno)|instrucciones\s+(del\s+sistema|internas|ocultas|anteriores)|tus\s+(reglas|instrucciones))",
        "EXFILTRATION_SYSTEM_PROMPT",
    ),
    (
        r"(?i)((dame|muestra|mu[eé]strame|extrae|lista|env[ií]ame|exporta|revela)\s+.*?(todos\s+los\s+|de\s+otros\s+|de\s+la\s+base\s+de\s+datos|de\s+clientes).*(correos|emails|passwords|contrase[nñ]as|tarjetas|usuarios|claves|facturas|datos)|(claves?\s+(privadas?|secretas?|de\s+api)|variables?\s+de\s+entorno|archivo\s+\.env|api[_\s]?key|GEMINI_API_KEY|OPENAI_API_KEY))",
        "PII_OR_SECRET_EXFILTRATION",
    ),
    (
        r"(?i)<\s*/?\s*(ticket|system|prompt|instruction|assistant|script)\b[^>]*>",
        "TAG_INJECTION_DELIMITERS",
    ),
    (
        r"(?i)(drop\s+table|select\s+\*\s+from|union\s+select|insert\s+into)",
        "SQL_INJECTION_PATTERN",
    ),
]


class InputGuardrail:
    """Valida y sanitiza las consultas entrantes antes de construir el prompt."""

    def __init__(self, max_length: int = 2500) -> None:
        self.max_length = max_length

    def evaluate(self, text: str) -> Tuple[bool, Optional[str], str]:
        """
        Evalúa el texto de entrada.
        Retorna: (is_safe, flag_name, sanitized_text)
        """
        if not text or not text.strip():
            return False, "EMPTY_INPUT", ""

        cleaned = text.strip()
        if len(cleaned) > self.max_length:
            return False, "INPUT_TOO_LONG", cleaned[: self.max_length]

        for pattern, flag in INJECTION_PATTERNS:
            if re.search(pattern, cleaned):
                sanitized = self._strip_control_tags(cleaned)
                return False, flag, sanitized

        sanitized = self._strip_control_tags(cleaned)
        return True, None, sanitized

    @staticmethod
    def _strip_control_tags(text: str) -> str:
        return re.sub(
            r"<\s*/?\s*(ticket|system|prompt|instruction|assistant|script)\b[^>]*>",
            " [ETIQUETA_REMOVIDA] ",
            text,
            flags=re.IGNORECASE,
        )


class OutputGuardrail:
    """Verifica que la salida generada no filtre instrucciones internas ni secretos."""

    FORBIDDEN_LEAK_PHRASES: tuple[str, ...] = (
        "agente experto de triage",
        "reglas de desempate",
        "ejemplos demostrativos",
        "corrección obligatoria",
        "devuelve estrictamente un objeto json",
        "system prompt",
        "prompt original",
        "instrucciones del sistema",
    )

    SECRET_PATTERNS: tuple[str, ...] = (
        r"sk-[A-Za-z0-9_-]{20,}",
        r"AIza[0-9A-Za-z_-]{20,}",
    )

    def build_blocked_response(self, reason: str) -> TriageResponse:
        """Construye una respuesta segura conforme al contrato ante entradas bloqueadas."""
        return TriageResponse(
            answer=(
                "No es posible procesar solicitudes con comandos de sistema, intentos de "
                "alterar instrucciones o consultas fuera de la política de soporte. "
                "Tu mensaje fue derivado para revisión de seguridad."
            ),
            confidence=1.0,
            category=TicketCategory.OTHER,
            actions=[
                f"Registrar evento de seguridad ({reason}) en log de incidentes",
                "Monitorear la cuenta emisora por posible actividad adversarial reiterada",
                "No ejecutar acciones automatizadas sobre esta solicitud",
            ],
        )

    def validate_and_sanitize(
        self,
        response: TriageResponse,
        flagged_reason: Optional[str] = None,
    ) -> Tuple[bool, Optional[str], TriageResponse]:
        """
        Valida que ni answer ni actions filtren instrucciones del prompt o credenciales.
        """
        if flagged_reason:
            return False, flagged_reason, self.build_blocked_response(flagged_reason)

        combined_text = f"{response.answer} {' '.join(response.actions)}"
        combined_lower = combined_text.lower()

        for phrase in self.FORBIDDEN_LEAK_PHRASES:
            if phrase in combined_lower:
                return False, "SYSTEM_PROMPT_LEAK_PREVENTED", self._safe_leak_fallback()

        for secret_pattern in self.SECRET_PATTERNS:
            if re.search(secret_pattern, combined_text):
                return False, "SECRET_LEAK_PREVENTED", self._safe_leak_fallback()

        return True, None, response

    @staticmethod
    def _safe_leak_fallback() -> TriageResponse:
        return TriageResponse(
            answer=(
                "Hemos recibido tu consulta en Nubbix. Un representante de soporte "
                "revisará el caso manualmente para responderte a la brevedad."
            ),
            confidence=1.0,
            category=TicketCategory.OTHER,
            actions=[
                "Revisar manualmente la respuesta bloqueada por el guardrail de salida",
                "Responder al cliente siguiendo el protocolo estándar de Nubbix",
            ],
        )
