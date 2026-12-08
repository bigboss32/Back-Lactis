"""TODO lo que el bot le dice a la gente, en un solo lugar y como funciones puras.

Por qué un solo archivo: el procesador, `decidir()`, el anotador, el Deshacer y el barrido
hablan con las mismas personas, y si cada uno armara sus frases, tarde o temprano dos
dirían la misma cosa de dos maneras (o una diría «le quedan» con una cifra que no
cuadra). Aquí cada texto recibe sus datos y no consulta nada: se prueba con cifras
escritas a mano, y las pruebas de los demás comparan contra estas funciones, así que
cambiar una redacción no rompe la regla que prueban.

Reglas de la casa que se cumplen en todas las funciones:
- Se trata de «usted». Sin jerga: «viáticos», «viaje», «recibo», «Deshacer».
- La plata siempre con `pesos()` («$180.000»), igual que el resto de Lactis.
- Fechas cortas «3 dic», relativas «hoy» / «ayer», horas «4:15 p. m.» en hora de Colombia.
- La empresa va como parámetro (`empresa`, el nombre corto de `nombre_corto_empresa`): el
  bot es uno solo para toda la plataforma y cada conductor es de una empresa distinta.
- Nunca una frase que afirme algo que el código no hace: si el bot no reintenta, no dice
  «sigo»; si no lo anotó, no dice «anotado».
- Todo desglose suma EXACTO la cifra grande: los totales se calculan aquí mismo con los
  mismos valores que se muestran.
- Texto plano: Telegram los recibe sin `parse_mode`, así que nada de lo que escriba el
  conductor se vuelve formato.

Lo que pide una acción del dueño empieza con «Necesito que haga algo:» y va con sonido;
el aviso de un gasto anotado va sin sonido (enmienda U4). El sonido lo decide quien
envía; aquí solo está el texto.

Las preguntas con botones devuelven `PreguntaTxt`: es el texto mismo (un `str`, así que
se compara y se guarda como texto) y además trae `.texto` y `.opciones`, las etiquetas de
los botones en el orden en que se muestran; quien pregunta les pone el valor a cada una.
Las preguntas abiertas (sin botones) devuelven un `str` normal.
"""
from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Protocol, Sequence

from app.core.storage import HORA_COLOMBIA
from app.modules.telegram.models import (
    CLASE_DOCUMENTO,
    CLASE_FOTO,
    CLASE_TEXTO,
    CLASE_VOZ,
    MOTIVO_DEVOLUCION,
    MOTIVO_ENTREGA_DE_VIATICOS,
    MOTIVO_FIADO_O_PAGO_OTRO,
    MOTIVO_NO_ES_DE_SUS_VIAJES,
    MOTIVO_REGLA_SERVICIO,
    MOTIVO_SIN_VIAJE,
    MOTIVO_VIAJE_ANULADO,
)
from app.utils.export import pesos

Plata = int | Decimal

PIDE_ACCION = "Necesito que haga algo:"

# Cuántos gastos caben en un mensaje (2.6, paso 4) y cuántos renglones tiene «Lo de hoy».
MAX_GASTOS_POR_MENSAJE = 5
MAX_RENGLONES_LO_DE_HOY = 10
# Días que se guarda un mensaje sin viaje esperando a que el dueño cree el viaje (U7).
DIAS_PARA_CREAR_VIAJE = 7

# Recortes de lo que escribió el conductor cuando se le muestra a alguien: lo suficiente
# para reconocer el mensaje sin llenar la pantalla del celular.
LARGO_TEXTO_CITADO = 600
LARGO_TRANSCRIPCION_CITADA = 300
LARGO_CONCEPTO = 200  # vehiculo_gastos.concepto
LARGO_MENSAJE_ORIGINAL = 1000  # vehiculo_gastos.mensaje_original

# Cómo se nombra cada servicio de IA en la página de Telegram (párrafo de privacidad).
NOMBRE_SERVICIO = {
    "anthropic": "Anthropic (Claude)",
    "gemini": "Google (Gemini)",
    "openai": "OpenAI",
    "deepgram": "Deepgram",
}
LARGO_TITULO_NOTIFICACION = 200  # notificaciones.titulo
LARGO_MENSAJE_NOTIFICACION = 500  # notificaciones.mensaje

# ------------------------------------------------------------------ botones fijos
BOTON_DESHACER = "Deshacer"
BOTON_DESHACER_SEGURO = "¿Seguro? Toque otra vez"  # segundo toque del Deshacer (A6)
BOTON_VER_EN_LACTIS = "Ver en Lactis"
BOTON_DESVINCULAR = "Desvincular"
BOTON_SI = "Sí"
BOTON_NO = "No"
BOTON_SI_ANOTAR = "Sí, anotar"
BOTON_NINGUNO = "Ninguno"
BOTON_RECIBOS_DISTINTOS = "Son recibos distintos"
BOTON_NO_ERA_OTRO_VALOR = "No, era otro valor"
BOTON_SI_DE_ESE_VIAJE = "Sí, de ese viaje"
BOTON_SI_ERA_EL_MISMO = "Sí, era el mismo"
BOTON_NO_ES_OTRO = "No, es otro"
BOTON_SI_ES_OTRO_GASTO = "Sí, es otro gasto"
BOTON_NO_ES_EL_MISMO = "No, es el mismo"
BOTON_NO_LO_ANOTE = "No lo anote"
BOTON_SI_ANOTARLO = "Sí, anotarlo"
BOTON_SI_ANOTARLOS = "Sí, anotarlos"
BOTON_SI_CAMBIAR = "Sí, cambiar"

# Teclado fijo del conductor (U8). Estos textos se atienden en código, sin la IA.
TECLADO_CUANTO_ME_QUEDA = "Cuánto me queda"
TECLADO_LO_DE_HOY = "Lo de hoy"
TECLADO_CONDUCTOR = ((TECLADO_CUANTO_ME_QUEDA, TECLADO_LO_DE_HOY),)
COMANDO_VIATICOS = "viaticos"
COMANDO_HOY = "hoy"

# ------------------------------------------------------------------ categorías
# Etiqueta que va delante del concepto del gasto (2.1). Comida y hospedaje no la llevan:
# son lo que la gente ya entiende por viáticos.
ETIQUETAS_CATEGORIA = {
    "comida": "Comida",
    "hospedaje": "Hospedaje",
    "combustible": "Combustible",
    "peaje": "Peaje",
    "parqueadero": "Parqueadero",
    "cargue_descargue": "Cargue y descargue",
    "lavada": "Lavada",
    "multa": "Multa",
    "reparacion_en_ruta": "Reparación en ruta",
    "otro": "Otro",
}
_SIN_ETIQUETA = frozenset({"comida", "hospedaje"})

MESES_CORTOS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


# ------------------------------------------------------------------ datos de entrada
class CifrasViaticos(Protocol):
    """Las cifras de viáticos de un viaje, como las calcula `ViaticosService.resumen`:

        entregado - gastado - devuelto = por_devolver - puesto_de_mas

    Sirve `ViaticosDelViaje`, el `ResumenViaticos` de decision.py o `Saldo`: se reciben
    ya calculadas para que el bot diga EXACTAMENTE lo mismo que la pantalla de viáticos."""

    entregado: Any
    gastado: Any
    devuelto: Any
    por_devolver: Any
    puesto_de_mas: Any


@dataclass(frozen=True)
class Saldo:
    """Las cinco cifras de `CifrasViaticos`, para quien no tenga el resumen a la mano."""

    entregado: Plata = 0
    gastado: Plata = 0
    devuelto: Plata = 0
    por_devolver: Plata = 0
    puesto_de_mas: Plata = 0

    @classmethod
    def de_resumen(cls, resumen: CifrasViaticos) -> "Saldo":
        """Desde un `ViaticosDelViaje` (o cualquier cosa con esas cinco cifras)."""
        return cls(
            entregado=resumen.entregado,
            gastado=resumen.gastado,
            devuelto=resumen.devuelto,
            por_devolver=resumen.por_devolver,
            puesto_de_mas=resumen.puesto_de_mas,
        )


@dataclass(frozen=True)
class GastoTxt:
    """Un gasto como se le muestra a la gente: en qué fue, cuánto, cuándo y dónde."""

    concepto: str
    valor: Plata
    fecha: date
    lugar: str | None = None


class PreguntaTxt(str):
    """Una pregunta con botones: ES su texto (un `str`) y además lleva `opciones`, las
    etiquetas en el orden en que se muestran. Ser `str` deja usarla donde va un texto
    (compararla, guardarla en JSON, mandarla a Telegram) sin perder los botones."""

    opciones: tuple[str, ...]

    def __new__(cls, texto: str, opciones: Sequence[str] = ()) -> "PreguntaTxt":
        obj = super().__new__(cls, texto)
        obj.opciones = tuple(opciones)
        return obj

    @property
    def texto(self) -> str:
        return str(self)

    def __repr__(self) -> str:
        return f"PreguntaTxt({str(self)!r}, {self.opciones!r})"


@dataclass(frozen=True)
class ViajeTxt:
    """Lo que se nombra de un viaje en un botón o en una pregunta."""

    numero: int
    destino: str
    fecha_salida: date | None = None


def _viaje_y_referencia(
    viaje: ViajeTxt | int, resto: Sequence[Any], referencia: date | None
) -> tuple[ViajeTxt, date | None]:
    """Las dos formas de nombrar un viaje: `(ViajeTxt, referencia)` o
    `(numero, destino, fecha_salida)`."""
    if isinstance(viaje, ViajeTxt):
        if resto:
            referencia = resto[0]
        return viaje, referencia
    destino = resto[0] if resto else ""
    salida = resto[1] if len(resto) > 1 else None
    return ViajeTxt(int(viaje), destino, salida), referencia


# ------------------------------------------------------------------ formato
def fecha_corta(fecha: date, referencia: date | None = None) -> str:
    """«3 dic». Con el año solo si no es el de la referencia: «3 dic de 2025»."""
    texto = f"{fecha.day} {MESES_CORTOS[fecha.month - 1]}"
    if referencia is not None and fecha.year != referencia.year:
        texto += f" de {fecha.year}"
    return texto


def fecha_relativa(fecha: date, referencia: date, con_el: bool = True) -> str:
    """«hoy», «ayer» o «el 3 dic» (sin el artículo con `con_el=False`: «3 dic»)."""
    if fecha == referencia:
        return "hoy"
    if fecha == referencia - timedelta(days=1):
        return "ayer"
    corta = fecha_corta(fecha, referencia)
    return f"el {corta}" if con_el else corta


def _de_fecha(fecha: date, referencia: date | None) -> str:
    """«de hoy», «de ayer» o «del 3 dic»."""
    if referencia is None:
        return f"del {fecha_corta(fecha)}"
    relativa = fecha_relativa(fecha, referencia, con_el=False)
    return f"de {relativa}" if relativa in ("hoy", "ayer") else f"del {relativa}"


def a_colombia(momento: datetime) -> datetime:
    """El momento en hora de Colombia. Uno sin zona se toma como UTC: así lo guarda la
    base y así corre el servidor."""
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(HORA_COLOMBIA)


def hora(momento: datetime) -> str:
    """«4:15 p. m.», en hora de Colombia."""
    local = a_colombia(momento)
    hora12 = local.hour % 12 or 12
    sufijo = "a. m." if local.hour < 12 else "p. m."
    return f"{hora12}:{local.minute:02d} {sufijo}"


