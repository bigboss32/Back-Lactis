"""`decidir()`: qué hace Lactis con un mensaje de gasto ya leído (diseño §2.6 con las
enmiendas A1, A2, A3, A5, A13, A14, U3, U9, U10, U11 y U14).

Es una función PURA: no toca la base, ni Telegram, ni Claude, ni el reloj. Recibe todo
lo que necesita en una `EntradaDecision` y devuelve UNA de cinco decisiones:

- `Anotar`: los gastos van a los viáticos del viaje (A1: ya no hay camino «normal»).
- `Preguntar`: falta algo y se le pregunta al conductor, UNA cosa a la vez.
- `Reenviar`: no se anota y se le manda al dueño (entregas, devoluciones, fiado, sin viaje).
- `Responder`: no hay nada que anotar (consulta, corrección, «no lo anote», sin gasto).
- `FinDeViaje`: el conductor dice que terminó el viaje (U9).
- `AnotarFlete`: el conductor confirmó con [Anotar] el resumen de un flete.

Por qué pura: el anotador la llama DOS veces (A4), una con lo leído y otra dentro de la
transacción, después del `FOR UPDATE` del vínculo y con datos frescos; y cada respuesta a
una pregunta la vuelve a llamar con la lectura guardada (sin otra llamada a Claude). Si
dependiera de la base o de la hora, esas llamadas podrían dar resultados distintos para
lo mismo y un reproceso cambiaría la plata.

Cómo se encadenan las preguntas: cada `Pregunta` trae una `clave` («viaje», «mil:0»,
«dup:1»…). Quien recibe la respuesta guarda `respuestas[clave] = opcion.valor` en
`telegram_mensajes.respuestas` (con `registrar_respuesta`) y vuelve a llamar `decidir()`.
Así cada respuesta queda atada a lo que se preguntó y no al orden en que llegó, y
repetirla no cambia nada.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.modules.telegram import montos, textos
from app.modules.telegram.nombres import clave_conductor, coincide_flexible
from app.modules.telegram.models import (
    CATEGORIAS_LEIDAS,
    CLASE_DOCUMENTO,
    CLASE_FOTO,
    CLASE_VOZ,
    MOTIVO_DEMASIADOS_GASTOS,
    MOTIVO_DEVOLUCION,
    MOTIVO_ENTREGA_DE_VIATICOS,
    MOTIVO_ERA_EL_MISMO,
    MOTIVO_FIADO_O_PAGO_OTRO,
    MOTIVO_FIN_DE_VIAJE,
    MOTIVO_FLETE_SIN_VIAJE,
    MOTIVO_FLETE_VIAJE_CERRADO,
    MOTIVO_NO_ES_DE_SUS_VIAJES,
    MOTIVO_REENVIADO_AJENO,
    MOTIVO_RESPONDIO_NO,
    MOTIVO_SIN_GASTO,
    MOTIVO_SIN_VIAJE,
    MOTIVO_VARIOS_FLETES,
    MOTIVO_VIAJE_ANULADO,
    PREGUNTA_CONFIRMAR_FLETE,
    PREGUNTA_CONFIRMAR_FOTO,
    PREGUNTA_CONFIRMAR_MIL,
    PREGUNTA_CONFIRMAR_VOZ,
    PREGUNTA_DUPLICADO,
    PREGUNTA_ELEGIR_VIAJE,
    PREGUNTA_FALTA_DATO,
    PREGUNTA_FECHA,
    PREGUNTA_FLETE_CLIENTE,
    PREGUNTA_FLETE_PAGO,
    PREGUNTA_FLETE_SENTIDO,
    PREGUNTA_REENVIADO,
    PREGUNTA_VALOR_ALTO,
    PREGUNTA_VALOR_CUAL,
    PREGUNTA_VIAJE_RECIENTE,
    RESULTADO_ANOTADO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    RESULTADO_REENVIADO,
    RESULTADO_RESPONDIDO,
)
from app.modules.telegram.textos import GastoTxt, LineaFleteTxt, PreguntaTxt, Saldo, ViajeTxt
from app.modules.transporte.models import (
    ESTADO_VIAJE_ANULADO,
    ESTADO_VIAJE_EN_CURSO,
    ESTADO_VIAJE_FINALIZADO,
)
from app.utils.export import pesos

# ----------------------------------------------------------------------------- constantes

# Valores de `tipo` del esquema de lectura (§5.2 + U9). Se repiten aquí como texto para que
# decidir() no importe lectura.py (que trae el SDK de Anthropic).
TIPO_GASTOS = "gastos"
TIPO_ENTREGA = "entrega_de_viaticos"
TIPO_DEVOLUCION = "devolucion"
TIPO_CORRECCION = "correccion"
TIPO_CONSULTA_SALDO = "consulta_saldo"
TIPO_FIN_DE_VIAJE = "fin_de_viaje"
TIPO_FLETE = "flete"
TIPO_OTRO = "otro"

FORMAS_QUE_SE_REENVIAN = ("fiado", "lo_pago_otro")

FALTA_NADA = "nada"
FALTA_VALOR = "valor"
FALTA_QUE_FUE = "que_fue"
FALTA_ILEGIBLE = "ilegible"
FALTA_VARIOS = "varios_valores_confusos"

# Lo que el procesador tiene que armar cuando la decisión es un Responder con consulta.
CONSULTA_SALDO = "saldo"  # responde igual que /viaticos, con el resumen fresco
CONSULTA_CORREGIR = "corregir"  # U6: las últimas anotaciones con Deshacer

# Valores que se guardan en `respuestas`. Los de viaje son el id en hex, los de fecha la
# fecha ISO y los de plata los dígitos del valor en pesos.
RESP_SI = "si"
RESP_NO = "no"
RESP_MISMO = "mismo"
RESP_OTRO = "otro"
RESP_HOY = "hoy"
RESP_NINGUNO = "ninguno"
RESP_VARIOS = "varios"  # «son recibos distintos» en una foto con varios valores
# Fletes: claves «sentido», «cliente», «pago», «precio:{j}» y «flete» (el resumen).
RESP_IDA = "ida"
RESP_REGRESO = "regreso"
RESP_CONTADO = "contado"
RESP_CREDITO = "credito"
RESP_OCASIONAL = "ocasional"  # el cliente no es del directorio: va con el nombre que dijo
RESP_ANOTAR = "anotar"
RESP_CORREGIR = "corregir"

# Sentido de un botón, para que U3 sepa a cuál equivale un «sí» o un «no» escrito.
SENTIDO_SI = "si"
SENTIDO_NO = "no"
SENTIDO_NEUTRO = ""

MAX_GASTOS = textos.MAX_GASTOS_POR_MENSAJE  # §2.6 paso 4
MAX_BOTONES_VIAJE = 4  # §2.3
MAX_BOTONES_VALOR = 4  # A3
DIAS_FINALIZADO_RECIENTE = 3  # §2.3: un viaje que terminó hace ≤3 días aún recibe gastos
DIAS_FECHA_VIEJA = 7  # §2.6 paso 7: un gasto de hace más de una semana se pregunta
MINUTOS_MISMO_ENVIO = 120  # U10: «me lo mandó dos veces» solo si fue hace menos de 2 h
MAX_CARACTERES_VOZ = 200  # U14: una nota larga se confirma antes de anotar
VALOR_MAXIMO = 999_999_999_999  # PlataPositiva: 14 dígitos con 2 decimales
MAX_PALABRAS_RESPUESTA = 4  # U3: más que eso ya no es una respuesta corta a un botón
MAX_PRODUCTOS_FLETE = 20  # MAX_LINEAS_SERVICIO de transporte
MAX_BOTONES_CLIENTE = 4
MAXIMO_CANTIDAD_FLETE = Decimal("9999999999.99")  # Numeric(12, 2) de las líneas
MAXIMO_PLATA_FLETE = Decimal("999999999999.99")  # MAXIMO_PLATA de transporte
MAXIMO_TARIFA_KILO = Decimal("9999999999.99")  # MAXIMO_KILOS de transporte
LARGO_CLIENTE = 150  # viaje_servicios.cliente_nombre
CENTAVOS = Decimal("0.01")

# U10: las dos variantes del duplicado ponen el «sí» en botones contrarios; por eso cada
# botón lleva sus palabras, que pesan más que un «sí» escrito (U3).
PALABRAS_MISMO = ("mismo", "repetido", "dos veces")
PALABRAS_OTRO = ("otro", "otra", "distinto", "diferente")

# --------------------------------------------------------------------------- entradas


@dataclass(frozen=True)
class GastoParaDecidir:
    """Un gasto tal como lo leyó el modelo (espejo de `GastoLeido` del esquema §5.2)."""

    valor_cop: int | None
    valor_literal: str | None
    categoria: str
    concepto: str
    lugar: str | None = None
    fecha: date | None = None
    forma_pago: str = "no_dice"  # la de ESTE gasto («y el ACPM quedó fiado»)


@dataclass(frozen=True)
class ProductoParaDecidir:
    """Un producto de un flete leído (espejo de `ProductoLeido`)."""

    descripcion: str
    unidad: str  # kg, caja, bulto, unidad o fijo
    cantidad: Decimal | None = None
    precio_cop: int | None = None


@dataclass(frozen=True)
class FleteParaDecidir:
    """Un flete leído (espejo de `FleteLeido`)."""

    cliente: str | None = None
    queso_propio: bool = False
    sentido: str = "no_dice"
    pago: str = "no_dice"
    productos: tuple[ProductoParaDecidir, ...] = ()


@dataclass(frozen=True)
class LecturaParaDecidir:
    """Lo que devolvió el modelo (espejo de `LecturaMensaje`). Copia propia para que
    decidir() se pruebe sin el SDK y se llame igual con la lectura guardada en JSON."""

    tipo: str
    gastos: tuple[GastoParaDecidir, ...] = ()
    fletes: tuple[FleteParaDecidir, ...] = ()
    forma_pago: str = "no_dice"
    falta: str = FALTA_NADA
    completa_anterior: bool = False
    nota: str | None = None


@dataclass(frozen=True)
class Fuente:
    """Lo que mandó el conductor. `texto` es el texto del mensaje o el pie de la foto;
    `transcripcion`, lo que dijo en la nota de voz. `anterior` es el mensaje que este
    completa (continuación, §1.6 paso 8): sus cifras también cuentan como escritas."""

    clase: str
    texto: str = ""
    transcripcion: str = ""
    reenviado: bool = False  # A14: message.forward_origin presente
    anterior: Fuente | None = None

    @property
    def tiene_imagen(self) -> bool:
        if self.clase in (CLASE_FOTO, CLASE_DOCUMENTO):
            return True
        return self.anterior is not None and self.anterior.tiene_imagen

    def textos_escritos(self) -> list[str]:
        """Lo que el conductor escribió o dijo, en orden: aquí se buscan los montos (A2).
        Cada pedazo se analiza aparte para que un tramo nunca junte dos mensajes."""
        partes = [self.texto, self.transcripcion]
        if self.anterior is not None:
            partes += self.anterior.textos_escritos()
        return [p for p in partes if p]


@dataclass(frozen=True)
class ViajeCandidato:
    """Un viaje del conductor (ya filtrado por su nombre, §2.3/U0). Llegan los en curso y
    los finalizados; decidir() escoge. `resumen` son las cifras de
    `ViaticosService.resumen()` (para el texto del fin de viaje, U9)."""

    id: uuid.UUID
    numero: int
    origen: str
    destino: str
    estado: str
    fecha_salida: date
    resumen: Saldo
    fecha_regreso: date | None = None
    # Fecha (hora Colombia) de la última modificación: es la del cierre cuando el viaje
    # finalizado no tiene fecha de regreso (§2.3).
    fecha_cierre: date | None = None
    # La tarifa base por kilo del vehículo: la del queso de la casa si no dice otra.
    tarifa_kilo: Decimal | None = None

    @property
    def terminado_el(self) -> date | None:
        return self.fecha_regreso or self.fecha_cierre

    @property
    def txt(self) -> ViajeTxt:
        return ViajeTxt(self.numero, self.destino, self.fecha_salida)


@dataclass(frozen=True)
class GastoVigente:
    """Un gasto que ya está en un viaje (de cualquier origen), para el duplicado (U10).
    `vinculo_id` es el vínculo que lo mandó por Telegram; None si se anotó en Lactis."""

    viaje_id: uuid.UUID
    valor: Any  # Decimal o int: se compara por valor
    fecha: date
    concepto: str
    creado_en: datetime
    vinculo_id: uuid.UUID | None = None
    # La categoría que leyó la IA (`vehiculo_gastos.categoria_leida`); None si se anotó en
    # Lactis. Dos gastos del mismo valor con categorías distintas no son el mismo.
    categoria: str | None = None


@dataclass(frozen=True)
class ClienteCandidato:
    """Un cliente del directorio de la empresa, para reconocer «Don Pedro» en un flete."""

    id: uuid.UUID
    nombre: str


@dataclass(frozen=True)
class Topes:
    """Los topes configurables. Se pasan como dato para que decidir() siga pura y las
    pruebas no tengan que tocar las settings."""

    preguntar: int = 1_000_000  # TELEGRAM_TOPE_PREGUNTAR
    foto: int = 200_000  # TELEGRAM_TOPE_FOTO (A3)

    @classmethod
    def desde_settings(cls) -> Topes:
        from app.core.config import settings

        return cls(
            preguntar=int(settings.TELEGRAM_TOPE_PREGUNTAR),
            foto=int(settings.TELEGRAM_TOPE_FOTO),
        )


@dataclass(frozen=True)
class EntradaDecision:
    lectura: Any  # LecturaParaDecidir, LecturaMensaje (Pydantic) o su dict guardado
    fuente: Fuente
    fecha_mensaje: date  # message.date en hora Colombia: un reproceso no cambia la fecha
    momento_mensaje: datetime  # el mismo instante, con hora (para «hace n minutos»)
    vinculo_id: uuid.UUID
    candidatos: Sequence[ViajeCandidato] = ()
    gastos_vigentes: Sequence[GastoVigente] = ()
    respuestas: Mapping[str, str] = field(default_factory=dict)
    n_pregunta: int = 0  # telegram_mensajes.n_pregunta antes de esta decisión (A5)
    topes: Topes = field(default_factory=Topes)
    empresa: str = ""  # nombre corto de la empresa (U1), para el fin de viaje
    # En una continuación, la fecha del mensaje que se completó: un gasto sin fecha es de
    # ese día, no del día de la respuesta (las 10 p. m. y la respuesta a la 1 a. m.).
    fecha_gasto: date | None = None
    # Los clientes del directorio (solo hacen falta para un flete).
    clientes: Sequence[ClienteCandidato] = ()


# --------------------------------------------------------------------------- salidas


@dataclass(frozen=True)
class Opcion:
    """Un botón. `valor` es lo que se guarda en `respuestas[clave]`. `palabras` son lo que
    el conductor puede escribir en vez de tocarlo (número o destino del viaje, «hoy»,
    «mismo»…), para U3."""

    etiqueta: str
    valor: str
    sentido: str = SENTIDO_NEUTRO
    palabras: tuple[str, ...] = ()

    def a_dict(self) -> dict[str, Any]:
        return {
            "etiqueta": self.etiqueta,
            "valor": self.valor,
            "sentido": self.sentido,
            "palabras": list(self.palabras),
        }

    @classmethod
    def de_dict(cls, d: Mapping[str, Any]) -> Opcion:
        return cls(
            etiqueta=str(d["etiqueta"]),
            valor=str(d["valor"]),
            sentido=str(d.get("sentido") or SENTIDO_NEUTRO),
            palabras=tuple(d.get("palabras") or ()),
        )


@dataclass(frozen=True)
class Pregunta:
    """Una pregunta al conductor. `n` es el número de la pregunta dentro del mensaje (A5):
    va en el callback_data para que un toque viejo no conteste una pregunta nueva.
    `acepta_cifra`: una cifra escrita la contesta (U3). Una `falta_dato` sin botones y
    sin `acepta_cifra` se contesta con un mensaje nuevo (continuación)."""

    clase: str
    texto: str
    clave: str
    n: int
    opciones: tuple[Opcion, ...] = ()
    acepta_cifra: bool = False

    def a_dict(self) -> dict[str, Any]:
        """Para guardarla en `telegram_mensajes.pregunta` (JSON)."""
        return {
            "clase": self.clase,
            "texto": self.texto,
            "clave": self.clave,
            "n": self.n,
            "opciones": [o.a_dict() for o in self.opciones],
            "acepta_cifra": self.acepta_cifra,
        }

    @classmethod
    def de_dict(cls, d: Mapping[str, Any]) -> Pregunta:
        return cls(
            clase=str(d["clase"]),
            texto=str(d.get("texto") or ""),
            clave=str(d.get("clave") or ""),
            n=int(d.get("n") or 0),
            opciones=tuple(Opcion.de_dict(o) for o in d.get("opciones") or ()),
            acepta_cifra=bool(d.get("acepta_cifra")),
        )


@dataclass(frozen=True)
class GastoAAnotar:
    indice: int  # posición en lectura.gastos
    fecha: date
    concepto: str  # armado: «Combustible: ACPM – Puerto Boyacá» (≤200)
    valor: int
    categoria_leida: str
    concepto_leido: str  # el corto, para «Anotado: almuerzo $15.000» (U5)
    lugar: str | None = None
    valor_literal: str | None = None
    # La cifra salió del recibo (no la escribió ni la dijo él): «Del recibo: total …».
    del_recibo: bool = False


@dataclass(frozen=True)
class Anotar:
    viaje: ViajeCandidato
    gastos: tuple[GastoAAnotar, ...]
    # Índices que el conductor pidió no anotar (respondió «no» o «es el mismo»).
    descartados: tuple[int, ...] = ()
    resultado: str = RESULTADO_ANOTADO
    # Los gastos del mismo mensaje que quedaron fiados o los pagó otro: no se anotan, se
    # le pasan al dueño (el resto del mensaje sí se anota).
    fiados: tuple[GastoParaDecidir, ...] = ()

    @property
    def total(self) -> int:
        return sum(g.valor for g in self.gastos)


@dataclass(frozen=True)
class Preguntar:
    pregunta: Pregunta
    viaje: ViajeCandidato | None = None  # el viaje, si ya se sabe (telegram_mensajes.viaje_id)
    resultado: str = RESULTADO_PREGUNTA


@dataclass(frozen=True)
class Reenviar:
    motivo: str
    texto_conductor: str
    viaje: ViajeCandidato | None = None
    resultado: str = RESULTADO_REENVIADO
    detalle: str | None = None  # lo que completa el motivo para el dueño («#1, #2»)


@dataclass(frozen=True)
class Responder:
    """Nada que anotar. Si `consulta` viene, el procesador arma la respuesta (saldo, o la
    lista para corregir de U6); `texto` es la respuesta que se manda si no."""

    texto: str | None
    resultado: str = RESULTADO_RESPONDIDO
    motivo: str | None = None
    consulta: str | None = None


@dataclass(frozen=True)
class FinDeViaje:
    viaje: ViajeCandidato
    texto_conductor: str
    resultado: str = RESULTADO_RESPONDIDO
    motivo: str = MOTIVO_FIN_DE_VIAJE


@dataclass(frozen=True)
class LineaFlete:
    descripcion: str
    unidad: str
    cantidad: Decimal
    precio: Decimal
    valor: Decimal  # cantidad × precio redondeado a centavos (igual que Lactis)

    @property
    def txt(self) -> LineaFleteTxt:
        return LineaFleteTxt(self.descripcion, self.unidad, self.cantidad, self.precio, self.valor)


@dataclass(frozen=True)
class AnotarFlete:
    """El conductor tocó [Anotar] en el resumen: el flete va al viaje en curso. Para el
    queso de la casa (`queso_propio`) hay UNA línea en kilos y no hay cliente ni pago."""

    viaje: ViajeCandidato
    sentido: str  # ida | regreso
    lineas: tuple[LineaFlete, ...]
    cliente_id: uuid.UUID | None = None
    cliente_nombre: str | None = None
    ocasional: bool = False
    de_contado: bool = False
    queso_propio: bool = False
    tarifa_del_carro: bool = False
    resultado: str = RESULTADO_ANOTADO

    @property
    def total(self) -> Decimal:
        return sum((linea.valor for linea in self.lineas), Decimal("0"))


Decision = Anotar | Preguntar | Reenviar | Responder | FinDeViaje | AnotarFlete


# ------------------------------------------------------------------- lectura de entrada


def _fecha(valor: Any) -> date | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        # Una fecha que no se entiende se trata como si no la hubiera dicho: se usa la del
        # mensaje y el paso de fecha decide si hay que preguntar.
        return None


def _fiados(lec: LecturaParaDecidir) -> set[int]:
    """Los gastos que quedaron fiados o pagó otro. Si el modelo marcó la forma de pago de
    algún gasto, manda la de cada gasto («almuerzo 15 mil y el ACPM quedó fiado»: solo el
    ACPM); si no marcó ninguno, la del mensaje vale para todos."""
    if any(g.forma_pago not in ("", "no_dice") for g in lec.gastos):
        return {i for i, g in enumerate(lec.gastos) if g.forma_pago in FORMAS_QUE_SE_REENVIAN}
    if lec.forma_pago in FORMAS_QUE_SE_REENVIAN:
        return set(range(len(lec.gastos)))
    return set()


def _minus(valor: Any, por_defecto: str) -> str:
    texto = str(valor or "").strip().casefold()
    return texto or por_defecto


def _cantidad(valor: Any) -> Decimal | None:
    if valor is None or isinstance(valor, bool):
        return None
    try:
        cantidad = Decimal(str(valor))
    except (InvalidOperation, ValueError):
        return None
    return cantidad if cantidad.is_finite() else None


def _flete_desde(f: Any) -> FleteParaDecidir:
    if hasattr(f, "model_dump"):
        f = f.model_dump(mode="json")
    productos = []
    for p in f.get("productos") or ():
        if hasattr(p, "model_dump"):
            p = p.model_dump(mode="json")
        precio = p.get("precio_cop")
        productos.append(
            ProductoParaDecidir(
                descripcion=" ".join(str(p.get("descripcion") or "").split()),
                unidad=_minus(p.get("unidad"), "unidad"),
                cantidad=_cantidad(p.get("cantidad")),
                precio_cop=int(precio) if isinstance(precio, int) and not isinstance(precio, bool) else None,
            )
        )
    cliente = textos.recortar(" ".join(str(f.get("cliente") or "").split()), LARGO_CLIENTE) or None
    return FleteParaDecidir(
        cliente=cliente,
        queso_propio=bool(f.get("queso_propio")),
        sentido=_minus(f.get("sentido"), "no_dice"),
        pago=_minus(f.get("pago"), "no_dice"),
        productos=tuple(productos),
    )


def lectura_desde(lectura: Any) -> LecturaParaDecidir:
    """Convierte la `LecturaMensaje` de Pydantic, el dict guardado en
    `telegram_mensajes.lectura` o una `LecturaParaDecidir` en la forma que usa decidir()."""
    if isinstance(lectura, LecturaParaDecidir):
        return lectura
    if hasattr(lectura, "model_dump"):
        lectura = lectura.model_dump(mode="json")
    if not isinstance(lectura, Mapping):
        raise TypeError("lectura no reconocida")
    gastos = []
    for g in lectura.get("gastos") or ():
        if hasattr(g, "model_dump"):
            g = g.model_dump(mode="json")
        valor = g.get("valor_cop")
        categoria = _minus(g.get("categoria"), "otro")
        gastos.append(
            GastoParaDecidir(
                valor_cop=int(valor) if valor is not None else None,
                valor_literal=g.get("valor_literal"),
                categoria=categoria if categoria in CATEGORIAS_LEIDAS else "otro",
                concepto=" ".join(str(g.get("concepto") or "").split()),
                lugar=" ".join(str(g.get("lugar") or "").split()) or None,
                fecha=_fecha(g.get("fecha")),
                forma_pago=_minus(g.get("forma_pago"), "no_dice"),
            )
        )
    return LecturaParaDecidir(
        tipo=_minus(lectura.get("tipo"), TIPO_OTRO),
        gastos=tuple(gastos),
        fletes=tuple(_flete_desde(f) for f in lectura.get("fletes") or ()),
        forma_pago=_minus(lectura.get("forma_pago"), "no_dice"),
        falta=_minus(lectura.get("falta"), FALTA_NADA),
        completa_anterior=bool(lectura.get("completa_anterior")),
        nota=lectura.get("nota"),
    )


# ------------------------------------------------------------------------ ayudas puras


def _hex(viaje: ViajeCandidato) -> str:
    return viaje.id.hex


def _es_cifra(valor: str | None) -> bool:
    return bool(valor) and str(valor).isdigit()


def _norm(texto: str | None) -> str:
    """Minúsculas, sin tildes y sin signos: «Sí, ¡dale!» → «si dale»."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", texto or "") if unicodedata.category(c) != "Mn"
    )
    limpio = re.sub(r"[^\w#]+", " ", sin_tildes.casefold())
    return " ".join(limpio.split())


