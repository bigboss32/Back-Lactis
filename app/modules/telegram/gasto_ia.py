"""Cuánto se está gastando en IA: la tarjeta «Gasto en IA» de «Transporte > Telegram».

Solo lee. Junta lo que ya se guarda y lo convierte en un ESTIMADO con los precios de
config.py; la factura de verdad está en Google y en ElevenLabs:

- Google (Gemini), lecturas de gastos: `ia_consumo.lecturas` dice cuántas llamadas se
  cobraron (reintentos y fallas incluidos) y `telegram_mensajes.ia_uso` los tokens de
  entrada, salida y caché de cada lectura, con el modelo que respondió (`ia_modelo`). El
  costo sale de los tokens: una llamada que no dejó sus tokens no se puede estimar y el
  número queda como «al menos».
  Gemini cuenta en `promptTokenCount` también lo leído de la caché, así que la entrada
  que se cobra a precio completo es `entrada - cache_leida`.
- Google (Gemini), notas de voz: `ia_consumo.segundos_voz`. La transcripción no guarda
  sus tokens, así que se estima por los segundos de audio (32 tokens por segundo, a
  precio de audio) y sin el texto que devuelve. Los segundos no dicen qué proveedor los
  transcribió: se usa el configurado hoy.
- ElevenLabs, respuestas en voz: `habla_consumo.caracteres`. El plan se paga fijo al mes
  por un cupo de créditos; el costo es la parte del plan que esos créditos representan.

Reglas de los números (las mismas del schema): None = hubo uso y no se puede calcular;
0 = no hubo uso; `completo=False` = el número es un piso.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, fields
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.fechas import hoy_colombia
from app.core.storage import HORA_COLOMBIA
from app.modules.telegram import textos
from app.modules.telegram.models import HablaConsumo, IaConsumo, TelegramMensaje
from app.modules.telegram.procesador import _utc, inicio_del_dia_colombia
from app.modules.telegram.schemas import (
    GastoElevenLabs,
    GastoGemini,
    GastoIa,
    GastoIaPeriodo,
)

# Cuántos días se muestran uno por uno (hoy incluido)
DIAS_HACIA_ATRAS = 7
MILLON = 1_000_000


# ------------------------------------------------------------------- precios
def _modelo_corresponde(nombre: str, llave: str) -> bool:
    """«gemini-3.8-flash» vale para «gemini-3.8-flash» y «gemini-3.8-flash-001», pero no
    para «gemini-3.8-flash-lite»: otro modelo con otro precio no se estima con este."""
    if nombre == llave:
        return True
    resto = nombre.removeprefix(llave)
    return resto != nombre and len(resto) >= 2 and resto[0] == "-" and resto[1].isdigit()


def precio_gemini(modelo: str | None, dia: date) -> dict[str, float] | None:
    """Los precios (USD por millón de tokens) del modelo en ese día, o None si no hay."""
    if not modelo:
        return None
    nombre = modelo.strip().lower().removeprefix("models/")
    tabla = settings.GEMINI_PRECIOS_USD_MILLON or {}
    llaves = [k for k in tabla if _modelo_corresponde(nombre, k.strip().lower())]
    if not llaves:
        return None
    vigente: dict[str, Any] | None = None
    try:
        tramos = sorted(tabla[max(llaves, key=len)], key=lambda t: str(t.get("desde") or ""))
        for tramo in tramos:
            desde = str(tramo.get("desde") or "")
            if not desde or date.fromisoformat(desde) <= dia:
                vigente = tramo
        if vigente is None:
            return None
        entrada = float(vigente["entrada"])
        return {
            "entrada": entrada,
            "audio": float(vigente.get("audio", entrada)),
            "salida": float(vigente["salida"]),
            "cache": float(vigente.get("cache", entrada)),
        }
    except (KeyError, TypeError, ValueError, AttributeError):
        # Un precio mal escrito en el .env no tumba la página: ese modelo no se estima.
        return None


def creditos_por_caracter(modelo: str) -> float:
    """Créditos de ElevenLabs por carácter por la API: los modelos rápidos (los de
    `ELEVENLABS_MODELOS_MEDIO_CREDITO`) gastan 0,5; Multilingual v2, v3 y v4, 1
    (elevenlabs.io/pricing)."""
    nombre = (modelo or "").lower()
    if any(marca.strip().lower() in nombre for marca in settings.ELEVENLABS_MODELOS_MEDIO_CREDITO if marca.strip()):
        return 0.5
    return 1.0


def _es_gemini(modelo: str | None, uso: dict[str, Any]) -> bool:
    return uso.get("proveedor") == "gemini" or (modelo or "").lower().startswith("gemini")


def _entero(valor: Any) -> int:
    return valor if isinstance(valor, int) and valor > 0 else 0


# ---------------------------------------------------------------- acumulado
@dataclass
class _Acumulado:
    """Lo de un día (o la suma de varios). Todo se suma, así el mes es la suma de sus días
    y cada día se estima con el precio que regía ese día."""

    lecturas: int = 0
    con_tokens: int = 0
    sin_tokens: int = 0
    sin_precio: int = 0
    con_precio: int = 0
    tokens_entrada: int = 0
    tokens_cache: int = 0
    tokens_salida: int = 0
    lecturas_usd: float = 0.0
    segundos: int = 0
    segundos_con_precio: int = 0
    voz_usd: float = 0.0
    caracteres: int = 0
    creditos: float = 0.0
    habla_usd: float = 0.0
    habla_con_precio: bool = True

    def __add__(self, otro: _Acumulado) -> _Acumulado:
        suma = _Acumulado()
        for campo in fields(self):
            a, b = getattr(self, campo.name), getattr(otro, campo.name)
            setattr(suma, campo.name, (a and b) if isinstance(a, bool) else a + b)
        return suma


def _usd(valor: float) -> float:
    return round(valor, 6)


def _cop(usd: float | None) -> float | None:
    tasa = float(settings.TASA_COP_POR_USD or 0)
    if usd is None or tasa <= 0:
        return None
    return round(usd * tasa, 2)


def _periodo(desde: date, hasta: date, a: _Acumulado) -> GastoIaPeriodo:
    # Lecturas: None si hubo uso y ninguna llamada se pudo estimar.
    hubo_lecturas = a.lecturas > 0 or a.con_tokens > 0
    lecturas_usd: float | None = _usd(a.lecturas_usd)
    if hubo_lecturas and a.con_precio == 0:
        lecturas_usd = None
    lecturas_completas = a.sin_tokens == 0 and a.sin_precio == 0
    # Voz a texto
    voz_usd: float | None = _usd(a.voz_usd)
    if a.segundos > 0 and a.segundos_con_precio == 0:
        voz_usd = None
    voz_completa = a.segundos_con_precio >= a.segundos
    gemini_usd = _sumar([(lecturas_usd, hubo_lecturas), (voz_usd, a.segundos > 0)])
    gemini = GastoGemini(
        lecturas=a.lecturas,
        lecturas_con_tokens=a.con_tokens,
        lecturas_sin_tokens=a.sin_tokens,
        lecturas_sin_precio=a.sin_precio,
        tokens_entrada=a.tokens_entrada,
        tokens_cache=a.tokens_cache,
        tokens_salida=a.tokens_salida,
        lecturas_usd=lecturas_usd,
        segundos_voz=a.segundos,
        voz_usd=voz_usd,
        usd=gemini_usd,
        cop=_cop(gemini_usd),
        completo=lecturas_completas and voz_completa,
    )
    habla_usd: float | None = _usd(a.habla_usd)
    if a.caracteres > 0 and not a.habla_con_precio:
        habla_usd = None
    elevenlabs = GastoElevenLabs(
        caracteres=a.caracteres,
        creditos=round(a.creditos, 2),
        usd=habla_usd,
        cop=_cop(habla_usd),
    )
    total = _sumar(
        [(gemini_usd, hubo_lecturas or a.segundos > 0), (habla_usd, a.caracteres > 0)]
    )
    return GastoIaPeriodo(
        desde=desde,
        hasta=hasta,
        gemini=gemini,
        elevenlabs=elevenlabs,
        total_usd=total,
        total_cop=_cop(total),
        completo=gemini.completo and not (a.caracteres > 0 and habla_usd is None),
    )


def _sumar(partes: list[tuple[float | None, bool]]) -> float | None:
    """Suma lo que se pudo calcular de las partes (valor, hubo uso). Sin uso en ninguna,
    0. Con uso, None si NINGUNA de las que tuvieron uso se pudo calcular: el 0 de una
    parte sin uso no puede pasar por el costo de otra que no se pudo calcular."""
    con_uso = [valor for valor, hubo in partes if hubo]
    if not con_uso:
        return 0.0
    calculadas = [valor for valor in con_uso if valor is not None]
    if not calculadas:
        return None
    return _usd(sum(calculadas))


# ----------------------------------------------------------------- consulta
def gasto_ia(db: Session, empresa_id: uuid.UUID) -> GastoIa:
    hoy = hoy_colombia()
    primero_del_mes = hoy.replace(day=1)
    inicio = min(primero_del_mes, hoy - timedelta(days=DIAS_HACIA_ATRAS - 1))
    dias = [inicio + timedelta(days=n) for n in range((hoy - inicio).days + 1)]
    por_dia: dict[date, _Acumulado] = {d: _Acumulado() for d in dias}

    for fila in db.scalars(
        select(IaConsumo).where(IaConsumo.empresa_id == empresa_id, IaConsumo.dia >= inicio)
    ):
        if fila.dia in por_dia:
            por_dia[fila.dia].lecturas += int(fila.lecturas or 0)
            por_dia[fila.dia].segundos += int(fila.segundos_voz or 0)

    modelo_habla = settings.ELEVENLABS_MODELO
    cpc = creditos_por_caracter(modelo_habla)
    plan_usd = float(settings.ELEVENLABS_PLAN_USD_MES or 0)
    plan_creditos = int(settings.ELEVENLABS_CREDITOS_MES or 0)
    for fila in db.scalars(
        select(HablaConsumo).where(HablaConsumo.empresa_id == empresa_id, HablaConsumo.dia >= inicio)
    ):
        if fila.dia in por_dia:
            acumulado = por_dia[fila.dia]
            acumulado.caracteres += int(fila.caracteres or 0)
            creditos = int(fila.caracteres or 0) * cpc
            acumulado.creditos += creditos
            if plan_creditos > 0 and plan_usd >= 0:
                acumulado.habla_usd += creditos * plan_usd / plan_creditos
            elif creditos > 0:
                acumulado.habla_con_precio = False

    # Los tokens de cada lectura. Se reparten por el día (hora Colombia) en que se
    # procesó el mensaje, que es el día en que ia_consumo contó la lectura.
    modelos_mes: list[str] = []
    modelos_sin_precio: list[str] = []
    ultimo_gemini: str | None = None
    filas = db.execute(
        select(TelegramMensaje.created_at, TelegramMensaje.ia_modelo, TelegramMensaje.ia_uso)
        .where(
            TelegramMensaje.empresa_id == empresa_id,
            TelegramMensaje.ia_uso.is_not(None),
            TelegramMensaje.created_at >= inicio_del_dia_colombia(inicio),
        )
        .order_by(TelegramMensaje.created_at)
    ).all()
    for creado, modelo, uso in filas:
        if not isinstance(uso, dict):
            continue
        dia = _utc(creado).astimezone(HORA_COLOMBIA).date()
        if dia not in por_dia:
            continue
        llamadas = _entero(uso.get("llamadas"))
        if not llamadas:
            continue
        modelo = modelo or uso.get("modelo") or None
        acumulado = por_dia[dia]
        acumulado.con_tokens += llamadas
        if not _es_gemini(modelo, uso):
            acumulado.sin_precio += llamadas
            continue
        ultimo_gemini = modelo or ultimo_gemini
        if modelo and dia >= primero_del_mes and modelo not in modelos_mes:
            modelos_mes.append(modelo)
        entrada = _entero(uso.get("entrada"))
        cache = min(_entero(uso.get("cache_leida")), entrada)
        salida = _entero(uso.get("salida"))
        acumulado.tokens_entrada += entrada - cache
        acumulado.tokens_cache += cache
        acumulado.tokens_salida += salida
        precio = precio_gemini(modelo, dia)
        if precio is None:
            acumulado.sin_precio += llamadas
            if modelo and modelo not in modelos_sin_precio:
                modelos_sin_precio.append(modelo)
            continue
        acumulado.con_precio += llamadas
        acumulado.lecturas_usd += (
            (entrada - cache) * precio["entrada"] + cache * precio["cache"] + salida * precio["salida"]
        ) / MILLON

    for acumulado in por_dia.values():
        acumulado.sin_tokens = max(0, acumulado.lecturas - acumulado.con_tokens)

    # Las notas de voz
    modelo_voz, motivo_voz = _modelo_de_la_voz(db, empresa_id, ultimo_gemini)
    hay_voz = any(a.segundos for a in por_dia.values())
    tokens_por_segundo = int(settings.GEMINI_TOKENS_POR_SEGUNDO_AUDIO or 0)
    for dia, acumulado in por_dia.items():
        if not acumulado.segundos or modelo_voz is None:
            continue
        precio = precio_gemini(modelo_voz, dia)
        if precio is None or tokens_por_segundo <= 0:
            continue
        acumulado.segundos_con_precio += acumulado.segundos
        acumulado.voz_usd += acumulado.segundos * tokens_por_segundo * precio["audio"] / MILLON
    if modelo_voz is not None and tokens_por_segundo <= 0:
        motivo_voz = "Falta configurar cuántos tokens cuenta Gemini por segundo de audio."

    motivo_lecturas = None
    if modelos_sin_precio:
        motivo_lecturas = "No hay precio configurado para " + ", ".join(modelos_sin_precio) + "."
    elif any(a.sin_precio for a in por_dia.values()):
        motivo_lecturas = "Algunas lecturas las hizo un servicio que no es Gemini, y Lactis no tiene su precio."

    def periodo(desde: date, hasta: date) -> GastoIaPeriodo:
        suma = _Acumulado()
        for d in dias:
            if desde <= d <= hasta:
                suma = suma + por_dia[d]
        return _periodo(desde, hasta, suma)

    return GastoIa(
        hoy=periodo(hoy, hoy),
        mes=periodo(primero_del_mes, hoy),
        dias=[periodo(hoy - timedelta(days=n), hoy - timedelta(days=n)) for n in range(DIAS_HACIA_ATRAS)],
        ia_servicio=textos.NOMBRE_SERVICIO.get(settings.ia_proveedor or ""),
        voz_servicio=textos.NOMBRE_SERVICIO.get(settings.voz_proveedor or ""),
        modelos_gemini=modelos_mes,
        modelo_voz=modelo_voz,
        motivo_sin_precio_voz=motivo_voz if hay_voz else None,
        motivo_sin_precio_lecturas=motivo_lecturas,
        habla_modelo=modelo_habla,
        habla_creditos_por_caracter=cpc,
        habla_tope_dia=int(settings.HABLA_MAX_CARACTERES_DIA_EMPRESA),
        habla_plan_usd_mes=plan_usd,
        habla_creditos_mes=plan_creditos,
        tasa_cop_por_usd=float(settings.TASA_COP_POR_USD or 0),
    )


def _modelo_de_la_voz(
    db: Session, empresa_id: uuid.UUID, ultimo_gemini: str | None
) -> tuple[str | None, str | None]:
    """Con qué modelo se estiman las notas de voz, y si no se puede, por qué.

    La transcripción se pide con `GEMINI_MODELO`, que suele ser un alias
    («gemini-flash-latest») sin precio propio: entonces se usa el modelo que respondió
    las últimas lecturas de la empresa, que va por el mismo alias."""
    proveedor = settings.voz_proveedor
    if proveedor is None:
        return None, "No hay servicio de voz configurado, y no se sabe quién transcribió esas notas."
    if proveedor != "gemini":
        nombre = textos.NOMBRE_SERVICIO.get(proveedor, proveedor)
        return None, f"Las notas de voz las pasa a texto {nombre}, y Lactis no tiene su precio."
    configurado = settings.GEMINI_MODELO.strip().removeprefix("models/")
    if precio_gemini(configurado, hoy_colombia()) is not None:
        return configurado, None
    if ultimo_gemini is None:
        ultimo_gemini = db.scalar(
            select(TelegramMensaje.ia_modelo)
            .where(TelegramMensaje.empresa_id == empresa_id, TelegramMensaje.ia_modelo.like("gemini%"))
            .order_by(TelegramMensaje.created_at.desc())
            .limit(1)
        )
    if ultimo_gemini is None:
        return None, (
            f"Las notas de voz van a «{configurado}», y todavía no hay lecturas guardadas que digan "
            "qué modelo responde ahí."
        )
    if precio_gemini(ultimo_gemini, hoy_colombia()) is None:
        return None, f"No hay precio configurado para {ultimo_gemini}."
    return ultimo_gemini, None