def fecha_y_hora(momento: datetime) -> str:
    """«el 3 dic a las 4:15 p. m.», en hora de Colombia. Termina en punto («p. m.»), así
    que al final de una frase no se le agrega otro."""
    local = a_colombia(momento)
    return f"el {fecha_corta(local.date())} a las {hora(momento)}"


def recortar(texto: str | None, maximo: int) -> str:
    """Sin espacios de sobra y, si no cabe, cortado con «…» (que cuenta en el máximo)."""
    limpio = " ".join((texto or "").split())
    if len(limpio) <= maximo:
        return limpio
    return limpio[: maximo - 1].rstrip() + "…"


def _mayuscula_inicial(texto: str) -> str:
    return texto[:1].upper() + texto[1:] if texto else texto


def _sin_punto_final(texto: str | None) -> str:
    return (texto or "").strip().rstrip(".").strip()


def _sin_tildes(texto: str | None) -> str:
    descompuesto = unicodedata.normalize("NFD", (texto or "").casefold())
    return " ".join("".join(c for c in descompuesto if not unicodedata.combining(c)).split())


def _y(partes: Sequence[str]) -> str:
    """«a», «a y b», «a, b y c»."""
    if len(partes) <= 1:
        return "".join(partes)
    return ", ".join(partes[:-1]) + " y " + partes[-1]


def _total(valores: Sequence[Plata]) -> Decimal:
    return sum((Decimal(v) for v in valores), Decimal(0))


def telegram_de(usuario: str | None, nombre: str | None) -> str:
    """Cómo se nombra una cuenta de Telegram: «@pedro», o el nombre si no tiene usuario."""
    usuario = (usuario or "").strip().lstrip("@")
    if usuario:
        return f"@{usuario}"
    nombre = " ".join((nombre or "").split())
    return nombre or "una cuenta sin nombre"


# La sigla de sociedad al final del nombre, separada por un espacio o una coma (así
# «Lactosa» no pierde el «sa» del final).
_SUFIJOS_EMPRESA = re.compile(
    r"[\s,]+(?:s\.?\s?a\.?\s?s\.?|s\.?\s?a\.?|ltda\.?|limitada|e\.?\s?u\.?|"
    r"s\.?\s?en\s?c\.?(?:\s?s\.?)?|(?:y|&)\s*c[ií]a\.?)\s*$",
    re.IGNORECASE,
)


def nombre_corto_empresa(nombre: str | None) -> str:
    """El nombre de la empresa sin la sigla de sociedad: «Quesera El Prado S.A.S.» ->
    «Quesera El Prado». Es el que va en «{empresa} se lo debe»."""
    corto = " ".join((nombre or "").split())
    while True:
        nuevo = _SUFIJOS_EMPRESA.sub("", corto).strip(" ,")
        if nuevo == corto or not nuevo:
            break
        corto = nuevo
    return corto or "la empresa"


def concepto_del_gasto(categoria: str, concepto: str | None, lugar: str | None) -> str:
    """El concepto que queda en el gasto de viáticos (2.1 y A1), máximo 200 caracteres:
    «almuerzo – Puerto Boyacá», «Combustible: ACPM – Puerto Boyacá».

    La etiqueta va delante porque todo gasto del bot entra como viáticos: sin ella, en
    la lista de viáticos no se distinguiría un peaje de un almuerzo. Si el concepto ya es
    la etiqueta («peaje»), no se repite."""
    etiqueta = ETIQUETAS_CATEGORIA.get(categoria, ETIQUETAS_CATEGORIA["otro"])
    concepto = " ".join((concepto or "").split())
    lugar = " ".join((lugar or "").split())
    if not concepto or _sin_tildes(concepto) == _sin_tildes(etiqueta):
        texto = etiqueta
    elif categoria in _SIN_ETIQUETA:
        texto = concepto
    else:
        texto = f"{etiqueta}: {concepto}"
    if lugar:
        texto = f"{texto} – {lugar}"
    return recortar(texto, LARGO_CONCEPTO)


def mensaje_original(clase: str, texto: str | None, transcripcion: str | None = None) -> str:
    """Lo que mandó el conductor, para `vehiculo_gastos.mensaje_original` (≤1.000)."""
    if clase == CLASE_VOZ:
        crudo = f"(nota de voz) {transcripcion or ''}"
    elif clase == CLASE_FOTO:
        crudo = f"(foto del recibo) {texto or ''}"
    elif clase == CLASE_DOCUMENTO:
        crudo = f"(archivo del recibo) {texto or ''}"
    else:
        crudo = texto or ""
    return recortar(crudo, LARGO_MENSAJE_ORIGINAL)


def enlace_ver_en_lactis(front_url: str, viaje_id: uuid.UUID | str) -> str:
    """La pantalla de viáticos del viaje: todo gasto del bot va por viáticos (A1)."""
    return f"{front_url.rstrip('/')}/transporte/viajes/{viaje_id}/viaticos"


def enlace_ver_viaje(front_url: str, viaje_id: uuid.UUID | str) -> str:
    """La pantalla del viaje, donde están sus fletes."""
    return f"{front_url.rstrip('/')}/transporte/viajes/{viaje_id}"


def comando_de_teclado(texto: str | None) -> str | None:
    """«Cuánto me queda» / «Lo de hoy» del teclado fijo (y /viaticos, /hoy), sin
    importar tildes ni mayúsculas: COMANDO_VIATICOS, COMANDO_HOY o None."""
    limpio = _sin_tildes(texto).strip(" ?¿!¡.")
    if limpio.startswith("/"):
        limpio = limpio[1:].split("@", 1)[0].strip()
    if limpio in (_sin_tildes(TECLADO_CUANTO_ME_QUEDA), COMANDO_VIATICOS):
        return COMANDO_VIATICOS
    if limpio in (_sin_tildes(TECLADO_LO_DE_HOY), COMANDO_HOY):
        return COMANDO_HOY
    return None


# ------------------------------------------------------------------ botones con datos
def boton_viaje(viaje: ViajeTxt | int, *resto: Any, referencia: date | None = None) -> str:
    """«#12 a Bogotá (salió 1 dic)». Recibe un `ViajeTxt` (y opcional la fecha de
    referencia) o `(numero, destino, fecha_salida)`."""
    viaje, referencia = _viaje_y_referencia(viaje, resto, referencia)
    texto = f"#{viaje.numero} a {viaje.destino}"
    if viaje.fecha_salida is not None:
        texto += f" (salió {fecha_corta(viaje.fecha_salida, referencia)})"
    return texto


def boton_anotar_en_viaje(numero: int, destino: str) -> str:
    """Botón del dueño en un reenvío sin viaje (U0): «Anotar en #12 a Bogotá»."""
    return f"Anotar en #{numero} a {destino}"


def boton_valor(valor: Plata) -> str:
    return pesos(valor)


def boton_con_fecha(fecha: date, referencia: date | None = None) -> str:
    """«Con fecha 3 dic»."""
    return f"Con fecha {fecha_corta(fecha, referencia)}"


def boton_con_fecha_del_mensaje(fecha_mensaje: date) -> str:
    """«Con fecha 4 dic (la del mensaje)». No dice «hoy»: si el mensaje se procesa al día
    siguiente, «hoy» ya sería mentira."""
    return f"Con fecha {fecha_corta(fecha_mensaje)} (la del mensaje)"


def boton_anotacion(concepto: str, valor: Plata, fecha: date, referencia: date) -> str:
    """Una anotación para quitar (U6): «Almuerzo $23.000 – hoy»."""
    relativa = fecha_relativa(fecha, referencia, con_el=False)
    return f"{_mayuscula_inicial(concepto)} {pesos(valor)} – {relativa}"


# ------------------------------------------------------------------ vincularse
def desconocido() -> str:
    """A quien escribe sin estar vinculado (U2)."""
    return (
        "Hola. Todavía no está vinculado. Si el dueño le mandó un enlace por WhatsApp, "
        "vuelva a abrirlo ahora que ya tiene Telegram y toque INICIAR. Si no lo tiene, "
        "pídaselo."
    )


def desvinculado_escribe(empresa: str) -> str:
    """A quien fue conductor y lo desvincularon, si vuelve a escribir: no es que «todavía
    no» esté vinculado, y su enlace viejo ya no sirve."""
    return f"Ya no está vinculado a {empresa}. Si fue un error, pídale al dueño un enlace nuevo."


def codigo_invalido() -> str:
    return "Ese enlace no sirve: ya se usó, venció o lo anularon. Pídale al dueño uno nuevo."


def ya_vinculado_conductor(empresa: str) -> str:
    """El conductor ya vinculado vuelve a abrir (o pega) su enlace. Va con el teclado fijo."""
    return f"Ya está vinculado a {empresa}. Mándeme los gastos aquí."


def bot_no_activo_empresa() -> str:
    """Un enlace de una empresa para la que el bot está apagado: el enlace no tiene la
    culpa, así que no se dice que «no sirve»."""
    return "El bot no está activo para esta empresa. Avísele al dueño."


def conductor_de_otra_empresa() -> str:
    return (
        "Este Telegram ya está vinculado como conductor de otra empresa. Pídale a ese "
        "dueño que lo desvincule primero."
    )


def bienvenida_conductor(nombre: str, empresa: str) -> str:
    """Al vincularse un conductor (U13). Va con el teclado fijo."""
    return (
        f"Listo, {nombre}. Ya quedó vinculado a {empresa}. Mándeme aquí cada gasto del "
        "viaje: escrito («almuerzo 15 mil»), la foto del recibo o un audio. Yo lo anoto y "
        "le confirmo. Escriba los valores completos (15000 o 15 mil)."
    )


def aviso_dueno_conductor_vinculado(
    conductor: str, telegram: str, puede_desvincular: bool = True
) -> str:
    """A cada dueño cuando un conductor canjea su enlace. Va con [Desvincular] solo a quien
    puede desvincular; a los demás se les dice a quién pedírselo."""
    if not puede_desvincular:
        return (
            f"{conductor} vinculó su Telegram ({telegram}) como conductor. Si no fue él, "
            "pídale a quien administra Lactis que lo desvincule."
        )
    return (
        f"{conductor} vinculó su Telegram ({telegram}) como conductor. Si no fue él, "
        f"toque {BOTON_DESVINCULAR}."
    )


def ya_no_vinculado(empresa: str) -> str:
    """Al Telegram viejo de un conductor que se vinculó desde otro (A7)."""
    return f"Este Telegram ya no está vinculado a {empresa}."


def aviso_dueno_telegram_cambio(
    conductor: str, telegram_nuevo: str, puede_desvincular: bool = True
) -> str:
    """Al dueño, con sonido, cuando el Telegram de un conductor cambia (A7)."""
    if not puede_desvincular:
        return (
            f"{PIDE_ACCION} el Telegram de {conductor} cambió a {telegram_nuevo}. Si no fue "
            "él, pídale a quien administra Lactis que lo desvincule."
        )
    return (
        f"{PIDE_ACCION} el Telegram de {conductor} cambió a {telegram_nuevo}. Si no fue "
        "él, desvincúlelo en Lactis."
    )


def avisos_apagados(empresa: str) -> str:
    """Al Telegram de un dueño que dejó de recibir los avisos (lo quitó él, lo quitaron o
    confirmó otro Telegram)."""
    return f"Ya no le llegan aquí los avisos de {empresa}."