def _con_valores(ptxt: PreguntaTxt, valores: Sequence[tuple[str, str, tuple[str, ...]]]) -> list[Opcion]:
    """Pone a cada etiqueta de textos.py su valor, su sentido y sus palabras. Si el número
    no cuadra es un error de programación: mejor romper aquí que guardar una respuesta
    en el botón equivocado."""
    if len(ptxt.opciones) != len(valores):
        raise ValueError("las opciones del texto no cuadran con las de la decisión")
    return [Opcion(et, v, s, p) for et, (v, s, p) in zip(ptxt.opciones, valores, strict=True)]


def _otra_categoria(a: str | None, b: str | None) -> bool:
    """Las dos categorías se conocen, ninguna es «otro» y son distintas."""
    return bool(a) and bool(b) and "otro" not in (a, b) and a != b


_SI = (RESP_SI, SENTIDO_SI, ())
_NO = (RESP_NO, SENTIDO_NO, ())


# ---------------------------------------------------------------------------- decidir


class _Motor:
    """Lleva el estado de UNA llamada a decidir(): la lectura normalizada, las respuestas,
    el número de la próxima pregunta y lo que ya se resolvió de cada gasto."""

    def __init__(self, e: EntradaDecision) -> None:
        self.e = e
        self.lectura = lectura_desde(e.lectura)
        self.resp = {str(k): str(v) for k, v in (e.respuestas or {}).items()}
        self.n = e.n_pregunta + 1
        self.valores: dict[int, int] = {}  # valor ya verificado de cada gasto
        self.confirmado_foto: set[int] = set()  # dijo «Sí, anotar» a lo leído del recibo
        self.del_recibo: set[int] = set()  # la cifra que se anota salió del recibo
        self.descartados: dict[int, str] = {}  # gastos que pidió no anotar, con su motivo
        self.fiados: set[int] = set()  # gastos fiados o que pagó otro (van al dueño)

    # -- preguntas ---------------------------------------------------------------------
    def preguntar(
        self,
        clase: str,
        texto: str,
        clave: str,
        opciones: Sequence[Opcion] = (),
        acepta_cifra: bool = False,
        viaje: ViajeCandidato | None = None,
    ) -> Preguntar:
        return Preguntar(
            Pregunta(clase, texto, clave, self.n, tuple(opciones), acepta_cifra), viaje=viaje
        )

    def preguntar_txt(
        self,
        clase: str,
        ptxt: PreguntaTxt,
        clave: str,
        valores: Sequence[tuple[str, str, tuple[str, ...]]],
        acepta_cifra: bool = False,
        viaje: ViajeCandidato | None = None,
    ) -> Preguntar:
        return self.preguntar(clase, ptxt.texto, clave, _con_valores(ptxt, valores), acepta_cifra, viaje)

    def falta_valor(self, i: int, texto: str, viaje: ViajeCandidato | None = None) -> Preguntar:
        """Pregunta abierta por el valor de UN gasto: la contesta una cifra escrita (U3)
        o un mensaje nuevo que Claude junta con este (continuación)."""
        return self.preguntar(PREGUNTA_FALTA_DATO, texto, f"valor:{i}", acepta_cifra=True, viaje=viaje)

    def respuesta_valor(self, i: int) -> int | None:
        valor = self.resp.get(f"valor:{i}")
        return int(valor) if _es_cifra(valor) and 0 < int(valor) <= VALOR_MAXIMO else None

    # -- orden ---------------------------------------------------------------------------
    def decidir(self) -> Decision:
        lec = self.lectura
        paso = self.paso_tipo()
        if paso is not None:
            return paso
        self.fiados = _fiados(lec)
        # Solo se le pasa al dueño un gasto que quedó fiado. Sin ningún gasto (ni valor ni
        # concepto) no hay nada que anotar: «Tan confiado bajando» llegó marcado «fiado» y
        # el dueño recibió «anótelo en Lactis» de la nada. Sigue el camino de siempre
        # (paso_falta: «¿En qué gastó y cuánto?»).
        if self.fiados and len(self.fiados) == len(lec.gastos):
            return Reenviar(MOTIVO_FIADO_O_PAGO_OTRO, textos.fiado_o_pago_otro())
        paso = self.paso_reenviado()
        if paso is not None:
            return paso
        gastos = list(lec.gastos)
        paso = self.paso_falta(gastos)
        if paso is not None:
            return paso
        por_indice, paso = self.paso_foto_varios(gastos)
        if paso is not None:
            return paso
        if len(por_indice) > MAX_GASTOS:
            return Responder(
                textos.demasiados_gastos(MAX_GASTOS),
                resultado=RESULTADO_NO_ANOTADO,
                motivo=MOTIVO_DEMASIADOS_GASTOS,
            )
        paso = self.paso_montos(por_indice)
        if paso is not None:
            return paso
        paso = self.paso_voz(por_indice)
        if paso is not None:
            return paso
        viaje, paso = self.paso_viaje(por_indice)
        if paso is not None:
            return paso
        assert viaje is not None
        fechas, paso = self.paso_fechas(por_indice, viaje)
        if paso is not None:
            return paso
        paso = self.paso_tope(por_indice, viaje)
        if paso is not None:
            return paso
        paso = self.paso_duplicado(por_indice, fechas, viaje)
        if paso is not None:
            return paso
        return self.anotar(por_indice, fechas, viaje)

    # 1. tipo -----------------------------------------------------------------------------
    def paso_tipo(self) -> Decision | None:
        tipo = self.lectura.tipo
        if tipo == TIPO_GASTOS:
            return None
        if tipo in (TIPO_CONSULTA_SALDO, TIPO_OTRO) and any(g.valor_cop is not None for g in self.lectura.gastos):
            # «Pagué el peaje de 12.500, ¿cuánto me queda?»: el gasto no se bota. Al anotarlo
            # la confirmación ya trae lo que le queda (U5), así que también queda contestado.
            return None
        if tipo == TIPO_CONSULTA_SALDO:
            return Responder(None, consulta=CONSULTA_SALDO)
        if tipo == TIPO_ENTREGA:
            return Reenviar(MOTIVO_ENTREGA_DE_VIATICOS, textos.entrega_de_viaticos())
        if tipo == TIPO_DEVOLUCION:
            return Reenviar(MOTIVO_DEVOLUCION, textos.devolucion())
        if tipo == TIPO_CORRECCION:
            return Responder(textos.correccion(), consulta=CONSULTA_CORREGIR)
        if tipo == TIPO_FIN_DE_VIAJE:
            return self.paso_fin_de_viaje()
        if tipo == TIPO_FLETE:
            return self.paso_flete()
        return Responder(textos.sin_gasto(), resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_SIN_GASTO)

    # Fletes -------------------------------------------------------------------------------
    def paso_flete(self) -> Decision:
        """Un flete, UNA cosa a la vez. Primero lo que se contesta escribiendo (cantidad,
        precio, cliente: esas respuestas pasan otra vez por la lectura y arman un mensaje
        nuevo), después los botones (ida o regreso, cuál cliente, contado o crédito) y al
        final el resumen con [Anotar] [Corregir]. Nada se anota sin [Anotar]."""
        fletes = [f for f in self.lectura.fletes if f.productos]
        if not fletes:
            return self.preguntar(PREGUNTA_FALTA_DATO, textos.flete_que_lleva(), "flete:que")
        if len(fletes) > 1:
            return Responder(
                textos.flete_uno_por_mensaje(), resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_VARIOS_FLETES
            )
        f = fletes[0]
        if len(f.productos) > MAX_PRODUCTOS_FLETE:
            return Responder(
                textos.flete_demasiados_productos(MAX_PRODUCTOS_FLETE),
                resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_SIN_GASTO,
            )
        viaje, paso = self.paso_viaje_flete()
        if paso is not None:
            return paso
        assert viaje is not None

        # Lo que se contesta escribiendo: cliente, cantidades y precios.
        if not f.queso_propio and not f.cliente:
            return self.preguntar(PREGUNTA_FALTA_DATO, textos.flete_pregunta_cliente(), "flete:cliente", viaje=viaje)
        if f.queso_propio and (len(f.productos) != 1 or f.productos[0].unidad != "kg"):
            return self.preguntar(PREGUNTA_FALTA_DATO, textos.flete_queso_en_kilos(), "flete:queso", viaje=viaje)
        lineas: list[LineaFlete] = []
        tarifa_del_carro = False
        for j, p in enumerate(f.productos):
            # Lactis pide al menos 2 letras y guarda la cantidad con 2 decimales: el valor
            # de cada renglón se calcula con la cantidad ya redondeada, como allá.
            descripcion = textos.recortar(p.descripcion, 120) if len(p.descripcion) >= 2 else "carga"
            cantidad = Decimal("1") if p.unidad == "fijo" else p.cantidad
            if cantidad is not None and 0 < cantidad <= MAXIMO_CANTIDAD_FLETE:
                cantidad = cantidad.quantize(CENTAVOS)
            if cantidad is None or cantidad <= 0 or cantidad > MAXIMO_CANTIDAD_FLETE:
                return self.preguntar(
                    PREGUNTA_FALTA_DATO, textos.flete_pregunta_cantidad(descripcion, p.unidad),
                    f"cantidad:{j}", viaje=viaje,
                )
            precio = self.precio_flete(j, p)
            if precio is None and f.queso_propio and viaje.tarifa_kilo and viaje.tarifa_kilo > 0:
                precio, tarifa_del_carro = Decimal(viaje.tarifa_kilo), True
            if precio is None:
                texto = (
                    textos.flete_pregunta_tarifa_queso() if f.queso_propio
                    else textos.flete_pregunta_precio(descripcion, p.unidad)
                )
                return self.preguntar(
                    PREGUNTA_FALTA_DATO, texto, f"precio:{j}", acepta_cifra=True, viaje=viaje
                )
            valor = (cantidad * precio).quantize(CENTAVOS)
            lineas.append(LineaFlete(descripcion, p.unidad, cantidad, precio, valor))
        # Los topes de Lactis: un [Anotar] que el servidor siempre rechaza es un defecto.
        total = sum((x.valor for x in lineas), Decimal("0"))
        una_en_kilos = len(lineas) == 1 and lineas[0].unidad == "kg"
        if (
            total > MAXIMO_PLATA_FLETE
            or any(x.valor > MAXIMO_PLATA_FLETE for x in lineas)
            or (una_en_kilos and lineas[0].precio > MAXIMO_TARIFA_KILO)
        ):
            return self.preguntar(PREGUNTA_FALTA_DATO, textos.flete_cifra_muy_grande(), "flete:grande", viaje=viaje)

        # Botones.
        sentido = f.sentido if f.sentido in (RESP_IDA, RESP_REGRESO) else self.resp.get("sentido")
        if sentido not in (RESP_IDA, RESP_REGRESO):
            return self.preguntar_txt(
                PREGUNTA_FLETE_SENTIDO, textos.pregunta_sentido_flete(), "sentido",
                [(RESP_IDA, SENTIDO_NEUTRO, ("ida",)), (RESP_REGRESO, SENTIDO_NEUTRO, ("regreso", "vuelta"))],
                viaje=viaje,
            )
        cliente: ClienteCandidato | None = None
        de_contado = False
        if not f.queso_propio:
            assert f.cliente is not None
            cliente, paso = self.paso_cliente_flete(f.cliente, viaje)
            if paso is not None:
                return paso
            nombre = cliente.nombre if cliente is not None else f.cliente
            # Lo que dice el mensaje gana (una corrección «no, ya pagó» cambia el botón).
            pago = f.pago if f.pago in (RESP_CONTADO, RESP_CREDITO) else self.resp.get("pago")
            if pago not in (RESP_CONTADO, RESP_CREDITO):
                return self.preguntar_txt(
                    PREGUNTA_FLETE_PAGO, textos.pregunta_pago_flete(nombre), "pago",
                    [(RESP_CONTADO, SENTIDO_NEUTRO, ("contado", "ya pago", "pagado")),
                     (RESP_CREDITO, SENTIDO_NEUTRO, ("credito", "queda debiendo", "debe", "fiado"))],
                    viaje=viaje,
                )
            if pago == RESP_CREDITO and cliente is None:
                # A crédito solo un cliente del directorio (regla de Lactis).
                ocasional = self.resp.get("ocasional")
                if ocasional == RESP_NO:
                    return Responder(textos.no_lo_anote(), resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_RESPONDIO_NO)
                if ocasional != RESP_CONTADO:
                    return self.preguntar_txt(
                        PREGUNTA_FLETE_PAGO, textos.pregunta_ocasional_a_credito(f.cliente), "ocasional",
                        [(RESP_CONTADO, SENTIDO_SI, ("contado",)), _NO], viaje=viaje,
                    )
                pago = RESP_CONTADO
            de_contado = pago == RESP_CONTADO

        decision = AnotarFlete(
            viaje=viaje, sentido=sentido, lineas=tuple(lineas),
            cliente_id=cliente.id if cliente is not None else None,
            cliente_nombre=(cliente.nombre if cliente is not None else f.cliente) if not f.queso_propio else None,
            ocasional=not f.queso_propio and cliente is None,
            de_contado=de_contado, queso_propio=f.queso_propio, tarifa_del_carro=tarifa_del_carro,
        )
        # [Anotar] vale para EXACTAMENTE lo que vio: su huella va en el valor del botón.
        # Si algo cambió antes del toque (la tarifa del carro, el viaje, el directorio), se
        # le muestra el resumen otra vez en vez de anotar otra cosa.
        huella = huella_flete(decision)
        confirmar = self.resp.get("flete") or ""
        if confirmar == f"{RESP_ANOTAR}:{huella}":
            return decision
        if confirmar == RESP_CORREGIR:
            return self.preguntar(PREGUNTA_FALTA_DATO, textos.flete_corregir(), "flete:corregir", viaje=viaje)
        if confirmar == RESP_NO:
            return Responder(textos.no_lo_anote(), resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_RESPONDIO_NO)
        ptxt = textos.resumen_flete(
            viaje.numero, viaje.destino, sentido, decision.cliente_nombre, [x.txt for x in lineas],
            decision.total, de_contado=de_contado, ocasional=decision.ocasional,
            queso_propio=f.queso_propio, tarifa_del_carro=tarifa_del_carro,
            cambio=confirmar.startswith(f"{RESP_ANOTAR}:"),
        )
        return self.preguntar_txt(
            PREGUNTA_CONFIRMAR_FLETE, ptxt, "flete",
            [(f"{RESP_ANOTAR}:{huella}", SENTIDO_SI, ("anotar", "anotelo")),
             (RESP_CORREGIR, SENTIDO_NEUTRO, ("corregir", "cambiar")),
             _NO],
            viaje=viaje,
        )

    def precio_flete(self, j: int, p: ProductoParaDecidir) -> Decimal | None:
        """El precio que dijo en la respuesta a «¿A cómo va?» (gana) o el leído."""
        respondido = self.resp.get(f"precio:{j}")
        if _es_cifra(respondido) and 0 < int(respondido) <= VALOR_MAXIMO:
            return Decimal(int(respondido))
        if p.precio_cop is not None and 0 < p.precio_cop <= VALOR_MAXIMO:
            return Decimal(p.precio_cop)
        return None

    def paso_viaje_flete(self) -> tuple[ViajeCandidato | None, Decision | None]:
        """Un flete solo va en un viaje EN CURSO (Lactis no deja tocar los fletes de un
        viaje cerrado). No se guarda para después como un gasto sin viaje."""
        en_curso = self.en_curso()
        if self.resp.get("viaje") in (RESP_NO, RESP_NINGUNO):
            return None, Responder(
                textos.flete_no_es_de_sus_viajes() if en_curso else textos.flete_sin_viaje(),
                resultado=RESULTADO_NO_ANOTADO,
                motivo=MOTIVO_NO_ES_DE_SUS_VIAJES if en_curso else MOTIVO_FLETE_SIN_VIAJE,
            )
        elegido = self.viaje_respondido()
        if elegido is not None:
            if elegido.estado != ESTADO_VIAJE_EN_CURSO:
                return None, Responder(
                    textos.flete_viaje_cerrado(elegido.numero), resultado=RESULTADO_NO_ANOTADO,
                    motivo=MOTIVO_FLETE_VIAJE_CERRADO,
                )
            return elegido, None
        if len(en_curso) >= 2:
            return None, self.pregunta_elegir_viaje(en_curso)
        if len(en_curso) == 1:
            return en_curso[0], None
        return None, Responder(
            textos.flete_sin_viaje(), resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_FLETE_SIN_VIAJE
        )

    def paso_cliente_flete(
        self, nombre: str, viaje: ViajeCandidato
    ) -> tuple[ClienteCandidato | None, Decision | None]:
        """El cliente del directorio que dijo. Igualito gana; si no, el que empieza igual
        («Don Pedro» ~ «Pedro Pérez»). Uno solo: ese (el resumen lo muestra y se puede
        corregir). Varios: que escoja. Ninguno: va con el nombre que dijo (ocasional)."""
        respondido = self.resp.get("cliente")
        if respondido == RESP_OCASIONAL:
            return None, None
        elegido = next((c for c in self.e.clientes if c.id.hex == respondido), None)
        if elegido is not None:
            return elegido, None
        clave = clave_conductor(nombre)
        iguales = [c for c in self.e.clientes if clave_conductor(c.nombre) == clave]
        if len(iguales) == 1:
            return iguales[0], None
        # Un nombre que solo se parece («Don Pedro» ~ «Pedro Ramírez») se pregunta aunque
        # sea uno solo: a crédito, el flete quedaría en la cartera de otro.
        parecidos = iguales or [c for c in self.e.clientes if coincide_flexible(nombre, c.nombre)]
        if not parecidos:
            return None, None
        parecidos = sorted(parecidos, key=lambda c: clave_conductor(c.nombre))
        mostrados = parecidos[:MAX_BOTONES_CLIENTE]
        ptxt = textos.pregunta_cliente_flete(
            nombre, [c.nombre for c in mostrados], len(parecidos) > MAX_BOTONES_CLIENTE
        )
        valores = [(c.id.hex, SENTIDO_NEUTRO, ()) for c in mostrados]
        valores.append((RESP_OCASIONAL, SENTIDO_NEUTRO, ()))
        return None, self.preguntar_txt(PREGUNTA_FLETE_CLIENTE, ptxt, "cliente", valores, viaje=viaje)

    def paso_fin_de_viaje(self) -> Decision:
        """U9: solo un viaje EN CURSO se puede cerrar; si hay varios, se pregunta cuál."""
        en_curso = self.en_curso()
        elegido = self.viaje_respondido()
        if elegido is not None and elegido.estado == ESTADO_VIAJE_EN_CURSO:
            viaje = elegido
        elif self.resp.get("viaje") in (RESP_NO, RESP_NINGUNO) or not en_curso:
            return Responder(textos.fin_de_viaje_sin_viaje(), motivo=MOTIVO_FIN_DE_VIAJE)
        elif len(en_curso) == 1:
            viaje = en_curso[0]
        else:
            return self.pregunta_elegir_viaje(en_curso)
        return FinDeViaje(viaje, textos.fin_de_viaje_conductor(viaje.numero, viaje.resumen, self.e.empresa))

    # 3. reenviado (A14) --------------------------------------------------------------------
    def paso_reenviado(self) -> Decision | None:
        if not self.e.fuente.reenviado:
            return None
        r = self.resp.get("reenviado")
        if r == RESP_SI:
            return None
        if r == RESP_NO:
            return Responder(textos.no_lo_anote(), resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_REENVIADO_AJENO)
        return self.preguntar_txt(PREGUNTA_REENVIADO, textos.pregunta_reenviado(), "reenviado", [_SI, _NO])

    # 4. falta_dato ------------------------------------------------------------------------
    def paso_falta(self, gastos: list[GastoParaDecidir]) -> Decision | None:
        """Sin un dato no se sigue. Las preguntas cuya respuesta es una cifra llevan la
        clave «valor:i»; las demás se contestan con un mensaje nuevo (continuación)."""
        lec = self.lectura
        if not gastos:
            return self.preguntar(PREGUNTA_FALTA_DATO, textos.pregunta_falta_gasto(), "gasto")
        if lec.falta == FALTA_VARIOS:
            return self.preguntar(PREGUNTA_FALTA_DATO, textos.pregunta_valores_confusos(), "varios")
        propios = [i for i in range(len(gastos)) if i not in self.fiados]
        sin_concepto = [i for i in propios if not gastos[i].concepto]
        if not sin_concepto and lec.falta == FALTA_QUE_FUE:
            # Si el modelo dice que falta en qué fue, se le cree aunque haya escrito algo:
            # preguntar cuesta un toque y anotar mal cuesta plata. Con varios gastos que
            # tienen nombre no se sabe de cuál habla: se pregunta sin nombrar una cifra.
            if len(propios) > 1:
                return self.preguntar(PREGUNTA_FALTA_DATO, textos.pregunta_falta_gasto(), "que_fue")
            sin_concepto = propios[:1]
        if sin_concepto:
            i = sin_concepto[0]
            g = gastos[i]
            valor = g.valor_cop if g.valor_cop is not None else self.respuesta_valor(i)
            texto = textos.pregunta_falta_que_fue(valor) if valor else textos.pregunta_falta_gasto()
            return self.preguntar(PREGUNTA_FALTA_DATO, texto, "que_fue")
        for i in propios:
            g = gastos[i]
            # Con «ilegible» ningún valor del recibo es confiable: se pide cada uno.
            sin_valor = g.valor_cop is None or lec.falta == FALTA_ILEGIBLE
            if sin_valor and self.respuesta_valor(i) is None:
                if lec.falta == FALTA_ILEGIBLE:
                    if len(propios) == 1:
                        return self.falta_valor(i, textos.pregunta_ilegible())
                    # Con varios gastos una cifra suelta no dice de cuál es.
                    return self.preguntar(PREGUNTA_FALTA_DATO, textos.pregunta_ilegible(), "ilegible")
                return self.falta_valor(i, textos.pregunta_falta_valor(g.concepto))
        return None

    # 5. foto con varios valores (A3) ---------------------------------------------------------
    def paso_foto_varios(
        self, gastos: list[GastoParaDecidir]
    ) -> tuple[dict[int, GastoParaDecidir], Decision | None]:
        """Una foto es UN gasto (A3): si el modelo vio varios valores EN LA FOTO, se pregunta
        cuál es el total. Con la respuesta queda un solo gasto con ese valor, ya confirmado.

        - Los gastos cuyo valor está completo en lo escrito (este mensaje o el anterior) no
          son valores de la foto: siempre siguen («180 mil y aparte peaje 12.500» como
          continuación de una foto; «almuerzo 15 mil y peaje» + la foto del peaje).
        - Si los valores de la foto son de gastos de distinta categoría (un peaje y un
          almuerzo), pueden ser recibos distintos: la pregunta trae [Son recibos distintos]."""
        por_indice = {k: g for k, g in enumerate(gastos) if k not in self.fiados}
        if not (self.e.fuente.tiene_imagen and len(por_indice) > 1):
            return por_indice, None
        tramos: list[Any] = []
        for texto in self.e.fuente.textos_escritos():
            tramos.extend(montos.montos_en_texto(texto))
        par = montos.emparejar([(g.valor_cop, g.valor_literal) for g in gastos], tramos)
        escritos = {
            k for k, t in enumerate(par.tramos)
            if t is not None and t.valor is not None and k not in par.confusos
        }
        de_foto = [k for k in por_indice if k not in escritos]
        # Un valor escrito de la MISMA clase que uno de la foto puede ser el pie del mismo
        # recibo («almuerzo 15 mil» y la foto con subtotal $13.000): entra en la pregunta.
        clases = {gastos[k].categoria for k in de_foto}
        grupo = sorted(de_foto + [
            k for k in escritos
            if k in por_indice and (not gastos[k].categoria or gastos[k].categoria in clases)
        ])
        if not de_foto or len(grupo) <= 1:
            return por_indice, None
        de_foto = grupo
        quedan = {k: g for k, g in por_indice.items() if k not in grupo}

        total = self.resp.get("total")
        if total == RESP_VARIOS:
            return por_indice, None
        if _es_cifra(total) and 0 < int(total) <= VALOR_MAXIMO:
            valor = int(total)
            i = next((k for k in de_foto if gastos[k].valor_cop == valor), de_foto[0])
            self.valores[i] = valor
            if gastos[i].valor_cop == valor:
                self.del_recibo.add(i)
            quedan[i] = por_indice[i]
            return dict(sorted(quedan.items())), None
        if total == RESP_NINGUNO:
            # Ninguno de los valores que vi es el total: que lo escriba.
            i = de_foto[0]
            valor = self.respuesta_valor(i)
            if valor is None:
                return {}, self.falta_valor(i, textos.pregunta_ilegible())
            self.valores[i] = valor
            quedan[i] = por_indice[i]
            return dict(sorted(quedan.items())), None
        vistos: list[int] = []
        for k in de_foto:
            v = gastos[k].valor_cop
            if v is not None and 0 < v <= VALOR_MAXIMO and v not in vistos:
                vistos.append(v)
        vistos = vistos[:MAX_BOTONES_VALOR]
        categorias = {gastos[k].categoria for k in de_foto if gastos[k].categoria}
        distintos = len(categorias) > 1
        ptxt = textos.pregunta_valor_cual(vistos, MAX_BOTONES_VALOR, distintos)
        valores = [(str(v), SENTIDO_NEUTRO, ()) for v in vistos]
        if distintos:
            valores.append((RESP_VARIOS, SENTIDO_NEUTRO, ("distintos",)))
        valores.append((RESP_NINGUNO, SENTIDO_NO, ()))
        return {}, self.preguntar_txt(PREGUNTA_VALOR_CUAL, ptxt, "total", valores, acepta_cifra=True)

    # 7. montos (A2, A3, U11) -----------------------------------------------------------------
    def paso_montos(self, gastos: dict[int, GastoParaDecidir]) -> Decision | None:
        """T4 con A2: cada valor tiene que salir de un tramo completo de lo escrito, y cada
        tramo respalda a lo sumo un gasto de todo el mensaje (`montos.emparejar`). Si el
        valor no está escrito y hay foto, manda el recibo (A3). Lo que el conductor ya
        contestó con una cifra vale sin más."""
        tramos: list[Any] = []
        for texto in self.e.fuente.textos_escritos():
            tramos.extend(montos.montos_en_texto(texto))

        por_emparejar: list[int] = []
        for i, g in gastos.items():
            if i in self.valores:
                continue
            escrito = self.respuesta_valor(i)
            if escrito is not None:
                self.valores[i] = escrito
                continue
            if g.valor_cop is None:  # el modelo dijo «nada» pero no trajo valor
                return self.falta_valor(i, textos.pregunta_falta_valor(g.concepto))
            por_emparejar.append(i)

        par = montos.emparejar([(gastos[i].valor_cop, gastos[i].valor_literal) for i in por_emparejar], tramos)
        # Lo que no respaldó a ningún gasto: el pie de una foto que dice otra cifra.
        libres = list(tramos)
        for tomado in par.tramos:
            if tomado is not None:
                libres.remove(tomado)

        for k, i in enumerate(por_emparejar):
            g = gastos[i]
            tramo = par.tramos[k]
            if k in par.confusos:
                # Dos gastos piden la misma cifra escrita una sola vez: «almuerzo y cena
                # 15 mil». No se sabe cuánto fue cada uno.
                return self.preguntar(PREGUNTA_FALTA_DATO, textos.pregunta_valores_confusos(), "varios")
            if tramo is not None:
                if tramo.valor < 1000:
                    # «almuerzo 15», lo haya dejado el modelo en 15 o pasado a 15000 (U11).
                    paso = self._confirmar_mil(i, g, tramo.valor)
                    if paso is not None:
                        return paso
                    continue
                if tramo.valor > VALOR_MAXIMO:
                    return self.falta_valor(i, textos.pregunta_valor_en_numeros(g.concepto))
                self.valores[i] = tramo.valor
            elif self.e.fuente.tiene_imagen:
                paso = self._valor_de_foto(i, g, libres)
                if paso is not None:
                    return paso
            else:
                return self.falta_valor(i, textos.pregunta_valor_en_numeros(g.concepto))
        return None

    def _confirmar_mil(self, i: int, g: GastoParaDecidir, base: int) -> Decision | None:
        """U11: «almuerzo 32» → «¿Almuerzo $32.000?» [Sí] [No, era otro valor]. Con «No»
        se le pide la cifra con los ceros; también vale que la escriba de una vez."""
        mil = self.resp.get(f"mil:{i}")
        if mil == RESP_SI:
            self.valores[i] = base * 1000
            return None
        if _es_cifra(mil) and 1000 <= int(mil) <= VALOR_MAXIMO:
            self.valores[i] = int(mil)
            return None
        if mil == RESP_NO:
            return self.falta_valor(i, textos.escriba_valor_con_ceros())
        return self.preguntar_txt(
            PREGUNTA_CONFIRMAR_MIL,
            textos.pregunta_confirmar_mil(g.concepto, base),
            f"mil:{i}",
            [_SI, _NO],
            acepta_cifra=True,
        )

    def _valor_de_foto(self, i: int, g: GastoParaDecidir, libres: list[Any]) -> Decision | None:
        """El valor salió del recibo y no de lo escrito (§2.2 regla 3 y A3). `libres` son
        los tramos escritos que no respaldaron a ningún gasto (el pie de la foto)."""
        v = int(g.valor_cop or 0)
        if g.valor_literal is None or montos.monto_de_recibo(g.valor_literal) != v or not 0 < v <= VALOR_MAXIMO:
            # El literal no da la cifra que dijo el modelo: el recibo no se leyó bien.
            return self.falta_valor(i, textos.pregunta_ilegible())
        if v < 1000:
            return self._confirmar_mil(i, g, v)

        cual = self.resp.get(f"cual:{i}")
        if _es_cifra(cual) and 0 < int(cual) <= VALOR_MAXIMO:
            self.valores[i] = int(cual)
            if int(cual) == v:
                self.del_recibo.add(i)
            return None
        if cual == RESP_NINGUNO:
            return self.falta_valor(i, textos.pregunta_valor_en_numeros(g.concepto))
        # Las cifras menores que mil del pie («2 personas») no son un valor que ofrecer.
        escritos = [t.valor for t in libres if t.valor is not None and 1000 <= t.valor <= VALOR_MAXIMO]
        if escritos:
            # El pie de la foto trae otra cifra: él escoge (§2.2 regla 3).
            ptxt = textos.pregunta_valor_recibo_o_texto(v, escritos[0])
            valores = [(str(v), SENTIDO_NEUTRO, ()), (str(escritos[0]), SENTIDO_NEUTRO, ()), (RESP_NINGUNO, SENTIDO_NO, ())]
            return self.preguntar_txt(PREGUNTA_VALOR_CUAL, ptxt, f"cual:{i}", valores, acepta_cifra=True)
        if v > self.e.topes.foto:
            foto = self.resp.get(f"foto:{i}")
            if foto == RESP_NO:
                return self.falta_valor(i, textos.pregunta_valor_en_numeros(g.concepto))
            if foto != RESP_SI:
                return self.preguntar_txt(
                    PREGUNTA_CONFIRMAR_FOTO, textos.pregunta_confirmar_foto(v), f"foto:{i}", [_SI, _NO]
                )
            self.confirmado_foto.add(i)
        self.valores[i] = v
        self.del_recibo.add(i)
        return None

    # 8. voz (U14) ---------------------------------------------------------------------------
    def paso_voz(self, gastos: dict[int, GastoParaDecidir]) -> Decision | None:
        """Una nota larga o con varias cifras se confirma antes de anotar; con una sola
        cifra clara se anota directo."""
        fuente = self.e.fuente
        if fuente.clase != CLASE_VOZ:
            return None
        # Cuentan también los tramos que no se pudieron leer: son cifras que se oyeron.
        tramos = montos.montos_en_texto(fuente.transcripcion)
        if len(tramos) <= 1 and len(fuente.transcripcion) <= MAX_CARACTERES_VOZ:
            return None
        r = self.resp.get("voz")
        if r == RESP_SI:
            return None
        if r == RESP_NO:
            return Responder(textos.escribalo_entonces(), resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_RESPONDIO_NO)
        lista = [GastoTxt(g.concepto, self.valores[i], self.fecha_leida(g), g.lugar) for i, g in gastos.items()]
        return self.preguntar_txt(
            PREGUNTA_CONFIRMAR_VOZ, textos.pregunta_confirmar_voz(lista, self.e.fecha_mensaje), "voz", [_SI, _NO]
        )

    # 9. viaje (§2.3, A13) ---------------------------------------------------------------------
    def en_curso(self) -> list[ViajeCandidato]:
        return sorted(
            (v for v in self.e.candidatos if v.estado == ESTADO_VIAJE_EN_CURSO),
            key=lambda v: (v.fecha_salida, v.numero),
        )

    def viaje_respondido(self) -> ViajeCandidato | None:
        r = self.resp.get("viaje")
        return next((v for v in self.e.candidatos if _hex(v) == r), None)

    @staticmethod
    def palabras_viaje(v: ViajeCandidato) -> tuple[str, ...]:
        return (str(v.numero), _norm(v.destino))

    def pregunta_elegir_viaje(self, en_curso: list[ViajeCandidato]) -> Preguntar:
        # Botones para los 4 que salieron más recientemente, en orden de salida; el texto
        # dice cuántos hay en total.
        mostrados = en_curso[-MAX_BOTONES_VIAJE:]
        resto = en_curso[:-MAX_BOTONES_VIAJE]
        ptxt = textos.pregunta_elegir_viaje(
            [v.txt for v in mostrados + resto], self.e.fecha_mensaje, MAX_BOTONES_VIAJE
        )
        valores = [(_hex(v), SENTIDO_NEUTRO, self.palabras_viaje(v)) for v in mostrados]
        valores.append((RESP_NINGUNO, SENTIDO_NO, ()))
        return self.preguntar_txt(PREGUNTA_ELEGIR_VIAJE, ptxt, "viaje", valores)

    def paso_viaje(self, gastos: dict[int, GastoParaDecidir]) -> tuple[ViajeCandidato | None, Decision | None]:
        if self.resp.get("viaje") in (RESP_NO, RESP_NINGUNO):
            en_curso = self.en_curso()
            if en_curso:
                # Tiene viaje(s) en curso y dijo que no es de ese(os): decirle «no tiene un
                # viaje en curso» sería falso, y al dueño también.
                return None, Reenviar(
                    MOTIVO_NO_ES_DE_SUS_VIAJES,
                    textos.no_es_de_sus_viajes(len(en_curso)),
                    detalle=", ".join(f"#{v.numero}" for v in en_curso),
                )
            return None, Reenviar(MOTIVO_SIN_VIAJE, textos.sin_viaje())
        elegido = self.viaje_respondido()
        if elegido is not None:
            if elegido.estado == ESTADO_VIAJE_ANULADO:
                return None, Reenviar(MOTIVO_VIAJE_ANULADO, textos.viaje_anulado(elegido.numero), viaje=elegido)
            # A1: un viaje finalizado sí recibe viáticos.
            return elegido, None
        # Sin respuesta (o el viaje que escogió ya no es suyo): se escoge de nuevo.

        en_curso = self.en_curso()
        if len(en_curso) >= 2:
            return None, self.pregunta_elegir_viaje(en_curso)
        if len(en_curso) == 1:
            # Un solo viaje en curso: es ese, sin preguntar, aunque haya salido hace días
            # (un viaje largo sigue abierto). Si el gasto era de otro viaje, el dueño lo ve
            # en su aviso y lo deshace; las fechas raras igual se preguntan en paso_fechas.
            return en_curso[0], None

        # 0 en curso: ¿terminó uno hace poco?
        limite = self.e.fecha_mensaje - timedelta(days=DIAS_FINALIZADO_RECIENTE)
        recientes = [
            v
            for v in self.e.candidatos
            if v.estado == ESTADO_VIAJE_FINALIZADO and v.terminado_el is not None and v.terminado_el >= limite
        ]
        if len(recientes) == 1:
            v = recientes[0]
            assert v.terminado_el is not None
            ptxt = textos.pregunta_viaje_reciente(v.numero, v.destino, v.terminado_el, self.e.fecha_mensaje)
            valores = [(_hex(v), SENTIDO_SI, self.palabras_viaje(v)), _NO]
            return None, self.preguntar_txt(PREGUNTA_VIAJE_RECIENTE, ptxt, "viaje", valores)
        return None, Reenviar(MOTIVO_SIN_VIAJE, textos.sin_viaje())

    # 10. fecha ----------------------------------------------------------------------------------
    def fecha_leida(self, g: GastoParaDecidir) -> date:
        return g.fecha or self.e.fecha_gasto or self.e.fecha_mensaje

    def paso_fechas(
        self, gastos: dict[int, GastoParaDecidir], viaje: ViajeCandidato
    ) -> tuple[dict[int, date], Decision | None]:
        """La fecha es la leída o la del MENSAJE (nunca la del proceso). Se pregunta si es
        futura, de antes de la salida (con un día de gracia) o de hace más de una semana."""
        hoy = self.e.fecha_mensaje
        fechas: dict[int, date] = {}
        # Un viaje que ya regresó: lo que se gastó en él no puede ser de después.
        regreso = viaje.fecha_regreso if viaje.estado == ESTADO_VIAJE_FINALIZADO else None
        for i, g in gastos.items():
            f = self.fecha_leida(g)
            if g.fecha is None and regreso is not None and f > regreso:
                # No dijo la fecha y lo manda después del regreso (A1: «se me olvidó
                # mandarlo»): el último día del viaje. La confirmación muestra la fecha.
                f = regreso
            r = self.resp.get(f"fecha:{i}")
            if r == RESP_NO:
                self.descartados[i] = MOTIVO_RESPONDIO_NO
                continue
            if r == RESP_HOY:
                fechas[i] = hoy
                continue
            elegida = _fecha(r)
            if elegida is not None and elegida <= hoy:
                # Una fecha futura nunca se acepta: Lactis la rechaza (es plata que ya se movió).
                fechas[i] = elegida
                continue
            rara = (
                f > hoy
                or f < viaje.fecha_salida - timedelta(days=1)
                or f < hoy - timedelta(days=DIAS_FECHA_VIEJA)
                or (regreso is not None and f > regreso)
            )
            if not rara:
                fechas[i] = f
                continue
            ptxt = textos.pregunta_fecha(g.concepto, f, hoy, viaje.fecha_salida, DIAS_FECHA_VIEJA, regreso)
            valores = [(RESP_HOY, SENTIDO_NEUTRO, ("hoy",)), (RESP_NO, SENTIDO_NO, ())]
            if regreso is not None and f > regreso:
                valores.insert(0, (regreso.isoformat(), SENTIDO_NEUTRO, ()))
            elif f == hoy:
                # La fecha leída ES la del mensaje (llegó antes de que se creara el viaje):
                # un botón con ella repetiría el de «la del mensaje». Se ofrece la salida,
                # solo si ya pasó (textos.pregunta_fecha hace lo mismo con los botones).
                if viaje.fecha_salida <= hoy:
                    valores.insert(0, (viaje.fecha_salida.isoformat(), SENTIDO_NEUTRO, ()))
            elif f < hoy:  # el botón de esa fecha solo existe si no es futura
                valores.insert(0, (f.isoformat(), SENTIDO_NEUTRO, ()))
            return fechas, self.preguntar_txt(PREGUNTA_FECHA, ptxt, f"fecha:{i}", valores, viaje=viaje)
        return fechas, None

    # 11. tope -----------------------------------------------------------------------------------
    def paso_tope(self, gastos: dict[int, GastoParaDecidir], viaje: ViajeCandidato) -> Decision | None:
        for i, g in gastos.items():
            if i in self.descartados or i in self.confirmado_foto:
                # Si ya dijo «Sí, anotar» a lo que leí del recibo, no se le pregunta dos veces.
                continue
            v = self.valores[i]
            if v <= self.e.topes.preguntar:
                continue
            r = self.resp.get(f"alto:{i}")
            if r == RESP_SI:
                continue
            if r == RESP_NO:
                self.descartados[i] = MOTIVO_RESPONDIO_NO
                continue
            return self.preguntar_txt(
                PREGUNTA_VALOR_ALTO, textos.pregunta_valor_alto(g.concepto, v), f"alto:{i}", [_SI, _NO], viaje=viaje
            )
        return None

    # 12. duplicado (U10) -------------------------------------------------------------------------
    def paso_duplicado(
        self, gastos: dict[int, GastoParaDecidir], fechas: dict[int, date], viaje: ViajeCandidato
    ) -> Decision | None:
        """Mismo valor y misma fecha en el mismo viaje, de cualquier origen: atrapa la
        misma foto mandada dos veces y el gasto que ya se anotó en Lactis.

        Si los dos tienen categoría leída y es distinta (un desayuno y un parqueadero de
        $8.000), no es el mismo gasto y no se pregunta. «Eso ya lo anoté» solo se dice si
        de verdad parece el mismo (misma categoría y mismo concepto); si el nombre es otro
        («cena» contra «almuerzo»), se pregunta sin afirmarlo."""
        vigentes = [x for x in self.e.gastos_vigentes if x.viaje_id == viaje.id]
        for i, g in gastos.items():
            if i in self.descartados:
                continue
            v, f = self.valores[i], fechas[i]
            igual = next(
                (
                    x for x in vigentes
                    if x.valor == v and x.fecha == f and not _otra_categoria(x.categoria, g.categoria)
                ),
                None,
            )
            if igual is None:
                continue
            r = self.resp.get(f"dup:{i}")
            if r == RESP_OTRO:
                continue
            if r == RESP_MISMO:
                self.descartados[i] = MOTIVO_ERA_EL_MISMO
                continue
            # La hora del mensaje viene de Telegram en segundos enteros: el segundo envío
            # del mismo segundo parece llegar un poco ANTES de que se anotara el primero.
            segundos = (self.e.momento_mensaje - igual.creado_en).total_seconds()
            minutos = 0 if -60 < segundos < 0 else int(segundos // 60)
            mismo_concepto = bool(_norm(g.concepto)) and _norm(g.concepto) in _norm(igual.concepto)
            if (
                igual.vinculo_id == self.e.vinculo_id
                and 0 <= minutos < MINUTOS_MISMO_ENVIO
                and igual.categoria == g.categoria
                and mismo_concepto
            ):
                ptxt = textos.pregunta_duplicado_reciente(igual.concepto, v, minutos)
                valores = [(RESP_MISMO, SENTIDO_SI, PALABRAS_MISMO), (RESP_OTRO, SENTIDO_NO, PALABRAS_OTRO)]
            elif not mismo_concepto and g.concepto:
                ptxt = textos.pregunta_duplicado_otro_concepto(
                    igual.concepto, v, f, self.e.fecha_mensaje, g.concepto
                )
                valores = [(RESP_OTRO, SENTIDO_SI, PALABRAS_OTRO), (RESP_MISMO, SENTIDO_NO, PALABRAS_MISMO)]
            else:
                ptxt = textos.pregunta_duplicado(igual.concepto, v, f, self.e.fecha_mensaje)
                valores = [(RESP_OTRO, SENTIDO_SI, PALABRAS_OTRO), (RESP_MISMO, SENTIDO_NO, PALABRAS_MISMO)]
            return self.preguntar_txt(PREGUNTA_DUPLICADO, ptxt, f"dup:{i}", valores, viaje=viaje)
        return None

    # 13. anotar ----------------------------------------------------------------------------------
    def anotar(
        self, gastos: dict[int, GastoParaDecidir], fechas: dict[int, date], viaje: ViajeCandidato
    ) -> Decision:
        quedan = tuple(
            GastoAAnotar(
                indice=i,
                fecha=fechas[i],
                concepto=textos.concepto_del_gasto(g.categoria, g.concepto, g.lugar),
                valor=self.valores[i],
                categoria_leida=g.categoria,
                concepto_leido=g.concepto,
                lugar=g.lugar,
                valor_literal=g.valor_literal,
                del_recibo=i in self.del_recibo,
            )
            for i, g in gastos.items()
            if i not in self.descartados
        )
        fiados = tuple(self.lectura.gastos[i] for i in sorted(self.fiados))
        if not quedan and fiados:
            # Lo propio lo descartó él: queda solo lo fiado, que va al dueño.
            return Reenviar(MOTIVO_FIADO_O_PAGO_OTRO, textos.fiado_o_pago_otro())
        if not quedan:
            if all(m == MOTIVO_ERA_EL_MISMO for m in self.descartados.values()):
                return Responder(
                    textos.no_lo_anote_otra_vez(), resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_ERA_EL_MISMO
                )
            return Responder(textos.no_lo_anote(), resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_RESPONDIO_NO)
        return Anotar(viaje, quedan, tuple(sorted(self.descartados)), fiados=fiados)


def huella_flete(d: AnotarFlete) -> str:
    """12 caracteres que cambian si cambia cualquier cosa que el resumen mostró."""
    datos = repr((
        d.viaje.id.hex, d.sentido, d.cliente_id.hex if d.cliente_id else None, d.cliente_nombre,
        d.de_contado, d.queso_propio,
        tuple((x.descripcion, x.unidad, str(x.cantidad), str(x.precio), str(x.valor)) for x in d.lineas),
    ))
    return hashlib.sha1(datos.encode("utf-8")).hexdigest()[:12]


def _flete_unico(lectura: Any) -> FleteParaDecidir | None:
    try:
        lec = lectura_desde(lectura or {})
    except TypeError:
        return None
    fletes = [f for f in lec.fletes if f.productos] if lec.tipo == TIPO_FLETE else []
    return fletes[0] if len(fletes) == 1 else None


def estado_flete_para_leer(lectura: Any, respuestas: Mapping[str, str] | None) -> str | None:
    """Lo que ya se sabe del flete de un mensaje con una pregunta abierta, en palabras,
    para que Claude lo junte con la respuesta (el texto original no trae lo que contestó
    con botones ni el precio que escribió solo). None si no era un flete."""
    f = _flete_unico(lectura)
    if f is None:
        return None
    resp = respuestas or {}
    partes = []
    if f.queso_propio:
        partes.append("queso de la casa")
    elif f.cliente:
        partes.append(f"cliente {f.cliente}")
    sentido = f.sentido if f.sentido in (RESP_IDA, RESP_REGRESO) else resp.get("sentido")
    if sentido in (RESP_IDA, RESP_REGRESO):
        partes.append(f"de {sentido}")
    pago = f.pago if f.pago in (RESP_CONTADO, RESP_CREDITO) else resp.get("pago")
    if pago == RESP_CONTADO:
        partes.append("de contado")
    elif pago == RESP_CREDITO:
        partes.append("a crédito")
    for j, p in enumerate(f.productos):
        cantidad = "1" if p.unidad == "fijo" else (
            textos.cantidad_txt(p.cantidad) if p.cantidad and 0 < p.cantidad <= MAXIMO_CANTIDAD_FLETE else "?"
        )
        precio = resp.get(f"precio:{j}") if _es_cifra(resp.get(f"precio:{j}")) else p.precio_cop
        renglon = f"{p.descripcion or 'carga'}: {cantidad} {p.unidad}"
        if precio:
            renglon += f" a {precio} pesos" + ("" if p.unidad == "fijo" else f" cada {p.unidad}")
        partes.append(renglon)
    return "Flete hasta ahora: " + "; ".join(partes)


# Lo que se contestó con botones y sigue valiendo cuando la respuesta a una pregunta
# abierta arma un mensaje nuevo (continuación). El precio no: va en el texto para Claude.
_RESPUESTAS_QUE_SIGUEN = ("viaje", "sentido", "pago")
_RESPUESTAS_DEL_CLIENTE = ("cliente", "ocasional")


def respuestas_del_flete_anterior(
    lectura_anterior: Any, respuestas_anteriores: Mapping[str, str] | None, lectura_nueva: Any
) -> dict[str, str]:
    """Las respuestas del flete anterior que pasan al mensaje que lo completa. Lo que diga
    el mensaje nuevo gana igual (sentido y pago leídos mandan sobre el botón); el cliente
    escogido solo pasa si el nombre no cambió."""
    antes, ahora = _flete_unico(lectura_anterior), _flete_unico(lectura_nueva)
    if antes is None or ahora is None:
        return {}
    resp = {str(k): str(v) for k, v in (respuestas_anteriores or {}).items()}
    claves = list(_RESPUESTAS_QUE_SIGUEN)
    if clave_conductor(antes.cliente) == clave_conductor(ahora.cliente):
        claves += _RESPUESTAS_DEL_CLIENTE
    return {k: resp[k] for k in claves if k in resp}


def decidir(entrada: EntradaDecision) -> Decision:
    """§2.6 con las enmiendas, en este orden (la primera regla que aplica gana):

    1. tipo distinto de gastos → consulta, reenvío, corrección, fin de viaje o sin gasto;
    2. fiado o lo pagó otro → Reenviar;
    3. mensaje reenviado (A14) → ¿lo pagó usted?;
    4. falta un dato o un concepto → falta_dato;
    5. foto con varios valores (A3) → ¿cuál es el total?;
    6. más de 5 gastos → no se anota nada;
    7. montos (A2, A3, U11): tramo escrito, «¿Almuerzo $15.000?», recibo contra pie de
       foto, foto por encima del tope de foto;
    8. voz larga o con varias cifras (U14) → ¿está bien?;
    9. viaje (§2.3, A13);
    10. fecha de cada gasto;
    11. tope (valor alto);
    12. duplicado (U10);
    13. Anotar (A1: siempre en viáticos, también en un viaje finalizado).
    """
    return _Motor(entrada).decidir()


def registrar_respuesta(respuestas: Mapping[str, str] | None, pregunta: Pregunta, opcion: Opcion) -> dict[str, str]:
    """Lo que se guarda en `telegram_mensajes.respuestas` al contestar (botón o U3).
    Devuelve un dict NUEVO para que SQLAlchemy note el cambio en la columna JSON."""
    nuevas = dict(respuestas or {})
    nuevas[pregunta.clave] = opcion.valor
    return nuevas


# ----------------------------------------------------------------------------- U3

PALABRAS_SI = frozenset({"si", "sii", "sip", "ok", "okay", "oki", "dale", "listo", "eso", "correcto", "ese", "claro"})
PALABRAS_NO = frozenset({"no", "nop", "nada", "ninguno", "ninguna"})
# Una negación junto a la palabra de un botón la vuelve al revés: «no es el mismo»,
# «no es el 12». Tomar el botón nombrado haría lo contrario de lo que dijo.
_NEGACIONES = frozenset({"no", "nop", "ni", "nunca", "tampoco"})
# Palabras que no cambian el sentido: «el de Bogotá», «viaje #12», «sí señor».
_RELLENO = frozenset(
    {"el", "la", "los", "las", "de", "del", "a", "al", "en", "para", "viaje", "numero", "nro",
     "es", "era", "fue", "senor", "por", "favor"}
)


# Lo que puede acompañar una cifra sin hablar de OTRO gasto: «eran 32 mil», «fueron
# $40.000 pesos», «me cobraron 8000». Una palabra que no esté aquí ni en la pregunta
# («peaje», «parqueadero») dice que es un gasto nuevo, no la respuesta.
_RELLENO_CIFRA = frozenset(
    {"eran", "son", "fueron", "pesos", "peso", "cop", "total", "valor", "todo", "como",
     "unos", "unas", "mas", "o", "me", "cobraron", "cobro", "pague", "costo", "costaron",
     "salio", "salieron", "vale", "valio", "si", "no"}
)


_PREGUNTAS_SIN_SOBRANTES = frozenset(
    {PREGUNTA_FLETE_SENTIDO, PREGUNTA_FLETE_PAGO, PREGUNTA_FLETE_CLIENTE, PREGUNTA_CONFIRMAR_FLETE}
)


def palabras_de(texto: str | None) -> list[str]:
    """Las palabras con sentido de un texto corto, normalizadas (sin tildes, «#» ni relleno)."""
    return _palabras_de(texto)


def _palabras_de(texto: str | None) -> list[str]:
    """Las palabras con sentido de una respuesta corta, sin «#» ni relleno."""
    palabras = [p.lstrip("#") for p in _norm(texto).split()]
    return [p for p in palabras if p and p not in _RELLENO]


def palabras_fuera_de_cifras(texto: str | None, pregunta: Pregunta | None = None) -> list[str]:
    """Las palabras de `texto` que no son una cifra ni relleno («eran», «pesos»…) ni salen
    en la pregunta. «peaje 12500» → ["peaje"]; «eran 32 mil» → []; «almuerzo 32000» a
    «¿Almuerzo $32.000?» → [] (la palabra es de la pregunta)."""
    fuente = texto or ""
    pedazos, desde = [], 0
    for tramo in montos.montos_en_texto(fuente):
        pedazos.append(fuente[desde:tramo.inicio])
        desde = tramo.fin
    pedazos.append(fuente[desde:])
    de_la_pregunta = set(_palabras_de(pregunta.texto)) if pregunta is not None else set()
    return [
        p for p in _palabras_de(" ".join(pedazos))
        if p not in _RELLENO_CIFRA and p not in de_la_pregunta and not p.isdigit()
    ]


# Lo que alguien escribe cuando intenta contestar un botón sin tocarlo («¿cuál?», «el
# primero», «ese mismo»): no dice ningún gasto, así que se le pide que toque el botón.
_INTENTO_DE_RESPUESTA = frozenset(
    {"cual", "cuales", "que", "como", "ese", "esa", "este", "esta", "eso", "esto", "otro", "otra",
     "primero", "primera", "segundo", "segunda", "ultimo", "ultima", "mismo", "misma", "hoy",
     "ayer", "aqui", "ahi", "alla", "se", "ya", "pues", "bueno", "uno", "dos", "tres", "y", "o",
     "lo", "le", "que?", "cual?", "gracias", "hola", "jaja", "ah", "eh", "mm"}
)


def palabras_de_gasto_nuevo(texto: str | None, pregunta: Pregunta) -> list[str]:
    """Las palabras de un texto corto que NO contestó la pregunta y que hablan de otra
    cosa: «cena», «acpm», «hotel». Si queda alguna, el texto es un gasto nuevo (sin cifra)
    y lo tiene que leer Claude: pedirle «toque un botón» lo perdía sin decirlo (U7).
    Sin ellas («¿cuál?», «el primero», «ok») sí es un intento de contestar."""
    de_botones = {p for o in pregunta.opciones for p in _palabras_de(o.etiqueta)}
    de_botones |= {_norm(p) for o in pregunta.opciones for p in o.palabras}
    return [
        p for p in palabras_fuera_de_cifras(texto, pregunta)
        if p.strip("¿?¡!.,;:") not in _INTENTO_DE_RESPUESTA
        and p not in PALABRAS_SI and p not in PALABRAS_NO
        and p not in de_botones and len(p.strip("¿?¡!.,;:")) > 1
    ]


def interpretar_respuesta_escrita(
    pregunta: Pregunta | Mapping[str, Any],
    texto: str | None,
    *,
    es_reply: bool = False,
    acepta_si_no: bool = True,
) -> Opcion | None:
    """U3: un texto corto (o una nota de voz corta ya transcrita) que contesta la pregunta
    abierta, sin llamar a Claude. Devuelve la opción que equivale, o None si no cuadra
    (el procesador responde «Tóqueme uno de los botones…», o lo lee como un mensaje
    nuevo si trae un gasto, o si la pregunta no tiene botones lo trata como continuación).

    Orden: palabras propias de un botón (número o destino del viaje, «hoy», «mismo»,
    «otro»), luego una cifra si la pregunta es de valor, luego sí / no.

    - Una cifra contesta solo si viene sola («32000», «eran 32 mil»): «peaje 12500» con
      «¿Cuánto fue el almuerzo?» abierta es el gasto siguiente, y tomarlo como respuesta
      anotaba el almuerzo con la plata del peaje y perdía el peaje. Si el conductor le
      respondió a la pregunta misma (`es_reply`), la cifra vale aunque traiga palabras.
    - `acepta_si_no=False`: un «sí», «ok» o «listo» no contesta (el procesador lo pide así
      cuando, después de la pregunta, el bot le mandó otra cosa y el «listo» puede ser un
      acuse de recibo de eso)."""
    if not isinstance(pregunta, Pregunta):
        pregunta = Pregunta.de_dict(pregunta)
    normal = _norm(texto)
    if not normal or len(normal.split()) > MAX_PALABRAS_RESPUESTA:
        return None
    conjunto = set(_palabras_de(texto))

    # 1. Palabras propias de un botón: tienen que estar TODAS las de la marca (destinos de
    #    dos palabras) y elegir un solo botón; si eligen dos, no se adivina.
    elegidas = []
    usadas: set[str] = set()
    for o in pregunta.opciones:
        for marca in o.palabras:
            partes = _palabras_de(marca)
            if partes and all(p in conjunto for p in partes):
                elegidas.append(o)
                usadas |= set(partes)
                break
    if elegidas and conjunto & _NEGACIONES:
        return None  # «no es el mismo»: que toque el botón, no se adivina
    # En las preguntas del flete las palabras de los botones son de todos los días
    # («regreso», «fiado»): «peaje de regreso 10.500» es un gasto, no la respuesta.
    if pregunta.clase in _PREGUNTAS_SIN_SOBRANTES:
        if elegidas and conjunto - usadas:
            return None
        if not elegidas and conjunto - PALABRAS_SI - PALABRAS_NO:
            return None
    if len(elegidas) == 1:
        return elegidas[0]
    if len(elegidas) > 1:
        return None

    # 2. Una cifra, cuando la pregunta es de valor.
    if pregunta.acepta_cifra and not (conjunto & (PALABRAS_SI | PALABRAS_NO)):
        # Exactamente UNA cifra, y legible: con dos («15 o 20») no se escoge por él.
        tramos = montos.montos_en_texto(texto or "")
        if len(tramos) == 1 and tramos[0].valor is not None and 1000 <= tramos[0].valor <= VALOR_MAXIMO:
            if not es_reply and palabras_fuera_de_cifras(texto, pregunta):
                return None  # trae otro gasto: se lee como mensaje nuevo
            valor = int(tramos[0].valor)
            igual = next((o for o in pregunta.opciones if o.valor == str(valor)), None)
            return igual or Opcion(pesos(valor), str(valor))
        # Una cifra menor que mil («15») no contesta una pregunta de plata: es justo lo
        # que se está aclarando.
        return None

    # 3. Sí o no (si dice las dos cosas, no se adivina).
    if not acepta_si_no:
        return None
    dice_si = bool(conjunto & PALABRAS_SI)
    dice_no = bool(conjunto & PALABRAS_NO)
    if dice_si == dice_no:
        return None
    sentido = SENTIDO_SI if dice_si else SENTIDO_NO
    return next((o for o in pregunta.opciones if o.sentido == sentido), None)
