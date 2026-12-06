"""Respuestas en voz: si el conductor manda una nota de voz, el bot le contesta con el
texto (con sus botones, como siempre) y DESPUÉS con la misma respuesta en voz, hecha con
ElevenLabs.

LAS REGLAS:
  · La voz nunca estorba al texto: sale después, y si algo falla (sin llave, sin cupo,
    ElevenLabs caído, Telegram que no la recibe) no pasa nada: el texto ya llegó.
    `responder_en_voz` NUNCA lanza.
  · Las cifras se dicen en palabras: «$45.000» se lee «cuarenta y cinco mil pesos», no
    «cuarenta y cinco punto cero cero cero».
  · A ElevenLabs no le llega el nombre de la empresa: se cambia por «la empresa» (el
    párrafo de privacidad de la página de Telegram lo promete). El nombre del conductor
    no va en las respuestas que se dicen.
  · Cada empresa tiene un tope diario de caracteres (`HABLA_MAX_CARACTERES_DIA_EMPRESA`):
    se suman con un UPDATE atómico ANTES de pedir la voz y se devuelven si no se hizo.
  · La llave nunca sale: ni en los registros ni en los errores.
"""
from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Sequence

import httpx
from sqlalchemy import case, func, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.fechas import hoy_colombia
from app.core.logging_config import get_logger
from app.modules.telegram.models import HablaConsumo

logger = get_logger("telegram.habla")

URL_BASE = "https://api.elevenlabs.io"
# Ogg/Opus: lo que Telegram muestra como nota de voz (sendVoice).
FORMATO = "opus_48000_64"
TIMEOUT_SEGUNDOS = 20.0
# Lo más largo que se dice de una respuesta: una nota de voz de un minuto, más o menos.
MAX_CARACTERES_POR_RESPUESTA = 600
# Voz pareja y clara para quien la oye manejando: más estabilidad (se enreda menos), sin
# actuación, y un poco más despacio de lo normal. El modelo por defecto
# (eleven_multilingual_v2) es el más estable en español; flash es más rápido pero se
# trababa con cifras y frases largas.
AJUSTES_DE_VOZ = {
    "stability": 0.6,
    "similarity_boost": 0.8,
    "style": 0.0,
    "use_speaker_boost": True,
    "speed": 0.95,
}

# Para que las pruebas usen `httpx.MockTransport` sin red.
_transporte: httpx.BaseTransport | None = None


class HablaFallida(Exception):
    """ElevenLabs no devolvió la voz. Nunca lleva la llave."""