def notificacion_avisos_a_otro(telegram: str) -> tuple[str, str]:
    """(título, mensaje) para el usuario cuyo Telegram pasó a recibir los avisos de otro
    usuario de la misma empresa (lo confirmó el otro en Lactis, A8)."""
    return (
        "Telegram desvinculado",
        f"Su Telegram {telegram} ya no le trae los avisos: lo vinculó otro usuario de la empresa.",
    )


def nombre_ya_vinculado(nombre: str) -> str:
    """Para la página, al generar un enlace de un conductor que ya está vinculado (A7)."""
    return (
        f"{nombre} ya tiene Telegram vinculado. Si genera otro enlace, el anterior deja de "
        "servir cuando él lo abra."
    )


def dueno_falta_confirmar() -> str:
    """Al dueño que abre su enlace propio: el vínculo queda pendiente (A8)."""
    return "Falta un paso: confirme en Lactis que este Telegram es suyo."


def dueno_confirmado() -> str:
    """Al dueño cuando confirma en Lactis que el Telegram es suyo (A8)."""
    return "Listo. Aquí le llegan los gastos que anoten los conductores."


def notificacion_vinculo_confirmado(telegram: str) -> tuple[str, str]:
    """(título, mensaje) de la notificación de Lactis al confirmar el vínculo (A8)."""
    return "Telegram vinculado", f"Quedó vinculado su Telegram {telegram}."


def conductor_desvinculado() -> str:
    return "El dueño lo desvinculó de Lactis. Ya no anoto lo que me mande."


def marca_desvinculado(texto: str, quien: str) -> str:
    """El aviso de vinculación, editado después de tocar [Desvincular]."""
    return f"{texto}\n\nDesvinculado por {quien}."


def no_puede_desvincular(invitado: bool = False) -> str:
    if invitado:
        return "Usted no puede quitarle los avisos a esta persona."
    return "Usted no puede desvincular a este conductor."


# ------------------------------------------------------------ invitados a los avisos
def bienvenida_invitado(nombre: str, empresa: str) -> str:
    """Al invitado cuando abre su enlace: desde ya le llegan los avisos."""
    return (
        f"Listo, {nombre}. Desde ahora le llegan aquí los gastos de viaje que anotan los "
        f"conductores de {empresa}. Este chat es solo para avisos: no tiene que responder nada."
    )


def ya_recibe_avisos(empresa: str) -> str:
    """Quien abre un enlace de invitado y ya recibe los avisos de esa empresa en este
    Telegram (como invitado o como usuario de Lactis)."""
    return f"Este Telegram ya recibe los avisos de {empresa}. No hay que hacer nada más."


def ya_vinculado_sin_avisos(empresa: str, es_usuario: bool) -> str:
    """Como `ya_recibe_avisos`, pero ese vínculo tiene los avisos en «Ninguno»: decirle
    que ya los recibe sería falso."""
    if es_usuario:
        return (
            f"Este Telegram ya está vinculado a {empresa} con su usuario de Lactis, pero con "
            "los avisos apagados. Para recibirlos, cámbielos en Lactis > Transporte > "
            "Telegram, en «Sus avisos»."
        )
    return (
        f"Este Telegram ya está invitado a recibir los avisos de {empresa}, pero los tiene "
        "apagados. Si los quiere recibir, pídale a quien lo invitó que se los active en Lactis."
    )


def aviso_dueno_invitado_vinculado(nombre: str, telegram: str, puede_desvincular: bool = True) -> str:
    """A cada dueño cuando un invitado abre su enlace. [Desvincular] solo a quien puede."""
    if not puede_desvincular:
        return (
            f"{nombre} ya recibe los avisos de los gastos en su Telegram ({telegram}). Si no "
            "es esa persona, pídale a quien administra Lactis que se los quite."
        )
    return (
        f"{nombre} ya recibe los avisos de los gastos en su Telegram ({telegram}). Si no es "
        f"esa persona, toque {BOTON_DESVINCULAR}."
    )


def invitado_escribe(empresa: str) -> str:
    """Al invitado que le escribe al bot: aquí no se anota nada."""
    return (
        f"Este chat es solo para los avisos de {empresa}. Si ya no quiere recibirlos, pídale "
        "a quien lo invitó que se los quite en Lactis."
    )


def desvinculado_listo() -> str:
    return "Listo, quedó desvinculado."


def mensaje_whatsapp(nombre: str, enlace: str, vence_en: datetime) -> str:
    """Lo que el dueño le manda al conductor por WhatsApp (U2)."""
    return (
        f"Hola {nombre}. Para mandarme los gastos del viaje por Telegram: 1) Si no tiene "
        "Telegram, instálelo desde la Play Store y cree su cuenta. 2) Después abra este "
        f"enlace: {enlace} 3) Toque INICIAR. El enlace es solo para usted y sirve hasta "
        f"{fecha_y_hora(vence_en)}"
    )


# --------------------------------------------- «Sus avisos» en la página (ronda 2)
def mi_telegram_ya_no_esta() -> str:
    """404 de «Confirmar», «No soy yo» o «Dejar de recibir» cuando ese Telegram ya no
    está (otra pestaña lo quitó, o pasaron los 30 minutos para confirmarlo)."""
    return "Ese Telegram ya no está vinculado ni por confirmar."


# ------------------------------------------------------------------ ayuda
def ayuda_conductor() -> str:
    """/ayuda del conductor: las tres líneas de U13, con la frase de U11 sobre los
    valores completos en la primera."""
    return (
        "Escríbame «almuerzo 15 mil», mándeme la foto del recibo o un audio. Escriba los "
        "valores completos (15000 o 15 mil) y no tendré que preguntarle.\n"
        "Si me equivoco, toque Deshacer.\n"
        "Las entregas y devoluciones de plata las anota el dueño."
    )


def ayuda_dueno() -> str:
    return (
        "Aquí le llegan los gastos que anotan los conductores, con un botón para deshacer. "
        "Para vincular conductores entre a Lactis > Transporte > Telegram."
    )


def dueno_otra_cosa() -> str:
    return "Este chat es para avisos. Los gastos los mandan los conductores desde su Telegram."


# ------------------------------------------------------------------ saldo de viáticos
def linea_saldo(saldo: CifrasViaticos, empresa: str) -> str:
    """La línea de saldo que ve el conductor después de anotar (U5)."""
    if saldo.por_devolver > 0:
        return f"Le quedan {pesos(saldo.por_devolver)} de viáticos."
    if saldo.puesto_de_mas > 0:
        return (
            f"Lleva {pesos(saldo.puesto_de_mas)} puestos de su bolsillo: {empresa} se los "
            "debe."
        )
    if saldo.entregado == 0 and saldo.gastado == 0:
        return "No le han entregado viáticos."
    return "Ya no le quedan viáticos."


def linea_saldo_dueno(saldo: CifrasViaticos) -> str:
    """La misma línea, para el aviso al dueño (U4)."""
    if saldo.por_devolver > 0:
        return f"Le quedan {pesos(saldo.por_devolver)} de viáticos."
    if saldo.puesto_de_mas > 0:
        return f"Lleva {pesos(saldo.puesto_de_mas)} puestos de su bolsillo."
    if saldo.entregado == 0 and saldo.gastado == 0:
        return "No le han entregado viáticos."
    return "Ya no le quedan viáticos."


def saldo_viaje(numero: int, origen: str, destino: str, saldo: CifrasViaticos, empresa: str) -> str:
    """Respuesta de /viaticos y «Cuánto me queda» para un viaje (1.5).

    Las cifras de la segunda línea y la de la tercera cuadran:
    entregado - gastado - devuelto = le quedan (o, en negativo, lo que puso)."""
    encabezado = f"Viaje #{numero}, {origen} → {destino}"
    if saldo.entregado == 0:
        if saldo.puesto_de_mas > 0:
            return (
                f"{encabezado}: no le han entregado viáticos.\n"
                f"Ha puesto de su bolsillo {pesos(saldo.puesto_de_mas)}: {empresa} se lo debe."
            )
        return (
            f"{encabezado}: no le han entregado viáticos. Lo que usted pague se anota como "
            f"plata suya que {empresa} le debe."
        )
    if saldo.devuelto > 0:
        cuentas = (
            f"Le entregaron {pesos(saldo.entregado)}, ha gastado {pesos(saldo.gastado)} y "
            f"devolvió {pesos(saldo.devuelto)}."
        )
    else:
        cuentas = f"Le entregaron {pesos(saldo.entregado)} y ha gastado {pesos(saldo.gastado)}."
    if saldo.por_devolver > 0:
        cierre = f"Le quedan {pesos(saldo.por_devolver)}."
    elif saldo.puesto_de_mas > 0:
        cierre = f"Ha puesto de su bolsillo {pesos(saldo.puesto_de_mas)}: {empresa} se lo debe."
    else:
        cierre = "Está cuadrado: no le queda nada."
    return f"{encabezado}:\n{cuentas}\n{cierre}"


def consulta_sin_viaje() -> str:
    """/viaticos sin viaje en curso: no hay de qué dar saldo."""
    return (
        "No tiene un viaje en curso a su nombre en Lactis. Cuando el dueño lo cree, le "
        "digo cuánto le queda."
    )


def consulta_varios_viajes(bloques: Sequence[str]) -> str:
    """/viaticos con varios viajes en curso: el saldo de cada uno (`saldo_viaje`)."""
    return f"Tiene {len(bloques)} viajes en curso.\n\n" + "\n\n".join(bloques)


def lo_de_hoy(
    numero: int,
    gastos: Sequence[tuple[str, Plata]],
    saldo: CifrasViaticos,
    empresa: str,
    max_renglones: int = MAX_RENGLONES_LO_DE_HOY,
) -> str:
    """«Lo de hoy» de un viaje (U8). Si hay más gastos que renglones, los que sobran van
    en uno solo con su suma, para que lo que se ve sume exacto el total."""
    if not gastos:
        return f"Hoy no ha anotado gastos en el viaje #{numero}.\n{linea_saldo(saldo, empresa)}"
    total = _total([valor for _, valor in gastos])
    if len(gastos) > max_renglones:
        visibles, resto = gastos[: max_renglones - 1], gastos[max_renglones - 1:]
    else:
        visibles, resto = gastos, []
    renglones = [f"• {concepto} {pesos(valor)}" for concepto, valor in visibles]
    if resto:
        renglones.append(
            f"• y {len(resto)} más por {pesos(_total([valor for _, valor in resto]))}"
        )
    return (
        f"Hoy en el viaje #{numero}:\n" + "\n".join(renglones)
        + f"\nTotal {pesos(total)}.\n{linea_saldo(saldo, empresa)}"
    )


# ------------------------------------------------------------------ límites y errores
def no_puedo_anotar_ahora() -> str:
    """Suscripción bloqueada, IA sin configurar o tope del día (U13). El motivo real va
    al dueño (`aviso_dueno_*`)."""
    return "Ahora no puedo anotar gastos. Guárdeme los recibos y avísele al dueño."


def muchos_mensajes() -> str:
    """Ráfaga: los mensajes de más NO se leen, así que se le pide que los repita."""
    return (
        "Me llegaron muchos mensajes seguidos y no los alcancé a leer todos. Espere unos "
        "minutos y mándeme otra vez los que no le confirmé."
    )


def archivo_no_soportado() -> str:
    """Documento que no es imagen ni PDF, o PDF de más de 2 MB o 3 páginas (A9)."""
    return (
        "Ese archivo no lo puedo leer. Mándeme la foto del recibo, o un PDF de máximo 2 MB "
        "y 3 páginas."
    )


