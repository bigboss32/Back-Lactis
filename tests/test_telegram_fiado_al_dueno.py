"""LO FIADO LE LLEGA AL DUEÑO CON LA FOTO Y CON UN BOTÓN PARA ANOTARLO.

Yeffer mandó la foto de un recibo de diésel con «X pagar». El bot hizo bien en no
anotarlo (quedó fiado), pero al dueño solo le llegó «foto del recibo con el texto
"X pagar"»: no veía el recibo y tenía que pedírselo al chofer para anotarlo a mano.

Lo que se mide:
  · el mensaje del conductor (foto, PDF, voz) va copiado al dueño JUSTO antes del aviso;
    un texto no, porque el aviso ya lo cita;
  · si todo lo que se le pasa quedó fiado y tiene valor, el aviso trae [Anotar fiado en
    #N a …]; «lo pagó otra persona» o un fiado sin valor no lo traen;
  · el toque lo anota en ese viaje como fiado (pagado_por='proveedor', a nombre de
    «Proveedor en <lugar>»: el bot no sabe quién fió y lo dice), con la foto de soporte, a nombre del dueño, sin tocar los viáticos del
    conductor ni quedar en su «Deshacer»; un segundo toque no lo anota otra vez;
  · quien solo consulta no recibe el botón y si lo toca no anota nada;
  · si la copia de la foto falla, el aviso de texto sale igual.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.modules.telegram import anotador, avisos, lectura, textos
from app.modules.telegram.models import MOTIVO_FIADO_O_PAGO_OTRO, RESULTADO_ANOTADO, RESULTADO_REENVIADO
from app.modules.telegram.models import TelegramMensaje
from app.modules.transporte.models import PAGADOR_PROVEEDOR, PAGADOR_VIATICOS
from tests.conftest import auth_headers
from tests.test_telegram_anotar import aviso_id, escenario, gastos_vigentes, mensajes  # noqa: F401
from tests.test_telegram_procesador import (  # noqa: F401 - bot y lector son fixtures
    DUENO_TG,
    JPEG,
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


def lee(lector, *gastos, forma_pago="no_dice"):
    """Cada gasto: (valor, categoría, concepto, lugar, forma de pago)."""
    lector.lectura = lectura.LecturaMensaje.model_validate({
        "tipo": "gastos", "forma_pago": forma_pago, "falta": "nada", "completa_anterior": False, "nota": None,
        "gastos": [
            {"valor_cop": v, "valor_literal": str(v) if v else None, "categoria": cat, "concepto": c,
             "lugar": lugar, "fecha": None, "forma_pago": forma}
            for v, cat, c, lugar, forma in gastos
        ],
    })


def foto(file_id="F1", caption="X pagar"):
    return mensaje(PEDRO_TG, None, caption=caption,
                   photo=[{"file_id": file_id, "file_unique_id": f"U{file_id}", "file_size": len(JPEG)}])


def avisos_al_dueno(bot):
    return [e for e in bot.enviados if e["chat_id"] == DUENO_TG]


@pytest.fixture()
def disco(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    return tmp_path


def test_el_fiado_de_la_foto_llega_con_la_foto_y_se_anota_con_un_toque(escenario, db_session, bot, lector, disco):
    viaje = escenario["viaje"]
    bot.archivos["F1"] = JPEG
    lee(lector, (335006, "combustible", "diésel", "EDS La Esperanza", "fiado"))
    llega(foto())

    (m,) = mensajes(db_session)
    assert (m.resultado, m.motivo) == (RESULTADO_REENVIADO, MOTIVO_FIADO_O_PAGO_OTRO)
    assert gastos_vigentes(db_session) == []
    # La foto del recibo va copiada justo antes del aviso
    (aviso,) = avisos_al_dueno(bot)
    (copia,) = bot.copias
    assert (copia["chat_id"], copia["de_chat_id"], copia["message_id"]) == (DUENO_TG, PEDRO_TG, m.telegram_message_id)
    assert copia["antes_de"] == bot.enviados.index(aviso)
    assert copia["silencioso"] is False
    # …y el aviso trae el botón del viaje en curso del conductor
    assert "Si quedó fiado, toque el viaje" in aviso["texto"]
    (boton,) = aviso["botones"][0]
    assert boton["text"] == textos.boton_anotar_fiado(viaje["numero"], viaje["destino"])
    assert boton["callback_data"].startswith(f"af:{m.id.hex}:") and len(boton["callback_data"]) <= 64

    llega(toque(DUENO_TG, boton["callback_data"], message_id=aviso_id(bot, aviso)))
    (gasto,) = gastos_vigentes(db_session)
    assert str(gasto.viaje_id) == viaje["id"]
    assert (gasto.pagado_por, gasto.pagado_por_nombre) == (PAGADOR_PROVEEDOR, "Proveedor en EDS La Esperanza")
    assert (gasto.categoria, gasto.valor) == ("combustible", Decimal("335006"))
    assert gasto.created_by == escenario["dueno"].usuario_id
    # No queda en el mensaje: el «Deshacer» del conductor no lo toca
    assert gasto.telegram_mensaje_id is None
    assert (disco / gasto.adjunto_url).read_bytes() == JPEG
    # Los viáticos del conductor no cambian: él no puso esa plata
    r = escenario["client"].get(f"/api/v1/transporte/viajes/{viaje['id']}/viaticos", headers=escenario["h"])
    assert r.status_code == 200, r.text
    assert Decimal(str(r.json()["gastado"])) == 0
    assert bot.ediciones[-1]["texto"].endswith(
        f"Admin.A Prueba lo anotó como fiado en el viaje #{viaje['numero']}, a nombre de "
        "«Proveedor en EDS La Esperanza». Si sabe quién lo fió, cambie ese nombre en Lactis."
    )
    assert bot.ediciones[-1]["message_id"] == aviso_id(bot, aviso)

    # Otro toque (o el de otro dueño): ya quedó, no se anota dos veces
    llega(toque(DUENO_TG, boton["callback_data"]))
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert len(gastos_vigentes(db_session)) == 1


def test_sin_lugar_queda_a_un_proveedor_sin_nombre(escenario, db_session, bot, lector, disco):
    lee(lector, (80000, "peaje", "peaje", None, "fiado"))
    llega(mensaje(PEDRO_TG, "peaje 80 mil quedó debiendo"))
    assert bot.copias == []  # un texto no se copia: el aviso ya lo cita
    (aviso,) = avisos_al_dueno(bot)
    (boton,) = aviso["botones"][0]
    llega(toque(DUENO_TG, boton["callback_data"], message_id=aviso_id(bot, aviso)))
    (gasto,) = gastos_vigentes(db_session)
    assert (gasto.pagado_por_nombre, gasto.categoria) == (textos.PROVEEDOR_SIN_NOMBRE, "peajes")
    assert f"a nombre de «{textos.PROVEEDOR_SIN_NOMBRE}»" in bot.ediciones[-1]["texto"]


@pytest.mark.parametrize("gasto", [
    (300000, "combustible", "ACPM", None, "lo_pago_otro"),  # no se sabe a quién se le debe
    (None, "combustible", "ACPM", None, "fiado"),  # sin valor: el bot no inventa la cifra
])
def test_sin_boton_si_no_es_un_fiado_con_valor(escenario, db_session, bot, lector, disco, gasto):
    bot.archivos["F1"] = JPEG
    lee(lector, gasto)
    llega(foto())
    (m,) = mensajes(db_session)
    assert m.motivo == MOTIVO_FIADO_O_PAGO_OTRO
    (aviso,) = avisos_al_dueno(bot)
    assert aviso["botones"] is None and "toque el viaje" not in aviso["texto"]
    assert len(bot.copias) == 1  # la foto sí le llega
    llega(toque(DUENO_TG, f"af:{m.id.hex}:{anotador.corto(m.vinculo_id)}"))
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert gastos_vigentes(db_session) == []


def test_el_que_solo_consulta_ve_la_foto_pero_no_anota(client, base_datos, db_session, bot, lector, disco):
    from tests.test_telegram_vinculos import usuario_con_rol

    vincular_conductor(db_session, base_datos["empresa_a"])
    consulta = usuario_con_rol(db_session, base_datos["empresa_a"], "Consulta", "solo.mira")
    vincular_dueno(db_session, base_datos["empresa_a"], consulta)
    viaje = viaje_con_viaticos(client, auth_headers(client, "admin.a"), "100000")
    bot.archivos["F1"] = JPEG
    lee(lector, (335006, "combustible", "diésel", "EDS", "fiado"))
    llega(foto())
    (m,) = mensajes(db_session)
    (aviso,) = avisos_al_dueno(bot)
    assert aviso["botones"] is None and "toque el viaje" not in aviso["texto"]
    assert len(bot.copias) == 1
    from uuid import UUID

    llega(toque(DUENO_TG, f"af:{m.id.hex}:{anotador.corto(UUID(viaje['id']))}"))
    assert bot.callbacks[-1]["texto"] == textos.no_puede_anotar() and bot.callbacks[-1]["alerta"] is True
    assert gastos_vigentes(db_session) == []


def test_mezclado_lo_demas_se_anota_y_lo_fiado_tiene_su_boton(escenario, db_session, bot, lector, disco):
    viaje = escenario["viaje"]
    lee(lector, (15000, "comida", "almuerzo", None, "no_dice"),
        (800000, "combustible", "ACPM", "Terpel", "fiado"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil y el ACPM 800 mil quedó fiado en la Terpel"))
    (m,) = mensajes(db_session)
    assert m.resultado == RESULTADO_ANOTADO
    (almuerzo,) = gastos_vigentes(db_session)
    fiado = [e for e in avisos_al_dueno(bot) if e["botones"] and e["botones"][0][0]["callback_data"].startswith("af:")]
    (aviso,) = fiado
    assert "ACPM $800.000" in aviso["texto"] and "Si quedó fiado, toque el viaje" in aviso["texto"]
    (boton,) = aviso["botones"][0]
    assert boton["text"] == textos.boton_anotar_fiado(viaje["numero"], viaje["destino"])

    llega(toque(DUENO_TG, boton["callback_data"], message_id=aviso_id(bot, aviso)))
    gastos = gastos_vigentes(db_session)
    assert len(gastos) == 2
    acpm = next(g for g in gastos if g.id != almuerzo.id)
    assert (acpm.pagado_por, acpm.pagado_por_nombre, acpm.valor) == (PAGADOR_PROVEEDOR, "Proveedor en Terpel", Decimal("800000"))
    assert almuerzo.pagado_por == PAGADOR_VIATICOS
    # El «Deshacer» del conductor va por mensaje: solo ve el almuerzo
    assert [g.id for g in anotador._gastos_del_mensaje(db_session, m.id)] == [almuerzo.id]
    # Solo se marcó el aviso del fiado, no el del almuerzo anotado
    db_session.expire_all()
    marcados = [e for e in db_session.get(TelegramMensaje, m.id).avisos if "lo anotó como fiado" in e["texto"]]
    assert [e["clave"] for e in marcados] == [avisos.CLAVE_AVISO_FIADO]


def test_si_la_copia_de_la_foto_falla_el_aviso_sale_igual(escenario, db_session, bot, lector, disco, monkeypatch):
    def revienta(*a, **kw):
        raise RuntimeError("sin copyMessage")

    monkeypatch.setattr(bot, "copiar", revienta)
    bot.archivos["F1"] = JPEG
    lee(lector, (335006, "combustible", "diésel", "EDS", "fiado"))
    llega(foto())
    (aviso,) = avisos_al_dueno(bot)
    assert aviso["texto"].startswith(textos.PIDE_ACCION) and aviso["botones"]
    (m,) = mensajes(db_session)
    copia = next(e for e in m.avisos if e["clave"] == avisos.CLAVE_COPIA)
    assert copia["error"] and copia["message_id"] is None
    assert m.avisos_pendientes is False


def test_en_un_viaje_finalizado_no_lo_anota_y_lo_dice(escenario, db_session, bot, lector, disco):
    from app.modules.transporte.models import ESTADO_VIAJE_FINALIZADO, Viaje
    from uuid import UUID

    lee(lector, (80000, "peaje", "peaje", "Peaje Vizcaína", "fiado"))
    llega(mensaje(PEDRO_TG, "peaje 80 mil fiado"))
    (aviso,) = avisos_al_dueno(bot)
    (boton,) = aviso["botones"][0]
    viaje = db_session.get(Viaje, UUID(escenario["viaje"]["id"]))
    viaje.estado = ESTADO_VIAJE_FINALIZADO
    db_session.commit()
    llega(toque(DUENO_TG, boton["callback_data"]))
    assert bot.callbacks[-1]["alerta"] is True and "finalizado" in bot.callbacks[-1]["texto"]
    assert gastos_vigentes(db_session) == []
    db_session.expire_all()
    assert not (db_session.scalars(select(TelegramMensaje)).one().respuestas or {}).get("fiado_anotado")


# ============================================ el dueño que maneja (o prueba) su propio camión
@pytest.fixture()
def dueno_que_maneja(client, base_datos, db_session, bot, lector):
    """El mismo Telegram es conductor y dueño (admin) de la empresa: el aviso de dueño no
    se le manda a él mismo (lo mandó él)."""
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"], telegram_user_id=PEDRO_TG)
    return viaje_con_viaticos(client, auth_headers(client, "admin.a"), "100000")


def test_el_dueno_que_manda_su_fiado_recibe_el_boton_en_la_respuesta(dueno_que_maneja, db_session, bot, lector, disco):
    viaje = dueno_que_maneja
    bot.archivos["F1"] = JPEG
    lee(lector, (335006, "combustible", "diésel", "EDS La Esperanza", "fiado"))
    llega(foto(caption="Se queda debiendo"))

    assert bot.copias == []  # su propia foto no se le copia
    (respuesta,) = [e for e in bot.enviados if e["chat_id"] == PEDRO_TG]
    assert respuesta["texto"] == textos.fiado_lo_anota_usted()
    (boton,) = respuesta["botones"][0]
    assert boton["text"] == textos.boton_anotar_fiado(viaje["numero"], viaje["destino"])

    llega(toque(PEDRO_TG, boton["callback_data"], message_id=aviso_id(bot, respuesta)))
    (gasto,) = gastos_vigentes(db_session)
    assert (gasto.pagado_por, gasto.pagado_por_nombre) == (PAGADOR_PROVEEDOR, "Proveedor en EDS La Esperanza")
    assert bot.ediciones[-1]["message_id"] == aviso_id(bot, respuesta)
    assert "lo anotó como fiado en el viaje" in bot.ediciones[-1]["texto"]


def test_el_dueno_que_manda_un_mezclado_recibe_el_boton_del_fiado(dueno_que_maneja, db_session, bot, lector, disco):
    lee(lector, (15000, "comida", "almuerzo", None, "no_dice"),
        (800000, "combustible", "ACPM", "Terpel", "fiado"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil y el ACPM 800 mil quedó fiado en la Terpel"))

    confirmacion, propio = [e for e in bot.enviados if e["chat_id"] == PEDRO_TG]
    assert textos.fiados_aparte([("ACPM", 800000)], usted_anota=True) in confirmacion["texto"]
    assert propio["texto"] == textos.fiado_lo_anota_usted()
    (boton,) = propio["botones"][0]
    llega(toque(PEDRO_TG, boton["callback_data"], message_id=aviso_id(bot, propio)))
    assert len(gastos_vigentes(db_session)) == 2
    assert bot.ediciones[-1]["message_id"] == aviso_id(bot, propio)


def test_el_conductor_que_no_es_dueno_sigue_sin_boton(escenario, db_session, bot, lector, disco):
    lee(lector, (80000, "peaje", "peaje", None, "fiado"))
    llega(mensaje(PEDRO_TG, "peaje 80 mil quedó debiendo"))
    (respuesta,) = [e for e in bot.enviados if e["chat_id"] == PEDRO_TG]
    assert respuesta["texto"] == textos.fiado_o_pago_otro() and not respuesta["botones"]
