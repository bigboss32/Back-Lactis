"""El anotador del bot: lo que pasa después de que Claude leyó el mensaje de un gasto.

Lo que el dueño pidió y estas pruebas cuidan (diseño §1.6, §2.5 y §8.5, con las
enmiendas):
- el gasto queda en los viáticos del viaje por el MISMO servicio de la pantalla, con su
  origen (quién lo mandó, con qué palabras, qué categoría leyó la IA) desde la creación;
- al conductor, una confirmación corta con el saldo; al dueño, un aviso SIN sonido por
  gasto (o ninguno si pidió el resumen o nada); lo que pide acción, CON sonido y en la
  campanita de Lactis;
- dos fotos del mismo recibo que llegan juntas no se anotan dos veces (A4); un toque
  viejo o doble no contesta dos veces (A5);
- la foto se guarda después del gasto: si no se puede, el gasto queda sin foto y se dice;
  si todo se revierte, la foto no queda huérfana en el disco (A12);
- si Telegram falla después de anotar, lo que no salió se manda en el barrido.

Los valores se escriben a mano. Nada sale a internet: Telegram, Claude y la voz son falsos.
"""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.exceptions import BusinessError
from app.core.fechas import hoy_colombia
from app.modules.auditoria.models import Auditoria
from app.modules.notificaciones.models import Notificacion
from app.modules.telegram import anotador, avisos, lectura, procesador, textos, voz
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import (
    AVISOS_NINGUNO,
    AVISOS_RESUMEN,
    MOTIVO_ERA_EL_MISMO,
    MOTIVO_REGLA_SERVICIO,
    MOTIVO_SIN_VIAJE,
    RESULTADO_ANOTADO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    RESULTADO_REEMPLAZADO,
    RESULTADO_REENVIADO,
    UPDATE_PENDIENTE,
    UPDATE_PROCESADO,
    TelegramAvisoViaje,
    TelegramMensaje,
    TelegramUpdate,
)
from app.modules.transporte.models import VehiculoGasto
from app.modules.transporte.viaticos_service import ViaticosService
from app.utils.export import pesos
from tests.conftest import auth_headers
from tests.test_telegram_procesador import (  # noqa: F401 - bot y lector son fixtures
    BOT_ID,
    DUENO_TG,
    JPEG,
    PDF,
    PEDRO_TG,
    bot,
    lector,
    llega,
    mensaje,
    toque,
    vincular_conductor,
    vincular_dueno,
    viaje_con_viaticos,
)
from tests.test_transporte import crear_vehiculo, crear_viaje

API = "/api/v1/transporte"


# ================================================================== ayudas
def lee(lector, *gastos, tipo="gastos", falta="nada", completa_anterior=False, forma_pago="el_conductor"):
    """Lo que «leyó» Claude. Cada gasto: (valor, literal, categoría, concepto)."""
    lector.lectura = lectura.LecturaMensaje.model_validate(
        {
            "tipo": tipo,
            "gastos": [
                {"valor_cop": v, "valor_literal": lit, "categoria": cat, "concepto": c,
                 "lugar": None, "fecha": None}
                for v, lit, cat, c in gastos
            ],
            "forma_pago": forma_pago, "falta": falta, "completa_anterior": completa_anterior,
            "nota": None,
        }
    )


def gastos_vigentes(db):
    db.expire_all()
    return db.scalars(
        select(VehiculoGasto).where(VehiculoGasto.deleted_at.is_(None)).order_by(VehiculoGasto.created_at)
    ).all()


def mensajes(db):
    db.expire_all()
    return db.scalars(select(TelegramMensaje).order_by(TelegramMensaje.created_at)).all()


def saldo(db, viaje_id, vinculo):
    from app.modules.telegram.vinculos_service import contexto_conductor

    return textos.Saldo.de_resumen(ViaticosService(db, contexto_conductor(vinculo)).resumen(viaje_id))


def al_dueno(bot):
    return [e for e in bot.enviados if e["chat_id"] == DUENO_TG]