def voz_muy_larga() -> str:
    return "La nota de voz es muy larga. Mándemela de 2 minutos o menos, o por partes."


def voz_no_disponible() -> str:
    return "Por ahora no puedo escuchar notas de voz. Escríbamelo, por favor."


def voz_no_entendida() -> str:
    """La transcripción salió vacía."""
    return "No le entendí la nota de voz. ¿Me la manda otra vez o me lo escribe?"


def aviso_dueno_bot_apagado() -> str:
    """El bot está apagado para la empresa (TELEGRAM_EMPRESAS_HABILITADAS): los conductores
    vinculados siguen escribiendo y nada se anota. Una vez al día."""
    return (
        f"{PIDE_ACCION} el bot de Telegram no está activo para su empresa, así que no estoy "
        "anotando los gastos que mandan los conductores. Mientras tanto, anótelos en Lactis."
    )


def escribalo_entonces() -> str:
    """Contestó [No] a «Entendí: … ¿Está bien?» (U14): no se anota nada y se le pide
    escrito."""
    return (
        "Perdón, no le entendí bien y no lo anoté. Escríbamelo, por favor: en qué gastó y "
        "cuánto, por ejemplo «almuerzo 15 mil»."
    )


def tipo_no_soportado() -> str:
    return "Solo entiendo texto, fotos o PDF de recibos y notas de voz."


def mensaje_editado(anotado: bool = False) -> str:
    """A un mensaje editado (A14): no se anota. «Toque Deshacer» solo si de ese mensaje
    quedó algo anotado: si no, no hay nada que deshacer."""
    if anotado:
        return "No tomo los mensajes editados. Si quedó mal, toque Deshacer y mándemelo otra vez."
    return "No tomo los mensajes editados. Mándemelo otra vez como un mensaje nuevo."


def foto_repetida(fecha: date, referencia: date, gastos: Sequence[tuple[str, Plata]]) -> str:
    """La misma foto (mismo archivo de Telegram) ya quedó anotada."""
    lista = _y([f"{concepto} {pesos(valor)}" for concepto, valor in gastos])
    return (
        f"Esa foto ya la anoté {fecha_relativa(fecha, referencia)}: {lista}. Si es otro "
        "recibo, mándeme la foto de ese."
    )


def demorando() -> str:
    """Primer error pasajero al leer: el barrido lo reintenta solo."""
    return (
        "Me estoy demorando para leer su mensaje. Lo intento otra vez en unos minutos; no "
        "hace falta que lo mande de nuevo."
    )


def no_pude_leer(texto: str | None = None) -> str:
    """Al tercer intento fallido (A11): ya no se reintenta."""
    if texto and texto.strip():
        return (
            f"No pude leer su mensaje «{recortar(texto, 60)}». Mándemelo otra vez en un "
            "rato."
        )
    return "No pude leer su mensaje. Mándemelo otra vez en un rato."


def no_pude_leer_bien() -> str:
    """La IA rechazó el mensaje o devolvió algo inválido dos veces."""
    return (
        "No pude leer bien eso. ¿Me escribe en qué gastó y cuánto? Por ejemplo: "
        "«almuerzo 15 mil»."
    )


def error_del_sistema() -> str:
    """Error de configuración de la IA: no se arregla reintentando. Al conductor no se
    le manda a Lactis (no tiene usuario)."""
    return (
        "No pude leer su mensaje por un problema del sistema. Guarde el recibo y "
        "mándemelo más tarde, o avísele al dueño."
    )


def no_lo_pude_anotar(mensaje: str) -> str:
    """Un servicio de transporte rechazó el gasto (2.5): se le dice por qué."""
    return f"No lo pude anotar: {_sin_punto_final(mensaje)}."


def demasiados_gastos(maximo: int = MAX_GASTOS_POR_MENSAJE) -> str:
    return (
        "Son muchas cosas en un solo mensaje y no anoté ninguna. Mándemelas de a pocas "
        f"(máximo {maximo} por mensaje)."
    )


def sin_gasto() -> str:
    """tipo=otro: no había ningún gasto."""
    return (
        "No vi ningún gasto en su mensaje. Escríbame en qué gastó y cuánto, por ejemplo "
        "«almuerzo 15 mil», o mande la foto del recibo."
    )


def entrega_de_viaticos() -> str:
    return (
        "Las entregas de viáticos las anota el dueño en Lactis, porque es plata que sale "
        "de la caja. Ya le mandé su mensaje."
    )


def devolucion() -> str:
    return (
        "Las devoluciones las anota el dueño en Lactis cuando recibe la plata. Ya le mandé "
        "su mensaje."
    )


def fiado_o_pago_otro() -> str:
    return (
        "Lo que queda fiado o lo que paga otra persona lo anota el dueño en Lactis. Ya le "
        "mandé su mensaje."
    )


def fiado_lo_anota_usted() -> str:
    """Al dueño que manda su propio fiado (maneja su camión, o prueba el bot): el aviso de
    dueño no se le manda a quien lo mandó, así que el botón le va en la respuesta."""
    return (
        "Quedó fiado: no lo anoto en los viáticos. Como usted también es dueño, toque el "
        "viaje y lo anoto en Lactis como deuda con quien lo fió."
    )


def _lista_fiados(fiados: Sequence[tuple[str, Plata | None]]) -> str:
    partes = [f"{c or 'gasto'} {pesos(v)}" if v else (c or "gasto") for c, v in fiados]
    return ", ".join(partes)


def fiados_aparte(fiados: Sequence[tuple[str, Plata | None]], *, usted_anota: bool = False) -> str:
    """Debajo de la confirmación cuando el mismo mensaje traía algo fiado o que pagó otro:
    eso no se anotó, se le pasó al dueño. `usted_anota`: quien lo mandó también es dueño y
    el botón para anotarlo como fiado le llega en el mensaje siguiente."""
    if usted_anota:
        return (
            f"No anoté {_lista_fiados(fiados)} en los viáticos: quedó fiado. Como usted también "
            "es dueño, abajo le dejo el botón para anotarlo en Lactis como fiado."
        )
    return (
        f"No anoté {_lista_fiados(fiados)}: quedó fiado o lo pagó otra persona. Eso lo "
        "anota el dueño en Lactis; ya le mandé su mensaje."
    )


def aviso_dueno_fiados_aparte(
    conductor: str,
    fiados: Sequence[tuple[str, Plata | None]],
    clase: str,
    texto: str | None,
    transcripcion: str | None = None,
    con_boton_fiado: bool = False,
) -> str:
    """Al dueño, con sonido: lo demás del mensaje quedó anotado, pero esto no."""
    lineas = [
        f"{PIDE_ACCION} {conductor} mandó esto:",
        fuente_desc(clase, texto, transcripcion),
        f"Lo demás quedó anotado, pero esto no: {_lista_fiados(fiados)}. Dice que quedó fiado "
        "o que lo pagó otra persona: anótelo en Lactis si corresponde.",
    ]
    if con_boton_fiado:
        lineas.append(_LINEA_BOTON_FIADO)
    return "\n".join(lineas)


# Debajo del aviso de un fiado cuando el dueño tiene [Anotar fiado en #12].
_LINEA_BOTON_FIADO = "Si quedó fiado, toque el viaje y yo lo anoto en Lactis como deuda con quien lo fió."

# A nombre de quién queda un fiado que anota el bot: Lactis pide un nombre y el bot no lo
# sabe (la IA lee el municipio o el sitio, no quién fió). El dueño lo cambia en Lactis.
PROVEEDOR_SIN_NOMBRE = "Proveedor sin nombre"


def proveedor_del_fiado(lugar: str | None) -> str:
    """«Proveedor en Puerto Boyacá», o «Proveedor sin nombre» si no se leyó el lugar."""
    lugar = " ".join((lugar or "").split())
    return recortar(f"Proveedor en {lugar}", 150) if lugar else PROVEEDOR_SIN_NOMBRE


def boton_anotar_fiado(numero: int, destino: str) -> str:
    """Botón del dueño en el aviso de un fiado: «Anotar fiado en #12 a Bogotá»."""
    return f"Anotar fiado en #{numero} a {destino}"


def marca_fiado_anotado(texto: str, numero: int, quien: str, proveedores: Sequence[str]) -> str:
    """El aviso del fiado después de que un dueño tocó [Anotar fiado en #12]."""
    nombres = ", ".join(f"«{p}»" for p in dict.fromkeys(proveedores))
    return (
        f"{texto}\n\n{quien} lo anotó como fiado en el viaje #{numero}, a nombre de {nombres}. "
        "Si sabe quién lo fió, cambie ese nombre en Lactis."
    )


def no_es_de_sus_viajes(cuantos: int) -> str:
    """Dijo que el gasto no es del viaje (o de ninguno de los viajes) en curso que se le
    ofrecieron. Sí tiene viaje: no se le dice que no lo tiene."""
    cual = "ese viaje" if cuantos == 1 else "esos viajes"
    return f"No lo anoto en {cual}. Le avisé al dueño para que lo anote donde va."


def sin_viaje(dias_para_crear_viaje: int = DIAS_PARA_CREAR_VIAJE) -> str:
    """Sin viaje en curso (U7): el mensaje se guarda y el barrido le pregunta después,
    solo si el viaje aparece en esos días."""
    return (
        "No tiene un viaje en curso a su nombre, así que todavía no lo anoto. Ya le avisé "
        "al dueño. Lo guardo y, si el dueño crea el viaje en los próximos "
        f"{dias_para_crear_viaje} días, le pregunto si lo anoto ahí."
    )


def viaje_anulado(numero: int) -> str:
    return f"El viaje #{numero} está anulado, así que no lo anoté. Ya le avisé al dueño."


def correccion() -> str:
    """tipo=correccion cuando no hay anotaciones recientes que ofrecer."""
    return (
        "Para corregir un gasto, toque Deshacer en el mensaje donde se lo confirmé y "
        "mándemelo otra vez bien."
    )


def elegir_cual_quitar() -> str:
    """Encabezado de la lista de las últimas anotaciones (U6)."""
    return (
        "Estos son sus últimos gastos anotados. Toque el que quiere quitar. Si era otro "
        "valor, mándemelo otra vez bien."
    )


def sin_anotaciones_para_quitar() -> str:
    return "No tengo gastos suyos anotados en sus viajes en curso."


def cambio_hecho(concepto: str, nuevo: Plata) -> str:
    return f"Listo: {concepto} quedó en {pesos(nuevo)}."


def cambio_cancelado() -> str:
    return "Listo, lo dejé como estaba."


def conductor_no_puede_cambiar() -> str:
    """U6 con las reglas de A6: el valor ya no lo cambia el conductor."""
    return "Eso ya no lo puedo cambiar yo. Pídale al dueño que lo corrija en Lactis."


def aviso_dueno_cambio_valor(
    conductor: str, viaje_numero: int, concepto: str, viejo: Plata, nuevo: Plata,
    saldo: CifrasViaticos,
) -> str:
    """Aviso SIN sonido al dueño cuando el conductor cambia el valor de un gasto (U6), con
    el saldo de ahora."""
    return (
        f"{conductor} · viaje #{viaje_numero}: cambió {concepto} {pesos(viejo)} → {pesos(nuevo)}\n"
        f"{linea_saldo_dueno(saldo)}"
    )


def _es_linea_de_saldo(linea: str) -> bool:
    return linea.startswith(("Le quedan ", "Lleva ", "Ya no le quedan viáticos", "No le han entregado"))