# ============================================================ cifras en palabras
_UNIDADES = ("", "un", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve")
_DIEZ_A_DIECINUEVE = (
    "diez", "once", "doce", "trece", "catorce", "quince", "dieciséis", "diecisiete",
    "dieciocho", "diecinueve",
)
_VEINTES = (
    "veinte", "veintiún", "veintidós", "veintitrés", "veinticuatro", "veinticinco",
    "veintiséis", "veintisiete", "veintiocho", "veintinueve",
)
_DECENAS = ("", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa")
_CENTENAS = (
    "", "ciento", "doscientos", "trescientos", "cuatrocientos", "quinientos", "seiscientos",
    "setecientos", "ochocientos", "novecientos",
)


def _menor_que_mil(n: int) -> str:
    """1..999 con apócope («un», «veintiún»): así se dice antes de «mil» y de «pesos»."""
    centena, resto = divmod(n, 100)
    partes: list[str] = []
    if centena:
        partes.append("cien" if n == 100 else _CENTENAS[centena])
    if resto:
        decena, unidad = divmod(resto, 10)
        if resto < 10:
            partes.append(_UNIDADES[resto])
        elif resto < 20:
            partes.append(_DIEZ_A_DIECINUEVE[resto - 10])
        elif resto < 30:
            partes.append(_VEINTES[resto - 20])
        else:
            partes.append(_DECENAS[decena] + (f" y {_UNIDADES[unidad]}" if unidad else ""))
    return " ".join(partes)


def _menor_que_millon(n: int) -> str:
    miles, resto = divmod(n, 1000)
    partes: list[str] = []
    if miles:
        partes.append("mil" if miles == 1 else f"{_menor_que_mil(miles)} mil")
    if resto:
        partes.append(_menor_que_mil(resto))
    return " ".join(partes)


def numero_en_palabras(n: int) -> str:
    """Un entero en palabras, como se dice antes de «pesos»: 21.000 → «veintiún mil»,
    1.023.600 → «un millón veintitrés mil seiscientos». Desde un billón (10^12) se deja
    en cifras: ninguna respuesta del bot llega ahí."""
    if n < 0:
        return f"menos {numero_en_palabras(-n)}"
    if n == 0:
        return "cero"
    if n >= 10**12:
        return str(n)
    millones, resto = divmod(n, 1_000_000)
    partes: list[str] = []
    if millones:
        partes.append("un millón" if millones == 1 else f"{_menor_que_millon(millones)} millones")
    if resto:
        partes.append(_menor_que_millon(resto))
    return " ".join(partes)


def pesos_en_palabras(valor: Decimal | int) -> str:
    """«cuarenta y cinco mil pesos», «un peso», «dos millones de pesos», y los centavos
    solo si hay: «mil pesos con cincuenta centavos»."""
    valor = Decimal(valor)
    signo = "menos " if valor < 0 else ""
    valor = abs(valor)
    enteros = int(valor)
    centavos = int(((valor - enteros) * 100).quantize(Decimal("1")))
    if enteros == 1:
        texto = "un peso"
    elif enteros and enteros % 1_000_000 == 0:
        texto = f"{numero_en_palabras(enteros)} de pesos"
    else:
        texto = f"{numero_en_palabras(enteros)} pesos"
    if centavos:
        texto += f" con {numero_en_palabras(centavos)} {'centavo' if centavos == 1 else 'centavos'}"
    return signo + texto


# ============================================================ texto para decir
_MESES = {
    "ene": "enero", "feb": "febrero", "mar": "marzo", "abr": "abril", "may": "mayo",
    "jun": "junio", "jul": "julio", "ago": "agosto", "sep": "septiembre", "oct": "octubre",
    "nov": "noviembre", "dic": "diciembre",
}
# $18.525.000 · $19.500,50 · -$3.000 (como los escribe `pesos`)
_RE_PESOS = re.compile(r"(-?)\$\s?(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?")
# Cifras con puntos de miles sin el signo: 45.000
_RE_MILES = re.compile(r"(?<![\d.,$])\d{1,3}(?:\.\d{3})+(?![\d,]|\.\d)")
_RE_FECHA = re.compile(r"\b(\d{1,2}) (" + "|".join(_MESES) + r")\b")
_RE_NUMERO_VIAJE = re.compile(r"#\s?(\d+)")
_FIN_DE_FRASE = ".,:;?!…"
# Un enlace dicho en voz es una ristra de letras: se quita (el texto ya lo trae).
_RE_ENLACE = re.compile(r"(?:\b(?P<en>en)\s+)?(?:https?://|\bwww\.)\S+?(?=[.,;:!?)]*(?:\s|$))")
# «a las 2:15 p. m.» → «a las dos y quince de la tarde»
_RE_HORA = re.compile(
    r"\b(?:(?P<prev>a\s+)?(?P<art>las?)\s+)?(?P<h>\d{1,2}):(?P<m>\d{2})\s?(?P<ap>[ap])\.?\s?m\b(?P<punto>\.?)",
    re.IGNORECASE,
)
# «15 mil», «2 millones», «1 millón»
_RE_N_MIL = re.compile(r"(?<![\d.,])(\d{1,3}) (mil|millones|millón)\b")
# Cifras sueltas sin puntos de miles: 12500, 15000 (no las de 8 dígitos o más: teléfonos).
_RE_ENTERO_LARGO = re.compile(r"(?<![\d.,:$#/-])\d{4,7}(?![\d]|[.,:]\d)")
# Listas «1) Instale…»: el número con paréntesis no se dice.
_RE_PASO = re.compile(r"(?:(?<=\s)|^)\d\)\s+", re.MULTILINE)
# Siglas que la voz no sabe decir; las demás palabras en MAYÚSCULAS se dicen normal
# (en mayúsculas la voz las grita o las deletrea).
_SIGLAS = {
    "ACPM": "a ce pe eme",
    "PDF": "pe de efe",
    "MB": "megas",
    "GPS": "ge pe ese",
    "COP": "pesos",
}
_RE_MAYUSCULAS = re.compile(r"\b[A-ZÁÉÍÓÚÑ]{2,}\b")


def _decir_pesos(m: re.Match[str]) -> str:
    try:
        enteros = Decimal(m.group(2).replace(".", ""))
        centavos = Decimal(f"0.{m.group(3).ljust(2, '0')}") if m.group(3) else Decimal(0)
    except InvalidOperation:  # pragma: no cover - la expresión solo deja dígitos
        return m.group(0)
    valor = enteros + centavos
    return pesos_en_palabras(-valor if m.group(1) else valor)


def _decir_miles(m: re.Match[str]) -> str:
    return numero_en_palabras(int(m.group(0).replace(".", "")))


def _numero_suelto(n: int) -> str:
    """Como se dice un número solo, sin sustantivo detrás: 21 → «veintiuno», 1 → «uno»."""
    texto = numero_en_palabras(n)
    if texto.endswith("veintiún"):
        return texto[: -len("veintiún")] + "veintiuno"
    if texto == "un" or texto.endswith(" un"):
        return texto + "o"
    return texto


def _momento_del_dia(h24: int) -> str:
    if h24 == 0:
        return "de la noche"
    if h24 < 6:
        return "de la madrugada"
    if h24 < 12:
        return "de la mañana"
    if h24 == 12:
        return "del mediodía"
    if h24 < 19:
        return "de la tarde"
    return "de la noche"


def _decir_hora(m: re.Match[str]) -> str:
    h, minutos = int(m.group("h")), int(m.group("m"))
    if not 1 <= h <= 12 or minutos > 59:
        return m.group(0)
    pm = m.group("ap").lower() == "p"
    h24 = (h % 12) + (12 if pm else 0)
    hora = "una" if h == 1 else _numero_suelto(h)
    if minutos == 0:
        dicho = hora
    elif minutos == 30:
        dicho = f"{hora} y media"
    else:
        dicho = f"{hora} y {_numero_suelto(minutos)}"
    dicho = f"{dicho} {_momento_del_dia(h24)}"
    if m.group("art"):
        articulo = "la" if h == 1 else "las"
        dicho = f"{m.group('prev') or ''}{articulo} {dicho}"
    # El punto de «p. m.» también puede cerrar la frase: se deja si cerraba.
    if m.group("punto"):
        resto = m.string[m.end():]
        if re.match(r"\s*(?:$|[A-ZÁÉÍÓÚÑ¿¡\d])", resto):
            dicho += "."
    return dicho


def _decir_n_mil(m: re.Match[str]) -> str:
    n, palabra = int(m.group(1)), m.group(2)
    if palabra == "mil":
        return "mil" if n == 1 else f"{numero_en_palabras(n)} mil"
    if n == 1:
        return "un millón"
    return f"{numero_en_palabras(n)} millones"


def _decir_enlace(m: re.Match[str]) -> str:
    """«Revíselo en https://…» → «Revíselo en Lactis»; «abra este enlace: https://…» →
    «abra este enlace: el del mensaje escrito»; suelto, se quita."""
    if m.group("en"):
        return "en Lactis"
    if m.string[: m.start()].rstrip(" \t").endswith(":"):
        return "el del mensaje escrito"
    return ""


def _decir_sigla(m: re.Match[str]) -> str:
    palabra = m.group(0)
    if palabra in _SIGLAS:
        return _SIGLAS[palabra]
    # «DESHECHO», «INICIAR»: se dicen como palabra. Las de 2-3 letras que no se conocen
    # (ID, NIT) se dejan: en minúscula serían otra palabra.
    return palabra.lower() if len(palabra) >= 4 else palabra


def _sin_simbolos(texto: str) -> str:
    """Fuera emojis y marcas que la voz leería en voz alta o con una pausa rara."""
    return "".join(
        c for c in texto
        if unicodedata.category(c) not in ("So", "Sk", "Cs", "Co") and c not in "️‍"
    )


def texto_para_hablar(texto: str, *, quitar: Sequence[str] = (), callar: Sequence[str] = ()) -> str:
    """La respuesta del bot, lista para decirla: cifras en palabras, «3 dic» → «3 de
    diciembre», «viaje #4» → «viaje número 4», sin viñetas ni comillas ni emojis, y sin
    los nombres de `quitar` (la empresa), que se cambian por «la empresa», ni los de
    `callar` (el conductor), que se quitan. Cada renglón queda como una frase. Se corta en
    MAX_CARACTERES_POR_RESPUESTA, al final de una frase."""
    texto = str(texto or "")
    reemplazos = {n.strip(): "la empresa" for n in quitar if n and n.strip()}
    reemplazos.update({n.strip(): "" for n in callar if n and n.strip()})
    for nombre in sorted(reemplazos, key=len, reverse=True):
        if nombre.lower() == "la empresa":
            continue
        texto = re.sub(rf"(?<!\w){re.escape(nombre)}(?!\w)", reemplazos[nombre], texto, flags=re.IGNORECASE)
    # Lo que queda de «Listo, Pedro.» sin el nombre: «Listo.»
    texto = re.sub(r"[ \t]*,[ \t]*(?=[.,:;?!]|$)", "", texto, flags=re.MULTILINE)
    texto = _RE_ENLACE.sub(_decir_enlace, texto)
    texto = _RE_PASO.sub("", texto)
    texto = _RE_HORA.sub(_decir_hora, texto)
    texto = _RE_PESOS.sub(_decir_pesos, texto)
    texto = _RE_MILES.sub(_decir_miles, texto)
    texto = _RE_N_MIL.sub(_decir_n_mil, texto)
    texto = _RE_ENTERO_LARGO.sub(lambda m: numero_en_palabras(int(m.group(0))), texto)
    texto = _RE_FECHA.sub(lambda m: f"{m.group(1)} de {_MESES[m.group(2)]}", texto)
    texto = _RE_NUMERO_VIAJE.sub(r"número \1", texto)
    texto = _RE_MAYUSCULAS.sub(_decir_sigla, texto)
    # «/deshacer», «/viaticos@lactisbot» → «deshacer», «viaticos»
    texto = re.sub(r"(?<![\w/])/([a-záéíóúñ]+)(?:@\w+)?", r"\1", texto, flags=re.IGNORECASE)
    for viejo, nuevo in (
        (" > ", ", "),
        ("→", " a "), ("·", ","), (" – ", ", "), ("—", ", "), ("•", ""),
        # Paréntesis y barras: una pausa corta, no «abre paréntesis».
        ("(", ", "), (")", ", "), (" / ", ", "), ("@", ""),
    ):
        texto = texto.replace(viejo, nuevo)
    texto = re.sub(r"[«»\"“”*_]", "", _sin_simbolos(texto))
    # Lo que dejan los paréntesis y los enlaces quitados: «, ,» «, .» «: ,» «en .»
    texto = re.sub(r"[ \t]*,(?:[ \t]*,)*", ",", texto)
    texto = re.sub(r"[ \t]*,[ \t]*(?=[.:;?!]|$)", "", texto, flags=re.MULTILINE)
    texto = re.sub(r"([:;¿¡])[ \t]*,", r"\1", texto)
    texto = re.sub(r"[ \t]*:[ \t]*(?=[.,;?!])", "", texto)
    frases: list[str] = []
    for renglon in texto.splitlines():
        renglon = " ".join(renglon.split()).strip(" ,")
        if not renglon:
            continue
        # Frase nueva con mayúscula (la voz entona distinto «. deshecho» que «. Deshecho»).
        if not frases or frases[-1][-1] in ".?!…":
            renglon = renglon[0].upper() + renglon[1:]
        if renglon[-1] not in _FIN_DE_FRASE:
            renglon += "."
        frases.append(renglon)
    dicho = " ".join(frases)
    if len(dicho) > MAX_CARACTERES_POR_RESPUESTA:
        corte = dicho[:MAX_CARACTERES_POR_RESPUESTA]
        fin = max(corte.rfind(". "), corte.rfind("? "), corte.rfind("! "))
        dicho = corte[: fin + 1] if fin > 0 else corte.rsplit(" ", 1)[0] + "."
    return dicho


# ============================================================ ElevenLabs
# Los modelos que aceptan `language_code` (los v2.5 y v3). Multilingual v2 NO
# lo admite: mandárselo puede hacer fallar la voz. Con un modelo que no esté aquí no se
# manda (sin él la voz sale igual; con él, en uno que no lo admite, puede no salir).
MODELOS_CON_IDIOMA = ("_v2_5", "eleven_v3")


def creditos_por_caracter(modelo: str) -> float:
    """Créditos de ElevenLabs por carácter por la API: los modelos rápidos (los de
    `ELEVENLABS_MODELOS_MEDIO_CREDITO`) gastan 0,5; Multilingual v2, v3 y v4, 1
    (elevenlabs.io/pricing)."""
    nombre = (modelo or "").lower()
    if any(marca.strip().lower() in nombre for marca in settings.ELEVENLABS_MODELOS_MEDIO_CREDITO if marca.strip()):
        return 0.5
    return 1.0


def modelo_de_voz() -> str:
    return settings.ELEVENLABS_MODELO.strip() or "eleven_multilingual_v2"


def admite_idioma(modelo: str) -> bool:
    nombre = (modelo or "").lower()
    return any(marca in nombre for marca in MODELOS_CON_IDIOMA)


def sintetizar(texto: str) -> bytes:
    """La voz (Ogg/Opus) de `texto`. Lanza `HablaFallida` si no salió."""
    llave = settings.ELEVENLABS_API_KEY.strip()
    voz = settings.ELEVENLABS_VOZ_ID.strip()
    if not llave or not voz:
        raise HablaFallida("sin configurar")
    try:
        with httpx.Client(base_url=URL_BASE, timeout=TIMEOUT_SEGUNDOS, transport=_transporte) as http:
            respuesta = http.post(
                f"/v1/text-to-speech/{voz}",
                params={"output_format": FORMATO},
                headers={"xi-api-key": llave},
                json=_cuerpo(texto),
            )
    except httpx.HTTPError as e:
        # El texto de las excepciones de httpx puede traer la URL; la llave va en un
        # encabezado y no sale, pero igual solo se guarda el tipo.
        raise HablaFallida(f"red ({type(e).__name__})") from None
    if respuesta.status_code != 200:
        raise HablaFallida(f"HTTP {respuesta.status_code} {_detalle(respuesta)}".strip())
    audio = respuesta.content
    if not audio.startswith(b"OggS"):
        raise HablaFallida("no devolvió Ogg/Opus")
    return audio


def _cuerpo(texto: str) -> dict[str, Any]:
    modelo = modelo_de_voz()
    cuerpo: dict[str, Any] = {"text": texto, "model_id": modelo}
    if admite_idioma(modelo):
        cuerpo["language_code"] = "es"
    cuerpo["voice_settings"] = AJUSTES_DE_VOZ
    return cuerpo


def _detalle(respuesta: httpx.Response) -> str:
    """El «status» que pone ElevenLabs en sus errores (quota_exceeded, invalid_api_key…)."""
    try:
        cuerpo = respuesta.json()
    except ValueError:
        return ""
    detalle = cuerpo.get("detail") if isinstance(cuerpo, dict) else None
    if isinstance(detalle, dict):
        return str(detalle.get("status") or "")[:60]
    return ""


# ============================================================ cupo diario
def _insertar_si_falta(db: Session, empresa_id: uuid.UUID, dia: date) -> None:
    nombre = db.get_bind().dialect.name
    if nombre == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as insertar
    elif nombre == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as insertar
    else:  # pragma: no cover - el proyecto solo corre en esas dos
        if db.get(HablaConsumo, (empresa_id, dia)) is None:
            db.add(HablaConsumo(empresa_id=empresa_id, dia=dia, caracteres=0, creditos=0))
            db.flush()
        return
    db.execute(
        insertar(HablaConsumo)
        .values(empresa_id=empresa_id, dia=dia, caracteres=0, creditos=0)
        .on_conflict_do_nothing(index_elements=["empresa_id", "dia"])
    )


def _creditos_del_dia(cpc: float):
    """Los créditos que ya lleva el día. Una fila de antes de la columna (NULL) se cuenta
    con el modelo de hoy, como se contaba antes."""
    return func.coalesce(HablaConsumo.creditos, HablaConsumo.caracteres * cpc)


def reservar_caracteres(db: Session, empresa_id: uuid.UUID, caracteres: int, dia: date) -> bool:
    """Suma los caracteres al día de la empresa si caben en el tope. False si no caben.
    También suma los créditos que gastan con el modelo de AHORA: si el modelo cambia, los
    días de antes siguen valiendo lo que gastaron. Hace commit (la reserva queda aunque
    el hilo muera después)."""
    cpc = creditos_por_caracter(modelo_de_voz())
    _insertar_si_falta(db, empresa_id, dia)
    resultado = db.execute(
        update(HablaConsumo)
        .where(
            HablaConsumo.empresa_id == empresa_id,
            HablaConsumo.dia == dia,
            HablaConsumo.caracteres + caracteres <= int(settings.HABLA_MAX_CARACTERES_DIA_EMPRESA),
        )
        .values(
            caracteres=HablaConsumo.caracteres + caracteres,
            creditos=_creditos_del_dia(cpc) + caracteres * cpc,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return resultado.rowcount == 1


def devolver_caracteres(db: Session, empresa_id: uuid.UUID, caracteres: int, dia: date) -> None:
    cpc = creditos_por_caracter(modelo_de_voz())
    db.execute(
        update(HablaConsumo)
        .where(
            HablaConsumo.empresa_id == empresa_id,
            HablaConsumo.dia == dia,
            HablaConsumo.caracteres >= caracteres,
        )
        .values(
            caracteres=HablaConsumo.caracteres - caracteres,
            # Sin bajar de 0 (si el modelo cambió entre la reserva y la devolución).
            creditos=case(
                (_creditos_del_dia(cpc) > caracteres * cpc, _creditos_del_dia(cpc) - caracteres * cpc),
                else_=0.0,
            ),
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()


# ============================================================ contestar en voz
def _nombres_de_empresa(db: Session, empresa_id: uuid.UUID) -> list[str]:
    from app.modules.empresas.models import Empresa
    from app.modules.telegram.textos import nombre_corto_empresa

    empresa = db.get(Empresa, empresa_id)
    if empresa is None or not empresa.nombre:
        return []
    return [empresa.nombre, nombre_corto_empresa(empresa.nombre)]


def _nombre_del_conductor(db: Session, vinculo_id: Any) -> list[str]:
    from app.modules.telegram.models import TelegramVinculo

    if vinculo_id is None:
        return []
    try:
        vinculo = db.get(TelegramVinculo, uuid.UUID(str(vinculo_id)))
    except ValueError:
        return []
    nombre = getattr(vinculo, "conductor_nombre", None) if vinculo is not None else None
    if not nombre:
        return []
    # El nombre entero y el primero («Pedro Pérez» y «Pedro»): así le dicen los textos.
    return [nombre, nombre.split()[0]]


def responder_en_voz(
    db: Session,
    cliente: Any,
    *,
    empresa_id: uuid.UUID,
    chat_id: int,
    texto: str,
    vinculo_id: Any = None,
    responder_a: int | None = None,
) -> bool:
    """Manda `texto` en voz al chat, DESPUÉS de que el texto ya salió. True si salió.

    NUNCA lanza y no deja nada pendiente en la sesión: llámela con todo guardado (hace
    sus propios commits)."""
    if not settings.habla_configurada:
        return False
    enviar_voz = getattr(cliente, "enviar_voz", None)
    if enviar_voz is None:
        return False
    dia = hoy_colombia()
    reservados = 0
    try:
        dicho = texto_para_hablar(
            texto,
            quitar=_nombres_de_empresa(db, empresa_id),
            callar=_nombre_del_conductor(db, vinculo_id),
        )
        if not dicho:
            return False
        if not reservar_caracteres(db, empresa_id, len(dicho), dia):
            logger.info("Telegram: sin cupo de voz hoy para la empresa %s", empresa_id)
            return False
        reservados = len(dicho)
        try:
            audio = sintetizar(dicho)
        except HablaFallida as exc:
            logger.warning("Telegram: no salió la respuesta en voz (%s)", exc)
            devolver_caracteres(db, empresa_id, reservados, dia)
            return False
        # Ya se pagó la voz: si Telegram no la recibe, los caracteres quedan gastados.
        enviar_voz(chat_id, audio, responder_a=responder_a, silencioso=True)
        return True
    except Exception as exc:  # noqa: BLE001 - la voz nunca tumba la respuesta
        logger.warning("Telegram: falló la respuesta en voz (%s)", type(exc).__name__)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False