@pytest.fixture()
def escenario(client, base_datos, db_session, bot, lector):
    """Pedro vinculado con un viaje en curso (entregado $100.000) y el dueño vinculado."""
    vinculo = vincular_conductor(db_session, base_datos["empresa_a"])
    dueno = vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    viaje = viaje_con_viaticos(client, h, "100000")
    return {"vinculo": vinculo, "dueno": dueno, "viaje": viaje, "h": h, "client": client}


# ====================================================== §8.5: anotar un texto
def test_el_texto_se_anota_con_su_origen_y_confirma_corto(escenario, db_session, bot, lector):
    vinculo, viaje = escenario["vinculo"], escenario["viaje"]
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))

    assert llega(mensaje(PEDRO_TG, "almuerzo 15 mil")) == UPDATE_PROCESADO

    (gasto,) = gastos_vigentes(db_session)
    (m,) = mensajes(db_session)
    assert gasto.valor == Decimal("15000") and gasto.fecha == hoy_colombia()
    assert str(gasto.viaje_id) == viaje["id"]
    # A16: el origen va en la creación, no en un UPDATE después
    assert (gasto.origen, gasto.telegram_mensaje_id, gasto.reportado_por) == ("telegram", m.id, "Pedro Pérez")
    assert (gasto.mensaje_original, gasto.categoria_leida) == ("almuerzo 15 mil", "comida")
    assert (m.resultado, str(m.viaje_id)) == (RESULTADO_ANOTADO, viaje["id"])
    crear = db_session.scalars(
        select(Auditoria).where(Auditoria.entidad_id == gasto.id, Auditoria.accion == "crear")
    ).one()
    assert crear.usuario_id == vinculo.id and crear.despues["origen"] == "telegram"

    # U5: corta, con el saldo de la pantalla; reply al mensaje; [Deshacer] [Ver en Lactis]
    esperado = textos.confirmacion_anotado(
        [textos.GastoTxt("almuerzo", 15000, hoy_colombia())],
        textos.Saldo(entregado=100000, gastado=15000, por_devolver=85000), "Quesera A",
        hoy_colombia(),
    )
    (conf,) = [e for e in bot.enviados if e["chat_id"] == PEDRO_TG]
    assert conf["texto"] == esperado and pesos(85000) in esperado
    assert conf["responder_a"] == m.telegram_message_id
    assert [b["text"] for b in conf["botones"][0]] == [textos.BOTON_DESHACER, textos.BOTON_VER_EN_LACTIS]
    assert conf["botones"][0][0]["callback_data"] == f"dz:{m.id.hex}"
    assert m.respuesta_message_id == 1001 and m.avisos_pendientes is False

    # U4: al dueño sin sonido, con [Deshacer] (tiene eliminar) y [Ver]
    (aviso,) = al_dueno(bot)
    assert aviso["silencioso"] is True
    assert aviso["texto"] == textos.aviso_dueno_anotado(
        "Pedro Pérez", viaje["numero"], [textos.GastoTxt("almuerzo", 15000, hoy_colombia())],
        textos.Saldo(entregado=100000, gastado=15000, por_devolver=85000), hoy_colombia(),
    )
    assert aviso["botones"][0][0]["callback_data"] == f"dz:{m.id.hex}"
    # Un gasto anotado no pide acción: no va a la campanita (A15)
    assert db_session.scalars(select(Notificacion)).all() == []


def test_varios_gastos_en_un_mensaje_suman_lo_que_dice_el_saldo(escenario, db_session, bot, lector):
    lee(lector, (180000, "180 mil", "combustible", "ACPM"), (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "ACPM 180 mil y peaje 12500"))
    assert sorted(g.valor for g in gastos_vigentes(db_session)) == [Decimal("12500"), Decimal("180000")]
    conf = bot.a(PEDRO_TG)[0]
    # 100.000 entregados - 192.500 gastados = puso 92.500 de más
    assert conf == textos.confirmacion_anotado(
        [textos.GastoTxt("ACPM", 180000, hoy_colombia()), textos.GastoTxt("peaje", 12500, hoy_colombia())],
        textos.Saldo(entregado=100000, gastado=192500, puesto_de_mas=92500), "Quesera A", hoy_colombia(),
    )