def marca_cambiado(texto: str, concepto: str, viejo: Plata, nuevo: Plata, quien: str) -> str:
    """El aviso o la confirmación después de cambiar el valor por un reply (U6). La línea
    de saldo de antes se quita: con el valor nuevo ya no es cierta."""
    lineas = [x for x in str(texto).split("\n") if not _es_linea_de_saldo(x)]
    return (
        "\n".join(lineas)
        + f"\n\nCAMBIADO por {quien}: {concepto} pasó de {pesos(viejo)} a {pesos(nuevo)}."
    )


def no_lo_anote() -> str:
    """Contestó que no a «¿lo anoto?» (o «No lo anote»)."""
    return "Listo, no lo anoté."


def no_lo_anote_otra_vez() -> str:
    """Contestó que el duplicado era el mismo gasto."""
    return "Listo, no lo anoté otra vez."


def no_los_anote(cantidad: int) -> str:
    """Respuesta al «No» de «¿Los anoto ahí?» (U7). Los gastos siguen guardados: el dueño
    todavía puede anotarlos con los botones del aviso que ya recibió."""
    return no_lo_anote() if cantidad == 1 else "Listo, no los anoté."


def fin_de_viaje_sin_viaje() -> str:
    """Dice que terminó el viaje, pero no tiene ninguno en curso (U9)."""
    return (
        "No encuentro un viaje en curso a su nombre en Lactis. Si el dueño ya cerró el "
        "viaje, no tiene que hacer nada más."
    )


def toque_un_boton() -> str:
    """Respuesta escrita que no cuadra con ninguna opción (U3)."""
    return "Tóqueme uno de los botones de este mensaje para seguir."


def pregunta_ya_vencida() -> str:
    return "Esta pregunta ya venció. Mándeme el gasto otra vez."


def marca_vencida(texto: str) -> str:
    """La pregunta que venció, sin botones (se edita en el chat del conductor)."""
    return f"{texto}\n\n{pregunta_ya_vencida()}"


def marca_vencida_sin_anotar_otra_vez(texto: str) -> str:
    """Venció «¿Me lo mandó dos veces?» / «¿Lo anoto otra vez?» (o el mismo gasto ya quedó
    anotado con otro mensaje): no se anota otra vez y no se le pide que lo mande, porque
    mandarlo otra vez lo dejaría doble."""
    return f"{texto}\n\nNo lo anoté otra vez."


def pregunta_de_otro() -> str:
    """Alerta si alguien distinto del conductor que mandó el gasto toca su pregunta."""
    return "Esta pregunta es para el conductor que mandó el gasto."


def no_puede_anotar() -> str:
    """Alerta a quien toca [Anotar en #12] sin permiso de crear ni editar en transporte."""
    return "Usted no puede anotar gastos de viajes."


def marca_anotado_por_dueno(texto: str, numero: int, quien: str) -> str:
    """El aviso de reenvío después de que un dueño tocó [Anotar en #12] (U0)."""
    return f"{texto}\n\n{quien} escogió el viaje #{numero}."


def marca_pedido_por_conductor(texto: str, conductor: str, numero: int) -> str:
    """El aviso de reenvío al dueño, después de que el conductor contestó que sí (U7): los
    botones [Anotar en #…] ya no sirven y se quitan."""
    return f"{texto}\n\n{conductor} pidió anotarlo en el viaje #{numero}."


def marca_foto_ya_anotada(texto: str) -> str:
    """El aviso de un gasto guardado sin viaje cuya MISMA foto llegó otra vez y quedó
    anotada: ese gasto ya no se ofrece, para que no quede doble."""
    return f"{texto}\n\nYa quedó anotado: llegó otra vez con la misma foto."


def ya_quedo_resuelto() -> str:
    """Toque de un botón de una pregunta que ya cambió (A5)."""
    return "Eso ya quedó resuelto."


# ------------------------------------------------------------------ confirmación
def _linea_gasto(gasto: GastoTxt, fecha_mensaje: date, con_lugar: bool = False) -> str:
    texto = f"{gasto.concepto} {pesos(gasto.valor)}"
    if con_lugar and gasto.lugar:
        texto += f" en {gasto.lugar}"
    if gasto.fecha != fecha_mensaje:
        texto += f" ({fecha_relativa(gasto.fecha, fecha_mensaje)})"
    return texto


def confirmacion_anotado(
    gastos: Sequence[GastoTxt],
    saldo: CifrasViaticos,
    empresa: str,
    fecha_mensaje: date,
    clase: str = CLASE_TEXTO,
    viaje_numero: int | None = None,
    foto_no_guardada: bool = False,
) -> str:
    """Lo que ve el conductor al quedar anotado (U5, U14). Va con [Deshacer] [Ver en
    Lactis] y no dice «si algo está mal…»: el botón ya lo dice.

    `viaje_numero` solo cuando hay que nombrar el viaje (tiene varios en curso o está
    finalizado). La fecha de cada gasto solo si no es la del mensaje: «(ayer)»."""
    donde = f" en el viaje #{viaje_numero}" if viaje_numero is not None else ""
    if clase == CLASE_VOZ:
        # Primero lo que entendió: es la defensa contra un error de transcripción.
        lineas = [_linea_gasto(g, fecha_mensaje, con_lugar=True) for g in gastos]
        if len(lineas) == 1:
            cuerpo = f"Entendí: {lineas[0]}. Anotado{donde}."
        else:
            cuerpo = "Entendí:\n" + "\n".join(f"• {x}" for x in lineas) + f"\nAnotado{donde}."
    elif clase in (CLASE_FOTO, CLASE_DOCUMENTO) and len(gastos) == 1:
        g = gastos[0]
        fecha = f" ({fecha_relativa(g.fecha, fecha_mensaje)})" if g.fecha != fecha_mensaje else ""
        # La cifra va una sola vez, como «total» del recibo: es lo que el conductor
        # compara con el papel que tiene en la mano.
        cuerpo = f"Del recibo: total {pesos(g.valor)}\nAnotado{donde}: {g.concepto}{fecha}"
    elif clase in (CLASE_FOTO, CLASE_DOCUMENTO):
        cuerpo = f"Del recibo, anotado{donde}:\n" + "\n".join(
            f"• {_linea_gasto(g, fecha_mensaje)}" for g in gastos
        )
    else:
        lineas = [_linea_gasto(g, fecha_mensaje) for g in gastos]
        if len(lineas) == 1:
            cuerpo = f"Anotado{donde}: {lineas[0]}"
        else:
            cuerpo = f"Anotado{donde}:\n" + "\n".join(f"• {x}" for x in lineas)
    texto = f"{cuerpo}\n{linea_saldo(saldo, empresa)}"
    if foto_no_guardada:
        texto += "\n(No pude guardar la foto.)"
    return texto


def fuente_desc(clase: str, texto: str | None, transcripcion: str | None = None) -> str:
    """Lo que mandó el conductor, como se le cita al dueño."""
    if clase == CLASE_VOZ:
        return f"nota de voz: «{recortar(transcripcion, LARGO_TRANSCRIPCION_CITADA)}»"
    if clase in (CLASE_FOTO, CLASE_DOCUMENTO):
        base = "foto del recibo" if clase == CLASE_FOTO else "archivo del recibo"
        if texto and texto.strip():
            return f"{base} con el texto «{recortar(texto, LARGO_TEXTO_CITADO)}»"
        return base
    return f"«{recortar(texto, LARGO_TEXTO_CITADO)}»"


def aviso_dueno_anotado(
    conductor: str,
    viaje_numero: int,
    gastos: Sequence[GastoTxt],
    saldo: CifrasViaticos,
    fecha_mensaje: date,
    clase: str = CLASE_TEXTO,
    texto: str | None = None,
    transcripcion: str | None = None,
) -> str:
    """Aviso SIN sonido al dueño por un gasto anotado (U4): dos líneas, y «Mandó: …» solo
    si fue voz o foto. Va con [Deshacer] (si puede) y [Ver en Lactis]."""
    lista = ", ".join(_linea_gasto(g, fecha_mensaje) for g in gastos)
    lineas = [f"{conductor} · viaje #{viaje_numero}: {lista}", linea_saldo_dueno(saldo)]
    if clase != CLASE_TEXTO:
        lineas.append(f"Mandó: {fuente_desc(clase, texto, transcripcion)}")
    return "\n".join(lineas)


# ------------------------------------------------------------------ Deshacer
def deshacer_listo() -> str:
    return "Listo, lo quité."


def deshacer_listo_conductor() -> str:
    """Lo que ve el conductor al quitar un gasto suyo: si era otro valor, que lo mande bien."""
    return "Listo, lo quité. Si era otro valor, mándemelo otra vez bien."


def aviso_conductor_deshecho(
    quien: str,
    viaje_numero: int,
    gastos: Sequence[tuple[str, Plata]],
    saldo: CifrasViaticos,
    empresa: str,
    finalizado: bool,
) -> str:
    """Al conductor, CON sonido, cuando otro (el dueño) le quita un gasto: le cambió la
    plata y tiene que saberlo. Si el viaje ya estaba cerrado, cómo queda la cuenta."""
    lista = _y([f"{concepto} {pesos(valor)}" for concepto, valor in gastos])
    if not finalizado:
        cierre = linea_saldo(saldo, empresa)
    elif saldo.por_devolver > 0:
        cierre = f"Ahora debe devolver {pesos(saldo.por_devolver)}."
    elif saldo.puesto_de_mas > 0:
        cierre = f"Ahora {empresa} le debe {pesos(saldo.puesto_de_mas)}."
    else:
        cierre = "Ahora quedó cuadrado."
    return f"{quien} quitó del viaje #{viaje_numero}: {lista}.\n{cierre}"


def ya_estaba_deshecho() -> str:
    return "Ya estaba deshecho."


def ya_lo_quitaron_en_lactis() -> str:
    """[Deshacer] de un gasto que alguien ya borró en Lactis: «Listo, lo quité» sería falso."""
    return "Ese gasto ya lo habían quitado en Lactis."


def marca_quitado_en_lactis(texto: str) -> str:
    """La confirmación o el aviso de un gasto que se borró en Lactis, sin botones."""
    return f"{texto}\n\nQUITADO en Lactis"


def no_se_pudo_deshacer(mensaje: str) -> str:
    """Alerta cuando el servicio no deja borrar (viaje finalizado, etc.)."""
    return f"No se pudo deshacer: {_sin_punto_final(mensaje)}."


def conductor_no_puede_deshacer() -> str:
    """El conductor ya no puede deshacer solo (A6): pasaron 48 h, el viaje se cerró, lo
    editaron en Lactis o hubo una entrega o devolución después."""
    return "Eso ya no lo puedo quitar yo. Pídale al dueño que lo corrija en Lactis."


def no_puede_deshacer() -> str:
    return "Usted no puede deshacer este gasto."


def marca_deshecho(texto: str, quien: str, momento: datetime) -> str:
    """El mensaje (confirmación o aviso) editado después de deshacer, sin botones."""
    # fecha_y_hora termina en «a. m.» / «p. m.»: ese punto cierra la frase.
    return f"{texto}\n\nDESHECHO por {quien} {fecha_y_hora(momento)}"


# ------------------------------------------------------------------ preguntas
def marca_respondio(texto: str, opcion: str) -> str:
    """La pregunta editada después de que la contestan, sin botones."""
    return f"{texto}\n\nRespondió: {opcion}"


