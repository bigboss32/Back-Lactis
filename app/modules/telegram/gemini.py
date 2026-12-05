"""Llamadas a Gemini (Google) por HTTP: la otra IA que puede leer los gastos y pasar
las notas de voz a texto, con una sola llave (GEMINI_API_KEY).

Va por la API REST con httpx (igual que voz.py con OpenAI), sin SDK nuevo: la app no
carga nada de Google en memoria mientras el bot no se use.

- `generar()` hace UNA llamada a `models/{modelo}:generateContent` y devuelve el texto
  y el uso. Reintenta lo pasajero (429, 5xx, red) dos veces con espera corta.
- `ErrorGemini` dice si vale la pena reintentar el update más tarde (`transitoria`).
  El motivo nunca lleva la llave.
- `partes_de()` pasa los bloques que arma `lectura.armar_contenido` (formato de la API
  de Anthropic: text / image / document en base64) al formato de Gemini.
- `esquema_gemini()` pasa el esquema JSON de la lectura al subconjunto OpenAPI que
  acepta `responseSchema` (anyOf con null → nullable, sin additionalProperties).
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from app.core.config import settings
from app.core.logging_config import get_logger

logger = get_logger("telegram.gemini")

URL = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
TIMEOUT_SEGUNDOS = 60.0
REINTENTOS = 2
ESPERAS = (1.0, 3.0)

# Lo que corta la respuesta por las reglas de contenido de Google: es un rechazo, no un
# error pasajero.
FINES_RECHAZO = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY", "LANGUAGE"}
)


class ErrorGemini(Exception):
    def __init__(self, motivo: str, transitoria: bool) -> None:
        self.motivo = motivo
        self.transitoria = transitoria
        super().__init__(motivo)


class Respuesta:
    """Lo que sirve de una respuesta: el texto (sin las partes de pensamiento), por qué
    terminó, si Google la bloqueó y el uso."""

    def __init__(self, cuerpo: dict[str, Any]) -> None:
        candidatos = cuerpo.get("candidates") or []
        primero = candidatos[0] if candidatos else {}
        partes = (primero.get("content") or {}).get("parts") or []
        self.texto = "".join(
            p.get("text", "") for p in partes if isinstance(p, dict) and not p.get("thought")
        )
        self.fin = str(primero.get("finishReason") or "")
        self.bloqueo = str((cuerpo.get("promptFeedback") or {}).get("blockReason") or "") or None
        uso = cuerpo.get("usageMetadata") or {}
        self.entrada = _entero(uso.get("promptTokenCount"))
        self.salida = _entero(uso.get("candidatesTokenCount")) + _entero(uso.get("thoughtsTokenCount"))
        self.cache_leida = _entero(uso.get("cachedContentTokenCount"))
        self.modelo = str(cuerpo.get("modelVersion") or "")[:40]
        self.request_id = str(cuerpo.get("responseId") or "")[:80] or None

    @property
    def rechazada(self) -> bool:
        return bool(self.bloqueo) or self.fin in FINES_RECHAZO


def _entero(valor: Any) -> int:
    return valor if isinstance(valor, int) else 0


def _cliente_http() -> httpx.Client:
    """Aparte para que las pruebas lo reemplacen."""
    return httpx.Client(timeout=TIMEOUT_SEGUNDOS)


def generar(
    partes: list[dict[str, Any]],
    *,
    sistema: str | None = None,
    esquema: dict[str, Any] | None = None,
    max_tokens: int = 8000,
    modelo: str | None = None,
) -> Respuesta:
    """Una llamada a generateContent. Lanza `ErrorGemini` si no hay respuesta útil de la
    API (la respuesta bloqueada SÍ se devuelve: quien llama decide qué hacer)."""
    if not settings.GEMINI_API_KEY:
        raise ErrorGemini("sin_ia", transitoria=False)
    modelo = (modelo or settings.GEMINI_MODELO).strip().removeprefix("models/")
    cuerpo: dict[str, Any] = {
        "contents": [{"role": "user", "parts": partes}],
        "generationConfig": {"maxOutputTokens": max_tokens},
    }
    if sistema:
        cuerpo["systemInstruction"] = {"parts": [{"text": sistema}]}
    if esquema is not None:
        cuerpo["generationConfig"]["responseMimeType"] = "application/json"
        cuerpo["generationConfig"]["responseSchema"] = esquema

    ultimo: ErrorGemini | None = None
    with _cliente_http() as cliente:
        for intento in range(REINTENTOS + 1):
            if intento:
                time.sleep(ESPERAS[min(intento - 1, len(ESPERAS) - 1)])
            try:
                r = cliente.post(
                    URL.format(modelo=modelo),
                    headers={"x-goog-api-key": settings.GEMINI_API_KEY},
                    json=cuerpo,
                )
            except httpx.HTTPError as exc:
                ultimo = ErrorGemini("ia_red", transitoria=True)
                logger.info("Gemini: error de red (%s)", type(exc).__name__)
                continue
            if r.status_code == 200:
                try:
                    cuerpo_r = r.json()
                except ValueError:
                    cuerpo_r = None
                if not isinstance(cuerpo_r, dict):
                    raise ErrorGemini("ia_salida_invalida", transitoria=True)
                return Respuesta(cuerpo_r)
            if r.status_code == 429:
                ultimo = ErrorGemini("ia_limite", transitoria=True)
                continue
            if r.status_code in (408, 409):  # tiempo agotado / ABORTED: pasajeros, como con Claude
                ultimo = ErrorGemini(f"ia_{r.status_code}", transitoria=True)
                continue
            if r.status_code >= 500:
                ultimo = ErrorGemini(f"ia_{r.status_code}", transitoria=True)
                continue
            # 400 (petición o modelo malo), 401/403 (llave), 404 (modelo que no existe):
            # reintentar no lo arregla. Se registra el estado de Google, nunca la llave.
            estado = ""
            try:
                error = r.json()
                error = error[0] if isinstance(error, list) and error else error
                error = error.get("error") if isinstance(error, dict) else None
                if isinstance(error, dict):
                    estado = str(error.get("status") or "")[:40]
            except ValueError:
                pass
            logger.error("Gemini: HTTP %s %s", r.status_code, estado)
            # Corto: telegram_mensajes.motivo es VARCHAR(30). El estado va al registro.
            raise ErrorGemini(f"ia_config:{r.status_code}", transitoria=False)
    assert ultimo is not None
    raise ultimo


# ------------------------------------------------------------ formato de entrada
def partes_de(contenido: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bloques de `lectura.armar_contenido` → partes de Gemini. El orden se respeta (la
    imagen o el PDF antes del texto, como en la llamada a Claude)."""
    partes: list[dict[str, Any]] = []
    for bloque in contenido:
        tipo = bloque.get("type")
        if tipo == "text":
            partes.append({"text": str(bloque.get("text") or "")})
        elif tipo in ("image", "document"):
            fuente = bloque.get("source") or {}
            if fuente.get("type") == "base64" and fuente.get("data"):
                partes.append(
                    {"inlineData": {"mimeType": fuente.get("media_type"), "data": fuente["data"]}}
                )
    return partes


def esquema_gemini(esquema: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema → el subconjunto OpenAPI de `responseSchema`.

    - {"anyOf": [X, {"type": "null"}]} → X con "nullable": true.
    - Sin "additionalProperties" ni "format" (Gemini no acepta "date").
    - "propertyOrdering" con el orden del esquema, para que la salida salga igual siempre.
    """
    if not isinstance(esquema, dict):
        return esquema
    if "anyOf" in esquema:
        opciones = [o for o in esquema["anyOf"] if o != {"type": "null"}]
        anulable = len(opciones) < len(esquema["anyOf"])
        if len(opciones) == 1:
            base = esquema_gemini(opciones[0])
            if anulable:
                base["nullable"] = True
            return base
        return {"anyOf": [esquema_gemini(o) for o in opciones], **({"nullable": True} if anulable else {})}
    salida: dict[str, Any] = {}
    for clave, valor in esquema.items():
        if clave in ("additionalProperties", "format"):
            continue
        if clave == "properties":
            salida["properties"] = {k: esquema_gemini(v) for k, v in valor.items()}
            salida["propertyOrdering"] = list(valor.keys())
        elif clave == "items":
            salida["items"] = esquema_gemini(valor)
        else:
            salida[clave] = valor
    return salida