@pytest.mark.parametrize("modo", [AVISOS_RESUMEN, AVISOS_NINGUNO])
def test_el_dueno_con_resumen_o_sin_avisos_no_recibe_uno_por_gasto(escenario, db_session, bot, lector, modo):
    escenario["dueno"].avisos_modo = modo
    db_session.commit()
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert len(gastos_vigentes(db_session)) == 1
    assert al_dueno(bot) == []


# =============================================== reenvío (sin viaje, U0, A15)
def test_sin_viaje_se_reenvia_con_sonido_botones_de_viaje_y_campanita(
    client, base_datos, db_session, bot, lector
):
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    hoy = hoy_colombia().isoformat()
    otro = crear_viaje(client, h, crear_vehiculo(client, h)["id"], conductor_nombre="Juan Gómez",
                       fecha_salida=hoy, origen="San José", destino="Medellín")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))

    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))

    (m,) = mensajes(db_session)
    assert (m.resultado, m.motivo) == (RESULTADO_REENVIADO, MOTIVO_SIN_VIAJE)
    assert gastos_vigentes(db_session) == []
    (aviso,) = al_dueno(bot)
    assert aviso["silencioso"] is False and aviso["texto"].startswith(textos.PIDE_ACCION)
    (boton,) = aviso["botones"][0]
    assert boton["text"] == textos.boton_anotar_en_viaje(otro["numero"], "Medellín")
    assert boton["callback_data"].startswith(f"av:{m.id.hex}:") and len(boton["callback_data"]) <= 64
    # A15: una notificación por usuario que puede consultar transporte
    notas = db_session.scalars(select(Notificacion)).all()
    assert [n.usuario_id for n in notas] == [base_datos["admin_a"].id]
    assert notas[0].referencia == f"tg:{m.id}:{base_datos['admin_a'].id}"

    # U0: el dueño escoge el viaje y queda anotado ahí, a nombre del conductor
    llega(toque(DUENO_TG, boton["callback_data"], message_id=aviso_id(bot, aviso)))
    (gasto,) = gastos_vigentes(db_session)
    assert str(gasto.viaje_id) == otro["id"] and gasto.reportado_por == "Pedro Pérez"
    db_session.expire_all()
    assert db_session.get(TelegramMensaje, m.id).resultado == RESULTADO_ANOTADO
    assert bot.ediciones[-1]["texto"].endswith(f"Admin.A Prueba escogió el viaje #{otro['numero']}.")
    assert bot.a(PEDRO_TG)[-1].startswith(f"Anotado en el viaje #{otro['numero']}")
    # Otro toque: ya quedó
    llega(toque(DUENO_TG, boton["callback_data"]))
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert len(gastos_vigentes(db_session)) == 1


def aviso_id(bot, entrada):
    return 1001 + bot.enviados.index(entrada)


def test_el_que_solo_consulta_no_escoge_el_viaje(client, base_datos, db_session, bot, lector):
    from tests.test_telegram_vinculos import usuario_con_rol

    vincular_conductor(db_session, base_datos["empresa_a"])
    consulta = usuario_con_rol(db_session, base_datos["empresa_a"], "Consulta", "solo.mira")
    vincular_dueno(db_session, base_datos["empresa_a"], consulta)
    h = auth_headers(client, "admin.a")
    otro = crear_viaje(client, h, crear_vehiculo(client, h)["id"], conductor_nombre="Juan Gómez",
                       fecha_salida=hoy_colombia().isoformat(), origen="San José", destino="Cali")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (m,) = mensajes(db_session)
    llega(toque(DUENO_TG, f"av:{m.id.hex}:{anotador.corto(uuid.UUID(otro['id']))}"))
    assert bot.callbacks[-1] == {"id": bot.callbacks[-1]["id"], "texto": textos.no_puede_anotar(), "alerta": True}
    assert gastos_vigentes(db_session) == []


# ======================================================= preguntas (A5, U3)
def pregunta_de(db) -> TelegramMensaje:
    (m,) = [x for x in mensajes(db) if x.resultado == RESULTADO_PREGUNTA]
    return m