def pregunta_falta_valor(concepto: str) -> str:
    return f"Entendí {concepto}, pero no cuánto costó. ¿Cuánto fue?"


def pregunta_falta_que_fue(valor: Plata) -> str:
    return f"Entendí {pesos(valor)}, pero no en qué se gastó. ¿En qué fue?"


def pregunta_ilegible() -> str:
    return (
        "No alcanzo a leer el total del recibo. ¿Cuánto fue? Puede tomar la foto otra vez, "
        "con más luz."
    )


def pregunta_valores_confusos() -> str:
    """`varios_valores_confusos`, o dos gastos que necesitan la misma cifra (A2)."""
    return (
        "No me quedó claro cuánto fue cada cosa. Escríbamelo así: «almuerzo 15 mil, peaje "
        "12.500»."
    )


def pregunta_falta_gasto() -> str:
    """`falta_dato` cuando no hay ni concepto ni valor claros."""
    return "No me quedó claro el gasto. ¿En qué gastó y cuánto?"


def pregunta_valor_en_numeros(concepto: str) -> str:
    """La cifra que leyó la IA no está completa en el mensaje (A2): se pide escrita."""
    return f"¿Cuánto fue {concepto}? Escríbamelo en números, por ejemplo 15000."


def pregunta_total_recibo() -> str:
    """Contestó [Ninguno] a los valores del recibo: se pide el total escrito."""
    return "Entonces, ¿cuál es el total del recibo? Escríbamelo en números, por ejemplo 45000."


def pregunta_confirmar_mil(concepto: str, numero: Plata) -> PreguntaTxt:
    """«almuerzo 32» (U11): «¿Almuerzo $32.000?» [Sí] [No, era otro valor]. `numero` es
    la cifra que escribió (32) o la cifra ya por mil (32000): las dos dan lo mismo,
    porque esta pregunta solo existe para cifras escritas menores que mil."""
    valor = numero * 1000 if numero < 1000 else numero
    return PreguntaTxt(
        f"¿{_mayuscula_inicial(concepto)} {pesos(valor)}?",
        (BOTON_SI, BOTON_NO_ERA_OTRO_VALOR),
    )


def escriba_valor_con_ceros() -> str:
    """Después de [No, era otro valor] en `confirmar_mil` (U11). El ejemplo es fijo y
    nunca es el valor que acaba de rechazar (que siempre es un múltiplo de mil): si el
    ejemplo fuera ese, parecería que el bot insiste."""
    return "¿Cuánto fue? Escríbalo completo, con los ceros (por ejemplo 12500 o 12 mil 500)."


def pregunta_valor_recibo_o_texto(valor_recibo: Plata, valor_escrito: Plata) -> PreguntaTxt:
    """Foto con un texto que dice otra cifra (2.2, regla 3)."""
    return PreguntaTxt(
        f"En el recibo leí {pesos(valor_recibo)} y usted escribió {pesos(valor_escrito)}. "
        "¿Cuál anoto?",
        (pesos(valor_recibo), pesos(valor_escrito), BOTON_NINGUNO),
    )


def pregunta_valor_cual(valores: Sequence[Plata], maximo: int = 4, distintos: bool = False) -> PreguntaTxt:
    """Foto o PDF en el que la IA vio varios valores (A3): un botón por valor (máx. 4),
    [Son recibos distintos] si los valores son de gastos de distinta clase, y [Ninguno]."""
    if distintos:
        return PreguntaTxt(
            "Vi varios valores en la foto. ¿Cuál es el total, o son recibos distintos?",
            tuple(pesos(v) for v in list(valores)[:maximo]) + (BOTON_RECIBOS_DISTINTOS, BOTON_NINGUNO),
        )
    return PreguntaTxt(
        "Vi varios valores en el recibo. ¿Cuál es el total?",
        tuple(pesos(v) for v in list(valores)[:maximo]) + (BOTON_NINGUNO,),
    )


def pregunta_confirmar_foto(valor: Plata) -> PreguntaTxt:
    """Valor de una foto que pasa el tope de foto y no está en el texto (A3)."""
    return PreguntaTxt(f"Del recibo leí {pesos(valor)}. ¿Lo anoto?", (BOTON_SI_ANOTAR, BOTON_NO))


def pregunta_confirmar_voz(
    gastos: Sequence[GastoTxt | tuple[Any, ...]], fecha_mensaje: date | None = None
) -> PreguntaTxt:
    """Nota de voz larga o con varias cifras (U14): «Entendí: ACPM $180.000. ¿Está
    bien?». Cada gasto es un `GastoTxt` o `(concepto, valor[, lugar])`."""
    partes = []
    for g in gastos:
        if isinstance(g, GastoTxt):
            referencia = fecha_mensaje if fecha_mensaje is not None else g.fecha
            partes.append(_linea_gasto(g, referencia, con_lugar=True))
        else:
            lugar = g[2] if len(g) > 2 else None
            partes.append(f"{g[0]} {pesos(g[1])}" + (f" en {lugar}" if lugar else ""))
    lista = _y(partes)
    return PreguntaTxt(f"Entendí: {lista}. ¿Está bien?", (BOTON_SI_ANOTAR, BOTON_NO))


def pregunta_valor_alto(concepto: str, valor: Plata) -> PreguntaTxt:
    """Más que el tope para preguntar."""
    return PreguntaTxt(
        f"{_mayuscula_inicial(concepto)} por {pesos(valor)}. Es un valor alto: ¿lo anoto?",
        (BOTON_SI_ANOTAR, BOTON_NO),
    )


def _hace(minutos: int) -> str:
    if minutos <= 0:
        return "hace un momento"
    if minutos < 60:
        return f"hace {minutos} minuto" + ("" if minutos == 1 else "s")
    horas, resto = divmod(minutos, 60)
    texto = f"hace {horas} hora" + ("" if horas == 1 else "s")
    if resto:
        texto += f" y {resto} minuto" + ("" if resto == 1 else "s")
    return texto


def pregunta_duplicado_reciente(concepto: Any, valor: Any, minutos: Any) -> PreguntaTxt:
    """El mismo conductor lo mandó hace menos de 2 h (U10). La opción que dice «mismo»
    nunca anota. Acepta `(concepto, valor, minutos)` o `(minutos, concepto, valor)`."""
    if not isinstance(concepto, str):
        concepto, valor, minutos = valor, minutos, concepto
    return PreguntaTxt(
        f"Eso ya lo anoté {_hace(minutos)}: {concepto} {pesos(valor)}. ¿Me lo mandó dos "
        "veces?",
        (BOTON_SI_ERA_EL_MISMO, BOTON_NO_ES_OTRO),
    )


def pregunta_duplicado_otro_concepto(
    concepto: str, valor: Plata, fecha: date, referencia: date | None, concepto_nuevo: str
) -> PreguntaTxt:
    """Hay un gasto del mismo valor y fecha pero con otro nombre (U10): no se afirma que
    sea el mismo; se pregunta si este es otro gasto."""
    return PreguntaTxt(
        f"Ya hay {concepto} de {pesos(valor)} {_de_fecha(fecha, referencia)} en este viaje. "
        f"¿Su {concepto_nuevo} es otro gasto?",
        (BOTON_SI_ES_OTRO_GASTO, BOTON_NO_ES_EL_MISMO),
    )


def pregunta_duplicado(
    concepto: str, valor: Plata, fecha: date, referencia: date | None = None
) -> PreguntaTxt:
    """Ya hay un gasto igual en el viaje, de cualquier origen (U10). Con `referencia`
    (la fecha del mensaje) dice «de hoy» / «de ayer»."""
    return PreguntaTxt(
        f"Ya hay {concepto} de {pesos(valor)} {_de_fecha(fecha, referencia)} en este viaje. "
        "¿Lo anoto otra vez?",
        (BOTON_SI_ES_OTRO_GASTO, BOTON_NO_ES_EL_MISMO),
    )


_SIN_DATO: Any = object()


def pregunta_fecha(
    concepto: str,
    fecha: date,
    fecha_mensaje: date | None,
    fecha_salida: Any = _SIN_DATO,
    dias_maximo: int = 7,
    fecha_regreso: date | None = None,
) -> PreguntaTxt:
    """La fecha leída no cuadra (2.6, paso 7). Se dice POR QUÉ no cuadra, y el botón de
    esa fecha solo aparece si no es futura (un gasto de mañana no se anota).

    Llamada completa: `(concepto, fecha, fecha_mensaje, fecha_salida[, dias_maximo])`.
    Con solo tres datos `(concepto, fecha, fecha_salida)` no se sabe la fecha del mensaje:
    la razón es la del diseño (cuándo salió el viaje) y no trae botones."""
    if fecha_salida is _SIN_DATO:
        fecha_mensaje, fecha_salida = None, fecha_mensaje
    if fecha_mensaje is None:
        razon = (
            f" (el viaje salió el {fecha_corta(fecha_salida)})" if fecha_salida is not None else ""
        )
        return PreguntaTxt(
            f"{_mayuscula_inicial(concepto)}: la fecha {fecha_corta(fecha)} no me "
            f"cuadra{razon}. ¿Con qué fecha lo anoto?"
        )
    # Cada razón se dice solo si es cierta para esta fecha; si ninguna lo es, no se da.
    if fecha > fecha_mensaje:
        razon = " (todavía no ha llegado)"
    elif fecha_salida is not None and fecha < fecha_salida - timedelta(days=1):
        razon = f" (el viaje salió el {fecha_corta(fecha_salida, fecha_mensaje)})"
    elif fecha < fecha_mensaje - timedelta(days=dias_maximo):
        razon = f" (es de hace más de {dias_maximo} días)"
    elif fecha_regreso is not None and fecha > fecha_regreso:
        razon = f" (el viaje regresó el {fecha_corta(fecha_regreso, fecha_mensaje)})"
    else:
        razon = ""
    opciones: list[str] = []
    if fecha_regreso is not None and fecha > fecha_regreso:
        # Después del regreso: se ofrece el día del regreso, que sí es del viaje.
        opciones.append(boton_con_fecha(fecha_regreso, fecha_mensaje))
    elif fecha == fecha_mensaje and fecha_salida is not None:
        # La fecha leída es la del mensaje (el gasto llegó antes de que se creara el
        # viaje): su botón sería el mismo de «la del mensaje». Se ofrece la salida, pero
        # solo si ya pasó: un gasto con fecha futura no se puede anotar.
        if fecha_salida <= fecha_mensaje:
            opciones.append(boton_con_fecha(fecha_salida, fecha_mensaje))
    elif fecha <= fecha_mensaje:
        opciones.append(boton_con_fecha(fecha, fecha_mensaje))
    opciones += [boton_con_fecha_del_mensaje(fecha_mensaje), BOTON_NO_LO_ANOTE]
    return PreguntaTxt(
        f"{_mayuscula_inicial(concepto)}: la fecha {fecha_corta(fecha, fecha_mensaje)} no me "
        f"cuadra{razon}. ¿Con qué fecha lo anoto?",
        tuple(opciones),
    )


def pregunta_elegir_viaje(
    viajes: Sequence[ViajeTxt] | int, referencia: date | None = None, maximo: int = 4
) -> PreguntaTxt:
    """Varios viajes en curso (2.3): el texto cuenta TODOS; hay un botón por cada uno de
    los primeros `maximo` y [Ninguno]. Con solo la cantidad, trae el texto sin botones."""
    if isinstance(viajes, int):
        return PreguntaTxt(f"Tiene {viajes} viajes en curso. ¿De cuál es este gasto?")
    return PreguntaTxt(
        f"Tiene {len(viajes)} viajes en curso. ¿De cuál es este gasto?",
        tuple(boton_viaje(v, referencia) for v in list(viajes)[:maximo]) + (BOTON_NINGUNO,),
    )


def pregunta_viaje_reciente(
    numero: int, destino: str, termino: date | None, referencia: date | None = None
) -> PreguntaTxt:
    """Sin viaje en curso pero con uno que terminó hace poco (2.3)."""
    cuando = f", que terminó el {fecha_corta(termino, referencia)}" if termino is not None else ""
    return PreguntaTxt(
        f"No tiene un viaje en curso. ¿Este gasto es del viaje #{numero} a {destino}{cuando}?",
        (BOTON_SI_DE_ESE_VIAJE, BOTON_NO),
    )


def pregunta_reenviado() -> PreguntaTxt:
    """Mensaje reenviado (A14)."""
    return PreguntaTxt(
        "Este mensaje es reenviado. ¿Ese gasto lo pagó usted en este viaje?",
        (BOTON_SI, BOTON_NO),
    )


def pregunta_gastos_sin_anotar(numero: int, destino: str, valores: Sequence[Plata]) -> PreguntaTxt:
    """Ya existe el viaje y hay gastos guardados sin anotar (U7). El total es la suma de
    los mismos valores que se van a anotar."""
    total = pesos(_total(valores))
    if len(valores) == 1:
        texto = (
            f"Ya está creado el viaje #{numero} a {destino}. Tengo 1 gasto suyo sin anotar "
            f"({total}). ¿Lo anoto ahí?"
        )
        return PreguntaTxt(texto, (BOTON_SI_ANOTARLO, BOTON_NO))
    texto = (
        f"Ya está creado el viaje #{numero} a {destino}. Tengo {len(valores)} gastos suyos "
        f"sin anotar ({total}). ¿Los anoto ahí?"
    )
    return PreguntaTxt(texto, (BOTON_SI_ANOTARLOS, BOTON_NO))


def pregunta_cambiar_valor(concepto: str, viejo: Plata, nuevo: Plata) -> PreguntaTxt:
    """Respuesta a una confirmación con un valor nuevo (U6)."""
    return PreguntaTxt(
        f"¿Cambio {concepto} {pesos(viejo)} por {pesos(nuevo)}?", (BOTON_SI_CAMBIAR, BOTON_NO)
    )


# ------------------------------------------------------------------ avisos al dueño
def motivo_reenvio(
    motivo: str,
    conductor_nombre: str | None = None,
    detalle: str | None = None,
    viaje_numero: int | None = None,
) -> str:
    """Por qué no se anotó (sin punto final): va en «Motivo: …»."""
    if motivo == MOTIVO_SIN_VIAJE:
        return (
            "no tiene un viaje en curso a su nombre (revise que el conductor del viaje esté "
            f"escrito «{conductor_nombre or ''}»)"
        )
    if motivo == MOTIVO_NO_ES_DE_SUS_VIAJES:
        cuales = f" ({detalle})" if detalle else ""
        return f"él dijo que no es de sus viajes en curso{cuales}"
    if motivo == MOTIVO_ENTREGA_DE_VIATICOS:
        return "es una entrega de viáticos: anótela en Lactis si es correcta"
    if motivo == MOTIVO_DEVOLUCION:
        return "es una devolución de viáticos: anótela en Lactis cuando reciba la plata"
    if motivo == MOTIVO_FIADO_O_PAGO_OTRO:
        return "dice que quedó fiado o que lo pagó otra persona: anótelo en Lactis si corresponde"
    if motivo == MOTIVO_VIAJE_ANULADO:
        numero = f" #{viaje_numero}" if viaje_numero is not None else ""
        return f"el viaje{numero} está anulado: anótelo en Lactis en el viaje que corresponda"
    if motivo == MOTIVO_REGLA_SERVICIO:
        return f"Lactis no lo dejó anotar ({_sin_punto_final(detalle)}): revíselo en Lactis"
    return "no lo pude anotar: revíselo en Lactis"


def aviso_dueno_reenvio(
    conductor: str,
    motivo: str,
    clase: str,
    texto: str | None,
    transcripcion: str | None = None,
    conductor_nombre: str | None = None,
    detalle: str | None = None,
    viaje_numero: int | None = None,
    con_botones_de_viaje: bool = False,
    dias_para_crear_viaje: int = DIAS_PARA_CREAR_VIAJE,
    con_boton_fiado: bool = False,
) -> str:
    """Aviso CON sonido al dueño por un mensaje que no se anotó (1.6 «Reenvío», U4, U7).

    Sin viaje: el mensaje queda guardado y, si el viaje aparece en esos días, el barrido
    le pregunta al conductor (U7); con viajes en curso, el dueño además tiene un botón
    por viaje (`boton_anotar_en_viaje`, U0)."""
    lineas = [
        f"{PIDE_ACCION} {conductor} mandó esto y no lo anoté:",
        fuente_desc(clase, texto, transcripcion),
        "Motivo: "
        + motivo_reenvio(motivo, conductor_nombre or conductor, detalle, viaje_numero)
        + ".",
    ]
    if motivo in (MOTIVO_SIN_VIAJE, MOTIVO_NO_ES_DE_SUS_VIAJES):
        lineas.append(
            f"Si crea el viaje en los próximos {dias_para_crear_viaje} días, le pregunto a él "
            "si lo anoto ahí."
        )
        if con_botones_de_viaje:
            lineas.append("O toque aquí el viaje donde lo anoto.")
    elif motivo == MOTIVO_FIADO_O_PAGO_OTRO and con_boton_fiado:
        lineas.append(_LINEA_BOTON_FIADO)
    return "\n".join(lineas)


def aviso_dueno_pregunta_vencida(conductor: str, texto_corto: str) -> str:
    """Una pregunta quedó 24 h sin respuesta (U7)."""
    return (
        f"{PIDE_ACCION} {conductor} mandó «{recortar(texto_corto, 80)}» y no terminó de "
        "responderme. No quedó anotado."
    )


def aviso_dueno_suscripcion() -> str:
    """El motivo real de `no_puedo_anotar_ahora`, una vez al día (U13)."""
    return (
        f"{PIDE_ACCION} la suscripción de Lactis no está al día, así que no estoy anotando "
        "los gastos que mandan los conductores. Revísela en Lactis."
    )


def aviso_dueno_sin_ia() -> str:
    return (
        f"{PIDE_ACCION} no estoy anotando los gastos que mandan los conductores porque "
        "falta configurar la lectura de mensajes en el servidor de Lactis. Mientras tanto, "
        "anótelos en Lactis."
    )


def aviso_dueno_tope_lecturas() -> str:
    return (
        f"{PIDE_ACCION} por hoy llegué al límite de mensajes que puedo leer, así que los "
        "gastos que manden los conductores no quedan anotados. Anótelos en Lactis o "
        "pídales que me los manden mañana."
    )


def aviso_dueno_tope_voz() -> str:
    return (
        f"{PIDE_ACCION} por hoy llegué al límite de minutos de notas de voz, así que las "
        "notas de voz de los conductores no quedan anotadas. Pídales que me escriban los "
        "gastos o anótelos en Lactis."
    )


def aviso_dueno_fin_de_viaje(conductor: str, numero: int, destino: str) -> str:
    """El conductor dice que terminó (U9). Va con [Ver en Lactis]."""
    return (
        f"{PIDE_ACCION} {conductor} dice que terminó el viaje #{numero} a {destino}. "
        "Ciérrelo en Lactis cuando revise los gastos."
    )


def linea_resumen_diario(
    conductor: str, numero: int, valores: Sequence[Plata], saldo: CifrasViaticos
) -> str:
    """Una línea por viaje del resumen de las 8 p. m. (U4). El total es la suma de los
    mismos gastos que se cuentan."""
    gastos = "1 gasto" if len(valores) == 1 else f"{len(valores)} gastos"
    return (
        f"Hoy en el viaje #{numero} {conductor} anotó {gastos} por {pesos(_total(valores))}. "
        f"{linea_saldo_dueno(saldo)}"
    )


def resumen_diario(lineas: Sequence[str]) -> str:
    return "\n".join(lineas)


def notificacion_de_aviso(texto: str) -> tuple[str, str]:
    """(título, mensaje) de la notificación de Lactis que respalda un aviso que pide
    acción (A15), con los largos de la tabla de notificaciones."""
    cuerpo = texto
    if cuerpo.startswith(PIDE_ACCION):
        cuerpo = _mayuscula_inicial(cuerpo[len(PIDE_ACCION):].strip())
    titulo = recortar("Telegram: hay algo por revisar", LARGO_TITULO_NOTIFICACION)
    return titulo, recortar(cuerpo, LARGO_MENSAJE_NOTIFICACION)


# ------------------------------------------------------------------ fin del viaje
def _cuentas(saldo: CifrasViaticos) -> str:
    """«le entregaron $300.000, gastó $200.000 y devolvió $40.000» (sin mayúscula)."""
    if saldo.entregado == 0 and saldo.gastado == 0:
        return "no le entregaron viáticos ni anotó gastos"
    if saldo.entregado == 0:
        return f"no le entregaron viáticos y gastó {pesos(saldo.gastado)}"
    if saldo.devuelto > 0:
        return (
            f"le entregaron {pesos(saldo.entregado)}, gastó {pesos(saldo.gastado)} y "
            f"devolvió {pesos(saldo.devuelto)}"
        )
    return f"le entregaron {pesos(saldo.entregado)} y gastó {pesos(saldo.gastado)}"


def fin_de_viaje_conductor(numero: int, saldo: CifrasViaticos, empresa: str) -> str:
    """El conductor dice que terminó el viaje (U9). Al dueño le llega
    `aviso_dueno_fin_de_viaje`."""
    if saldo.por_devolver > 0:
        cierre = f"le quedan {pesos(saldo.por_devolver)} por devolver"
    elif saldo.puesto_de_mas > 0:
        cierre = f"{empresa} le debe {pesos(saldo.puesto_de_mas)}"
    else:
        cierre = "quedó cuadrado"
    return (
        f"Listo. Le aviso al dueño para que cierre el viaje #{numero}. Hasta ahora "
        f"{_cuentas(saldo)}; {cierre}."
    )


def fin_de_viaje_ya_avisado(numero: int, saldo: CifrasViaticos, empresa: str) -> str:
    """Vuelve a decir que terminó: el aviso al dueño ya salió la primera vez y no se
    repite, así que no se le promete otro. Mismas cifras."""
    if saldo.por_devolver > 0:
        cierre = f"le quedan {pesos(saldo.por_devolver)} por devolver"
    elif saldo.puesto_de_mas > 0:
        cierre = f"{empresa} le debe {pesos(saldo.puesto_de_mas)}"
    else:
        cierre = "quedó cuadrado"
    return (
        f"Ya le avisé al dueño que terminó el viaje #{numero}. Hasta ahora "
        f"{_cuentas(saldo)}; {cierre}."
    )


def viaje_cerrado_conductor(numero: int, saldo: CifrasViaticos, empresa: str) -> str:
    """Al conductor cuando el viaje se finaliza en Lactis (U9). Mismas cifras que la
    pantalla de viáticos. No dice quién lo cerró: puede ser cualquier usuario."""
    if saldo.por_devolver > 0:
        cierre = f"Debe devolver {pesos(saldo.por_devolver)}."
    elif saldo.puesto_de_mas > 0:
        cierre = f"{empresa} le debe {pesos(saldo.puesto_de_mas)}."
    else:
        cierre = "Quedó cuadrado."
    return (
        f"El viaje #{numero} quedó cerrado en Lactis. {_mayuscula_inicial(_cuentas(saldo))}. "
        f"{cierre}"
    )