def test_la_pregunta_se_contesta_una_vez_con_el_boton(escenario, db_session, bot, lector):
    lee(lector, (15, "15", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15"))
    m = pregunta_de(db_session)
    assert gastos_vigentes(db_session) == []
    (preg,) = [e for e in bot.enviados if e["chat_id"] == PEDRO_TG]
    assert preg["texto"] == m.pregunta["texto"] and m.respuesta_message_id == 1001
    opciones = m.pregunta["opciones"]
    i = next(k for k, o in enumerate(opciones) if o["sentido"] == "si")  # «¿15.000?» [Sí]
    data = preg["botones"][0][i]["callback_data"] if len(preg["botones"]) == 1 else preg["botones"][i][0]["callback_data"]
    assert data == f"pq:{m.id.hex}:{m.n_pregunta}:{i}"

    llega(toque(PEDRO_TG, data, message_id=1001))
    (gasto,) = gastos_vigentes(db_session)
    assert gasto.valor == Decimal("15000")
    assert bot.ediciones[-1] == {"chat_id": PEDRO_TG, "message_id": 1001,
                                 "texto": textos.marca_respondio(m.pregunta["texto"], opciones[i]["etiqueta"])}
    assert bot.a(PEDRO_TG)[-1].startswith("Anotado: almuerzo $15.000")

    # A5: el doble toque (o uno viejo) no hace nada
    llega(toque(PEDRO_TG, data, message_id=1001))
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert len(gastos_vigentes(db_session)) == 1


def test_la_pregunta_se_contesta_escribiendo(escenario, db_session, bot, lector):
    lee(lector, (15, "15", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15"))
    m = pregunta_de(db_session)
    llega(mensaje(PEDRO_TG, "sí"))
    assert [g.valor for g in gastos_vigentes(db_session)] == [Decimal("15000")]
    assert len(lector.llamadas) == 1  # U3: sin otra lectura
    db_session.expire_all()
    assert db_session.get(TelegramMensaje, m.id).resultado == RESULTADO_ANOTADO


def test_la_pregunta_vencida_no_anota(escenario, db_session, bot, lector):
    lee(lector, (15, "15", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15"))
    m = pregunta_de(db_session)
    m.updated_at = datetime.now(timezone.utc) - timedelta(hours=25)
    db_session.commit()
    llega(toque(PEDRO_TG, f"pq:{m.id.hex}:{m.n_pregunta}:0"))
    assert bot.callbacks[-1] == {"id": bot.callbacks[-1]["id"], "texto": textos.pregunta_ya_vencida(), "alerta": True}
    assert gastos_vigentes(db_session) == []


def test_otro_telegram_no_contesta_la_pregunta(escenario, db_session, bot, lector):
    lee(lector, (15, "15", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15"))
    m = pregunta_de(db_session)
    llega(toque(DUENO_TG, f"pq:{m.id.hex}:{m.n_pregunta}:0"))
    assert bot.callbacks[-1] == {"id": bot.callbacks[-1]["id"], "texto": textos.pregunta_de_otro(), "alerta": True}
    assert gastos_vigentes(db_session) == []


# ========================================================== duplicados (A4, U10)
def test_dos_fotos_del_mismo_recibo_casi_juntas_no_se_anotan_dos_veces(
    escenario, db_session, bot, lector, monkeypatch, tmp_path
):
    """A4: las dos se leyeron antes de que la primera quedara anotada (el filtro de la
    foto repetida del procesador no la vio). Con el candado y los datos frescos, la
    segunda pregunta si es el mismo."""
    monkeypatch.setattr(procesador, "_foto_repetida", lambda db, entrante: None)
    bot.archivos["F1"] = JPEG
    foto = [{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]
    lee(lector, (45500, "45.500", "comida", "almuerzo"))
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))

    llega(mensaje(PEDRO_TG, None, photo=foto))
    llega(mensaje(PEDRO_TG, None, photo=foto))

    assert len(gastos_vigentes(db_session)) == 1
    primero, segundo = mensajes(db_session)
    assert primero.resultado == RESULTADO_ANOTADO
    assert (segundo.resultado, segundo.pregunta["clase"]) == (RESULTADO_PREGUNTA, "duplicado")


def test_la_misma_foto_leida_con_otra_cifra_no_se_anota_otra_vez(
    escenario, db_session, bot, lector, monkeypatch, tmp_path
):
    monkeypatch.setattr(procesador, "_foto_repetida", lambda db, entrante: None)
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    bot.archivos["F1"] = JPEG
    foto = [{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]
    lee(lector, (45500, "45.500", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, None, photo=foto))
    lee(lector, (48500, "48.500", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, None, photo=foto))

    assert [g.valor for g in gastos_vigentes(db_session)] == [Decimal("45500")]
    segundo = mensajes(db_session)[1]
    assert (segundo.resultado, segundo.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_ERA_EL_MISMO)
    (gasto,) = gastos_vigentes(db_session)
    assert bot.a(PEDRO_TG)[-1] == textos.foto_repetida(hoy_colombia(), hoy_colombia(), [(gasto.concepto, 45500)])


def test_un_gasto_igual_anotado_en_lactis_tambien_cuenta_como_posible_duplicado(
    client, base_datos, db_session, bot, lector
):
    """U10: los gastos vigentes de cualquier origen, no solo los de Telegram."""
    vincular_conductor(db_session, base_datos["empresa_a"])
    h = auth_headers(client, "admin.a")
    viaje_con_viaticos(client, h, "100000", [("almuerzo", "15000")])
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert len(gastos_vigentes(db_session)) == 1
    assert pregunta_de(db_session).pregunta["clase"] == "duplicado"


# ============================================================ foto (A12) y PDF
def test_la_foto_se_guarda_despues_del_gasto(escenario, db_session, bot, lector, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    bot.archivos["F1"] = JPEG
    lee(lector, (45500, "45.500", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, None, photo=[{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]))
    (gasto,) = gastos_vigentes(db_session)
    assert gasto.adjunto_url and (tmp_path / gasto.adjunto_url).read_bytes() == JPEG
    assert bot.a(PEDRO_TG)[0].startswith(f"Del recibo: total {pesos(45500)}")
    assert "No pude guardar la foto" not in bot.a(PEDRO_TG)[0]


def test_si_la_foto_no_se_puede_guardar_el_gasto_queda_y_se_dice(
    escenario, db_session, bot, lector, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))

    def sin_disco(self, viaje_id, gasto_id, file):
        raise OSError("disco lleno")

    monkeypatch.setattr(ViaticosService, "subir_foto", sin_disco)
    bot.archivos["F1"] = JPEG
    lee(lector, (45500, "45.500", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, None, photo=[{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]))
    (gasto,) = gastos_vigentes(db_session)
    assert gasto.adjunto_url is None
    assert bot.a(PEDRO_TG)[0].endswith("(No pude guardar la foto.)")


def test_si_todo_se_revierte_la_foto_no_queda_en_el_disco(
    escenario, db_session, bot, lector, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))

    def revienta(*a, **kw):
        raise RuntimeError("se cayó la base")

    monkeypatch.setattr(avisos, "avisos_de_gasto", revienta)
    bot.archivos["F1"] = JPEG
    lee(lector, (45500, "45.500", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, None, photo=[{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]))
    assert gastos_vigentes(db_session) == []
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
    assert not any(t.startswith("Anotado") or t.startswith("Del recibo") for t in bot.a(PEDRO_TG))


def test_el_pdf_del_recibo_se_anota_con_el_pdf(escenario, db_session, bot, lector, monkeypatch, tmp_path):
    """Un recibo de $230.000 se confirma antes de anotar; al contestar, el PDF se vuelve
    a bajar (antes de tomar los candados) y queda con el gasto."""
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    bot.archivos["P1"] = PDF
    lee(lector, (230000, "230.000", "reparacion_en_ruta", "llanta"))
    llega(mensaje(PEDRO_TG, None, document={"file_id": "P1", "file_unique_id": "UP", "file_size": len(PDF)}))
    m = pregunta_de(db_session)
    assert m.pregunta["clase"] == "confirmar_foto" and gastos_vigentes(db_session) == []

    llega(toque(PEDRO_TG, f"pq:{m.id.hex}:{m.n_pregunta}:0", message_id=1001))
    (gasto,) = gastos_vigentes(db_session)
    assert gasto.valor == Decimal("230000")
    assert gasto.adjunto_url.endswith(".pdf") and (tmp_path / gasto.adjunto_url).read_bytes() == PDF


# ================================================================== voz (U14)
def test_la_nota_de_voz_se_anota_diciendo_lo_que_entendio(escenario, db_session, bot, lector, monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "llave-falsa")
    monkeypatch.setattr(voz, "transcribir", lambda audio, mime, **kw: voz.Transcripcion("peaje doce mil quinientos", 4))
    bot.archivos["V1"] = b"o" * 100
    lee(lector, (12500, "doce mil quinientos", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, None, voice={"file_id": "V1", "file_unique_id": "UV", "duration": 4,
                                         "file_size": 100, "mime_type": "audio/ogg"}))
    (gasto,) = gastos_vigentes(db_session)
    assert gasto.valor == Decimal("12500")
    assert gasto.mensaje_original == textos.mensaje_original("voz", None, "peaje doce mil quinientos")
    assert bot.a(PEDRO_TG) == [textos.confirmacion_anotado(
        [textos.GastoTxt("peaje", 12500, hoy_colombia())],
        textos.Saldo(entregado=100000, gastado=12500, por_devolver=87500), "Quesera A", hoy_colombia(),
        clase="voz",
    )]
    (aviso,) = al_dueno(bot)
    assert "Mandó: nota de voz" in aviso["texto"]


# ============================================================ continuación
def test_la_cifra_escrita_contesta_cuanto_fue(escenario, db_session, bot, lector):
    """U3: a «¿Cuánto fue?» se contesta con la cifra, sin otra lectura."""
    lee(lector, (None, None, "comida", "almuerzo"), falta="valor")
    llega(mensaje(PEDRO_TG, "el almuerzo"))
    m = pregunta_de(db_session)
    assert m.pregunta["clase"] == "falta_dato"
    db_session.expire_all()
    assert escenario["vinculo"].pregunta_pendiente_id == m.id

    llega(mensaje(PEDRO_TG, "23 mil"))
    (gasto,) = gastos_vigentes(db_session)
    assert gasto.valor == Decimal("23000") and len(lector.llamadas) == 1
    # En «Ver mensaje» se ve de dónde salió la cifra
    assert gasto.mensaje_original == "el almuerzo / 23 mil"
    db_session.expire_all()
    assert db_session.get(TelegramMensaje, m.id).resultado == RESULTADO_ANOTADO
    assert escenario["vinculo"].pregunta_pendiente_id is None


def test_el_mensaje_que_completa_la_pregunta_reemplaza_al_anterior(escenario, db_session, bot, lector):
    lee(lector, (23000, "23 mil", "otro", "gasto"), falta="que_fue")
    llega(mensaje(PEDRO_TG, "23 mil"))
    anterior = pregunta_de(db_session)
    assert anterior.pregunta["clase"] == "falta_dato"

    lee(lector, (23000, "23 mil", "comida", "almuerzo"), completa_anterior=True)
    llega(mensaje(PEDRO_TG, "fue el almuerzo en Puerto Boyacá"))
    assert len(lector.llamadas) == 2
    (gasto,) = gastos_vigentes(db_session)
    viejo, nuevo = mensajes(db_session)
    assert viejo.resultado == RESULTADO_REEMPLAZADO
    assert (nuevo.resultado, nuevo.continua_de_id) == (RESULTADO_ANOTADO, viejo.id)
    assert gasto.valor == Decimal("23000")
    assert gasto.mensaje_original == "23 mil / fue el almuerzo en Puerto Boyacá"
    db_session.expire_all()
    assert escenario["vinculo"].pregunta_pendiente_id is None


# ======================================================= errores del servicio
def test_si_el_servicio_no_deja_anotar_se_dice_por_que(escenario, db_session, bot, lector, monkeypatch):
    def cerrado(self, viaje_id, payload, *, origen=None):
        raise BusinessError("El viaje ya está finalizado")

    monkeypatch.setattr(ViaticosService, "anotar_gasto", cerrado)
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (m,) = mensajes(db_session)
    assert (m.resultado, m.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_REGLA_SERVICIO)
    assert bot.a(PEDRO_TG) == [textos.no_lo_pude_anotar("El viaje ya está finalizado")]
    (aviso,) = al_dueno(bot)
    assert aviso["silencioso"] is False and "El viaje ya está finalizado" in aviso["texto"]
    assert len(db_session.scalars(select(Notificacion)).all()) == 1


# ================================================================ fin de viaje (U9)
def test_fin_de_viaje_al_conductor_y_al_dueno_una_sola_vez(escenario, db_session, bot, lector):
    lee(lector, tipo="fin_de_viaje")
    llega(mensaje(PEDRO_TG, "ya llegué, terminé el viaje"))
    llega(mensaje(PEDRO_TG, "terminé"))
    assert len(bot.a(PEDRO_TG)) == 2
    (aviso,) = al_dueno(bot)
    assert aviso["silencioso"] is False
    assert aviso["texto"] == textos.aviso_dueno_fin_de_viaje("Pedro Pérez", escenario["viaje"]["numero"], "Bogotá")
    assert len(db_session.scalars(select(TelegramAvisoViaje)).all()) == 1


def test_cuanto_me_queda_contesta_con_el_saldo(escenario, db_session, bot, lector):
    lee(lector, tipo="consulta_saldo")
    llega(mensaje(PEDRO_TG, "cuánta plata me queda pues"))
    assert bot.a(PEDRO_TG) == [procesador.texto_saldo(db_session, escenario["vinculo"])]
    assert gastos_vigentes(db_session) == []


# ================================================ Telegram falla después de anotar
def test_si_telegram_falla_despues_de_anotar_lo_manda_el_barrido(escenario, db_session, bot, lector):
    bot.falla_enviar = TelegramError("sendMessage", 502, "Bad Gateway")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (m,) = mensajes(db_session)
    assert m.resultado == RESULTADO_ANOTADO and m.avisos_pendientes is True
    assert len(gastos_vigentes(db_session)) == 1

    bot.falla_enviar = None
    assert "_tarea_avisos_pendientes" in [t.__name__ for t in procesador.tareas_barrido]
    # El barrido no le compite al hilo que lo acaba de guardar: lo toma pasados 2 minutos.
    luego = datetime.now(timezone.utc) + timedelta(minutes=3)
    with procesador.abrir_sesion() as s:
        avisos.tarea_avisos_pendientes(s, datetime.now(timezone.utc))
    assert bot.a(PEDRO_TG) == []
    with procesador.abrir_sesion() as s:
        avisos.tarea_avisos_pendientes(s, luego)
    assert bot.a(PEDRO_TG)[0].startswith("Anotado: almuerzo")
    assert len(al_dueno(bot)) == 1
    db_session.expire_all()
    assert db_session.get(TelegramMensaje, m.id).avisos_pendientes is False
    # Una segunda pasada no repite nada
    with procesador.abrir_sesion() as s:
        avisos.tarea_avisos_pendientes(s, luego + timedelta(minutes=3))
    assert len(bot.enviados) == 2


def test_el_mismo_update_procesado_otra_vez_no_anota_dos_veces(escenario, db_session, bot, lector):
    """Si el proceso se murió después de anotar y antes de cerrar el update, el barrido lo
    retoma: el anotador encuentra el mensaje ya guardado y no decide otra vez."""
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    datos = mensaje(PEDRO_TG, "almuerzo 15 mil")
    llega(datos)
    f = db_session.get(TelegramUpdate, (BOT_ID, datos["update_id"]))
    f.estado = UPDATE_PENDIENTE
    db_session.commit()
    procesador.procesar_update(BOT_ID, datos["update_id"])
    assert len(gastos_vigentes(db_session)) == 1 and len(mensajes(db_session)) == 1
    assert len(bot.a(PEDRO_TG)) == 1


# ================================================== las fotos van a R2 y se recuperan
class _R2EnMemoria:
    def __init__(self):
        self.objetos: dict[str, bytes] = {}
        self.borrados: list[str] = []

    def subir(self, *, clave, contenido, content_type):
        self.objetos[clave] = contenido

    def existe(self, clave):
        return clave in self.objetos

    def borrar(self, clave):
        self.borrados.append(clave)
        self.objetos.pop(clave, None)


def test_con_r2_la_foto_del_bot_va_a_r2_y_si_todo_se_revierte_se_borra_de_alla(
    escenario, db_session, bot, lector, monkeypatch, tmp_path
):
    from app.utils import files

    r2 = _R2EnMemoria()
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    monkeypatch.setattr(files, "r2_configurado", lambda: True)
    monkeypatch.setattr(files, "R2Client", lambda: r2)
    bot.archivos["F1"] = JPEG
    lee(lector, (45500, "45.500", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, None, photo=[{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]))
    (gasto,) = gastos_vigentes(db_session)
    assert r2.objetos == {gasto.adjunto_url: JPEG}
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []

    def revienta(*a, **kw):
        raise RuntimeError("se cayó la base")

    monkeypatch.setattr(avisos, "avisos_de_gasto", revienta)
    bot.archivos["F2"] = JPEG + b"1"
    lee(lector, (12000, "12.000", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, None, photo=[{"file_id": "F2", "file_unique_id": "U2", "file_size": len(JPEG) + 1}]))
    assert len(gastos_vigentes(db_session)) == 1
    assert len(r2.borrados) == 1 and list(r2.objetos) == [gasto.adjunto_url]


def test_recuperar_las_fotos_del_bot_que_se_perdieron_con_el_disco(
    escenario, db_session, bot, lector, monkeypatch, tmp_path
):
    """El disco de Render se borró: la foto del bot vuelve desde Telegram, con la MISMA
    ruta que ya tenía el gasto; lo subido a mano solo se cuenta."""
    from app.modules.telegram.recuperar_fotos import recuperar

    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    bot.archivos["F1"] = JPEG
    lee(lector, (45500, "45.500", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, None, photo=[{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]))
    (gasto,) = gastos_vigentes(db_session)
    ruta = gasto.adjunto_url
    # Una factura subida a mano a un mantenimiento, también perdida
    client, h = escenario["client"], escenario["h"]
    r = client.post(
        f"{API}/mantenimientos",
        json={"vehiculo_id": str(gasto.vehiculo_id), "fecha": "2026-07-10",
              "descripcion": "Cambio de aceite", "valor": "200000"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    r = client.post(f"{API}/mantenimientos/{r.json()['id']}/adjunto",
                    files={"file": ("f.pdf", b"%PDF", "application/pdf")}, headers=h)
    assert r.status_code == 200, r.text
    for archivo in [p for p in tmp_path.rglob("*") if p.is_file()]:
        archivo.unlink()  # el despliegue

    r2 = _R2EnMemoria()
    sin_hacer = recuperar(db_session, r2=r2, nuevo_cliente=lambda: bot, hacer=False)
    assert sin_hacer.por_recuperar == [ruta] and r2.objetos == {}
    assert sin_hacer.a_mano_perdidas == {"mantenimientos": 1}
    assert "se pueden recuperar: 1" in sin_hacer.texto(False)

    hecho = recuperar(db_session, r2=r2, nuevo_cliente=lambda: bot, hacer=True)
    assert hecho.recuperadas == [ruta]
    assert r2.objetos == {ruta: JPEG}
    # Otra vez: ya está, no se vuelve a bajar
    otra = recuperar(db_session, r2=r2, nuevo_cliente=lambda: bot, hacer=True)
    assert otra.recuperadas == [] and otra.ya_estaban == 1

    # Si Telegram ya no la entrega, se dice y no se sube nada
    r2b = _R2EnMemoria()
    del bot.archivos["F1"]

    def ya_no(file_id):
        raise TelegramError("getFile", 400, "wrong file_id")

    monkeypatch.setattr(bot, "archivo", ya_no)
    perdida = recuperar(db_session, r2=r2b, nuevo_cliente=lambda: bot, hacer=True)
    assert perdida.no_se_pudo == [ruta] and r2b.objetos == {}