# ======================================================================= fletes
# El conductor manda el flete («200 cajas de tomate para Don Pedro a 3.000, a crédito»),
# el bot le pregunta lo que falte y le muestra el resumen con [Anotar] [Corregir]. Nada se
# guarda hasta que toca [Anotar]: un flete es plata que se cobra y entra en la cartera.
BOTON_ANOTAR_FLETE = "Anotar"
BOTON_CORREGIR_FLETE = "Corregir"
BOTON_IDA = "Ida"
BOTON_REGRESO = "Regreso"
BOTON_DE_CONTADO = "De contado (ya pagó)"
BOTON_A_CREDITO = "A crédito (queda debiendo)"
BOTON_SI_DE_CONTADO = "Sí, de contado"


@dataclass(frozen=True)
class LineaFleteTxt:
    """Un producto del flete como se muestra: «200 cajas de tomate a $3.000 la caja:
    $600.000». `valor` es cantidad × precio redondeado a centavos, igual que en Lactis,
    y el total del flete es la suma exacta de los `valor`."""

    descripcion: str
    unidad: str  # kg, caja, bulto, unidad o fijo
    cantidad: Decimal
    precio: Plata
    valor: Plata


_UNIDAD_TXT = {
    "kg": ("kilo", "kilos", "el kilo"),
    "caja": ("caja", "cajas", "la caja"),
    "bulto": ("bulto", "bultos", "el bulto"),
    "unidad": ("unidad", "unidades", "cada una"),
}


def cantidad_txt(cantidad: Decimal | int | float) -> str:
    """«200», «1.500», «12,5»: punto de miles y coma decimal, sin ceros de sobra."""
    valor = Decimal(str(cantidad)).quantize(Decimal("0.01"))
    if valor == valor.to_integral_value():
        return f"{int(valor):,}".replace(",", ".")
    texto = f"{valor:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return texto.rstrip("0")


def linea_flete(linea: LineaFleteTxt) -> str:
    if linea.unidad not in _UNIDAD_TXT:  # fijo: un valor por todo
        return f"{linea.descripcion}: {pesos(linea.valor)}"
    uno, varios, cada = _UNIDAD_TXT[linea.unidad]
    nombre = uno if Decimal(str(linea.cantidad)) == 1 else varios
    return (
        f"{cantidad_txt(linea.cantidad)} {nombre} de {linea.descripcion} a "
        f"{pesos(linea.precio)} {cada}: {pesos(linea.valor)}"
    )


def _quien_flete(cliente: str | None, ocasional: bool, queso_propio: bool) -> str:
    if queso_propio:
        return "Queso de la casa (no se le cobra a nadie)"
    if ocasional:
        return f"{cliente} (no está en sus clientes de Lactis)"
    return cliente or ""


def _pago_flete(de_contado: bool) -> str:
    return "pagado de contado" if de_contado else "a crédito (queda debiendo)"


def flete_que_lleva() -> str:
    """Dijo que lleva un flete pero no qué, o no se entendió."""
    return (
        "¿Qué lleva, para quién y a cómo? Por ejemplo: «200 cajas de tomate para Don Pedro "
        "a 3.000 la caja»."
    )


def flete_uno_por_mensaje() -> str:
    return (
        "Ahí vienen fletes de varios clientes. Mándeme uno por mensaje, un cliente a la vez, "
        "y se los anoto uno por uno. No anoté nada."
    )


def flete_demasiados_productos(maximo: int) -> str:
    return f"Un flete puede llevar hasta {maximo} productos. Divídalo en dos mensajes. No anoté nada."


def flete_sin_viaje() -> str:
    return (
        "No tiene un viaje en curso a su nombre, así que no anoté el flete: los fletes van "
        "en un viaje abierto. Cuando el dueño cree el viaje, mándemelo otra vez."
    )


def flete_no_es_de_sus_viajes() -> str:
    return "Listo, no lo anoté. Los fletes solo los anoto en un viaje en curso suyo."


def flete_viaje_cerrado(numero: int) -> str:
    return (
        f"El viaje #{numero} ya no está en curso, así que no anoté el flete. Si es de ese "
        "viaje, el dueño lo anota en Lactis."
    )


def flete_pregunta_cantidad(descripcion: str, unidad: str) -> str:
    if unidad in _UNIDAD_TXT:
        return f"¿Cuántos {_UNIDAD_TXT[unidad][1]} de {descripcion} lleva?".replace(
            "Cuántos cajas", "Cuántas cajas"
        ).replace("Cuántos unidades", "Cuántas unidades")
    return f"¿Cuánto lleva de {descripcion}?"


def flete_pregunta_precio(descripcion: str, unidad: str) -> str:
    """Se contesta con la cifra sola («3.000») o con un mensaje que lo diga."""
    if unidad in _UNIDAD_TXT:
        pregunta = f"¿A cómo va {_UNIDAD_TXT[unidad][2]} de {descripcion}?"
        if unidad == "unidad":
            pregunta = f"¿A cómo va cada unidad de {descripcion}?"
    else:
        pregunta = f"¿Cuánto vale el flete de {descripcion}?"
    return f"{pregunta} Escríbame el precio, por ejemplo «3.000»."


def flete_pregunta_tarifa_queso() -> str:
    return (
        "¿A qué tarifa por kilo anoto el queso de la casa? El carro no tiene tarifa base en "
        "Lactis. Escríbame la tarifa, por ejemplo «1.200»."
    )


def flete_queso_en_kilos() -> str:
    return "El queso de la casa se anota en kilos, en un solo renglón. Dígame cuántos kilos van."


def flete_pregunta_cliente() -> str:
    return "¿Para quién es la carga? Dígame el nombre del cliente."


def pregunta_sentido_flete() -> PreguntaTxt:
    return PreguntaTxt("¿El flete es de ida o de regreso?", (BOTON_IDA, BOTON_REGRESO))


def pregunta_pago_flete(cliente: str) -> PreguntaTxt:
    return PreguntaTxt(
        f"¿{cliente} ya pagó el flete o queda debiendo?", (BOTON_DE_CONTADO, BOTON_A_CREDITO)
    )


def pregunta_cliente_flete(nombre: str, clientes: Sequence[str], hay_mas: bool) -> PreguntaTxt:
    """Varios clientes del directorio se llaman parecido: que escoja. El último botón es
    para anotarlo con el nombre que dijo, como cliente ocasional (solo de contado)."""
    texto = f"¿Cuál de sus clientes es «{nombre}»?"
    if hay_mas:
        texto += (
            " Hay más con ese nombre: si no está aquí, mándeme el flete otra vez con el "
            "nombre completo."
        )
    opciones = [recortar(c, 48) for c in clientes] + [recortar(f"Otro: {nombre}", 48)]
    return PreguntaTxt(texto, opciones)


def pregunta_ocasional_a_credito(nombre: str) -> PreguntaTxt:
    return PreguntaTxt(
        f"«{nombre}» no está en sus clientes de Lactis, y a crédito solo se anota a un "
        "cliente de allá. ¿Lo anoto de contado (ya pagó)?",
        (BOTON_SI_DE_CONTADO, BOTON_NO_LO_ANOTE),
    )


def resumen_flete(
    viaje_numero: int,
    destino: str,
    sentido: str,
    cliente: str | None,
    lineas: Sequence[LineaFleteTxt],
    total: Plata,
    *,
    de_contado: bool,
    ocasional: bool = False,
    queso_propio: bool = False,
    tarifa_del_carro: bool = False,
    cambio: bool = False,
) -> PreguntaTxt:
    """Lo que se va a anotar, con [Anotar] [Corregir] [No lo anote]. El total es la suma
    exacta de los renglones. `cambio`: tocó [Anotar] pero algo cambió desde el resumen
    que vio (la tarifa del carro, el viaje o el cliente): se le muestra otra vez."""
    partes = [
        *(["Algo cambió desde el resumen anterior. Revíselo otra vez:"] if cambio else []),
        f"Así entendí el flete del viaje #{viaje_numero} ({destino}):",
        f"{sentido.capitalize()} · {_quien_flete(cliente, ocasional, queso_propio)}",
        *(f"• {linea_flete(linea)}" for linea in lineas),
    ]
    if tarifa_del_carro:
        partes.append("(a la tarifa por kilo del carro)")
    if queso_propio:
        partes.append(f"Total: {pesos(total)}. No es plata que entre: sirve para medir el viaje.")
    else:
        partes.append(f"Total: {pesos(total)}, {_pago_flete(de_contado)}.")
    partes.append("¿Lo anoto?")
    return PreguntaTxt("\n".join(partes), (BOTON_ANOTAR_FLETE, BOTON_CORREGIR_FLETE, BOTON_NO_LO_ANOTE))


def flete_cifra_muy_grande() -> str:
    return (
        "Ese flete da una cifra demasiado grande para Lactis. Revise las cantidades y los "
        "precios y dígame cómo es. No anoté nada."
    )


def deshacer_flete_listo_conductor() -> str:
    return "Listo, quité el flete. Si estaba mal, mándemelo otra vez."


def flete_corregir() -> str:
    return (
        "Dígame qué hay que cambiar (por ejemplo «son 250 cajas», «a 3.500» o «es de "
        "regreso») y le muestro el flete otra vez. No anoté nada."
    )


def confirmacion_flete(
    viaje_numero: int,
    sentido: str,
    cliente: str | None,
    total: Plata,
    *,
    de_contado: bool,
    queso_propio: bool = False,
) -> str:
    """Al quedar anotado. Va con [Deshacer] [Ver en Lactis]."""
    if queso_propio:
        return f"Anotado en el viaje #{viaje_numero} ({sentido}): queso de la casa por {pesos(total)}."
    return (
        f"Anotado el flete en el viaje #{viaje_numero} ({sentido}): {cliente}, "
        f"{pesos(total)}, {_pago_flete(de_contado)}."
    )


def aviso_dueno_flete(
    conductor: str,
    viaje_numero: int,
    sentido: str,
    cliente: str | None,
    lineas: Sequence[LineaFleteTxt],
    total: Plata,
    *,
    de_contado: bool,
    ocasional: bool = False,
    queso_propio: bool = False,
) -> str:
    """Aviso SIN sonido al dueño: el conductor anotó un flete. Va con [Deshacer] (si
    puede eliminar) y [Ver en Lactis]."""
    partes = [
        f"{conductor} anotó un flete · viaje #{viaje_numero} ({sentido})",
        _quien_flete(cliente, ocasional, queso_propio),
        *(f"• {linea_flete(linea)}" for linea in lineas),
    ]
    if queso_propio:
        partes.append(f"Total: {pesos(total)}")
    else:
        partes.append(f"Total: {pesos(total)}, {_pago_flete(de_contado)}")
    return "\n".join(partes)


def aviso_conductor_flete_deshecho(quien: str, viaje_numero: int, cliente: str | None, total: Plata) -> str:
    de = f" de {cliente}" if cliente else ""
    return f"{quien} quitó el flete{de} por {pesos(total)} del viaje #{viaje_numero}."


def flete_ya_quitado_en_lactis() -> str:
    return "Ese flete ya lo habían quitado en Lactis."
