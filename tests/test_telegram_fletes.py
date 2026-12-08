"""FLETES POR EL BOT: EL CONDUCTOR LOS DICTA Y SE ANOTAN CON [ANOTAR].

El conductor escribe o dicta el flete («regreso: 200 cajas de tomate para Don Pedro a
3.000, a crédito»). El bot pregunta UNA cosa a la vez lo que falte (precio, ida o
regreso, cuál cliente, contado o crédito), muestra el resumen con [Anotar] [Corregir]
y solo con [Anotar] lo crea en el viaje en curso. El dueño recibe el aviso con
[Deshacer]; el conductor también puede deshacerlo (las mismas reglas del gasto).

Lo que se mide:
  · nada se guarda antes de [Anotar], y un segundo toque no lo anota dos veces;
  · el flete queda como si lo hubieran llenado en Lactis: sentido, cliente del
    directorio (o el ocasional de contado), productos, total exacto, contado o crédito;
  · a crédito solo un cliente del directorio (si no está, se ofrece de contado);
  · el queso de la casa va interno, a la tarifa del carro si no dice otra;
  · sin viaje en curso no se anota (no se guarda para después);
  · [Deshacer] quita el flete (y el abono automático del contado), y no lo deja quitar
    al conductor si el dueño ya le registró un abono.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.fechas import hoy_colombia
from app.modules.telegram import anotador, decision, gemini, lectura, textos
from app.modules.telegram.models import (
    MOTIVO_FLETE_SIN_VIAJE,
    MOTIVO_RESPONDIO_NO,
    MOTIVO_VARIOS_FLETES,
    PREGUNTA_FALTA_DATO,
    RESULTADO_ANOTADO,
    RESULTADO_DESHECHO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    TelegramVinculo,
)
from app.modules.transporte.models import ViajeServicio
from tests.conftest import auth_headers
from tests.test_telegram_anotar import escenario, mensajes  # noqa: F401
from tests.test_telegram_procesador import (  # noqa: F401 - bot y lector son fixtures
    DUENO_TG,
    PEDRO_TG,
    bot,
    lector,
    llega,
    mensaje,
    toque,
    vincular_conductor,
)
from tests.test_transporte import abonar, crear_cliente


# ---------------------------------------------------------------- ayudas
def producto(descripcion, unidad, cantidad, precio=None):
    return {"descripcion": descripcion, "unidad": unidad, "cantidad": cantidad, "precio_cop": precio,
            "precio_literal": None if precio is None else str(precio)}


def flete(*productos, cliente="Pedro Ramírez", sentido="regreso", pago="credito", queso_propio=False):
    return {"cliente": cliente, "queso_propio": queso_propio, "sentido": sentido, "pago": pago,
            "productos": list(productos)}


def lee(lector, *fletes, completa_anterior=False):
    lector.lectura = lectura.LecturaMensaje.model_validate({
        "tipo": "flete", "gastos": [], "fletes": list(fletes), "forma_pago": "no_dice",
        "falta": "nada", "completa_anterior": completa_anterior, "nota": None,
    })


def al_conductor(bot):
    return [e for e in bot.enviados if e["chat_id"] == PEDRO_TG]


def al_dueno(bot):
    return [e for e in bot.enviados if e["chat_id"] == DUENO_TG]


def botones(entrada):
    return [b for fila in (entrada["botones"] or []) for b in fila]


def tocar(bot, entrada, etiqueta, user_id=PEDRO_TG):
    (boton,) = [b for b in botones(entrada) if b["text"] == etiqueta]
    llega(toque(user_id, boton["callback_data"], message_id=1001 + bot.enviados.index(entrada)))


def fletes(db):
    db.expire_all()
    return db.scalars(select(ViajeServicio).where(ViajeServicio.deleted_at.is_(None))).all()


@pytest.fixture()
def con_clientes(escenario):
    h, client = escenario["h"], escenario["client"]
    escenario["pedro"] = crear_cliente(client, h, "Pedro Ramírez")
    return escenario


# ============================================================ camino completo
def test_el_resumen_se_anota_solo_con_anotar(con_clientes, db_session, bot, lector):
    viaje, vinculo = con_clientes["viaje"], con_clientes["vinculo"]
    lee(lector, flete(producto("tomate", "caja", 200, 3000)))
    llega(mensaje(PEDRO_TG, "regreso: 200 cajas de tomate para Don Pedro a 3.000, a crédito"))

    assert fletes(db_session) == []  # nada se guarda antes de [Anotar]
    (m,) = mensajes(db_session)
    assert m.resultado == RESULTADO_PREGUNTA
    (resumen,) = al_conductor(bot)
    assert resumen["texto"] == (
        f"Así entendí el flete del viaje #{viaje['numero']} (Bogotá):\n"
        "Regreso · Pedro Ramírez\n"
        "• 200 cajas de tomate a $3.000 la caja: $600.000\n"
        "Total: $600.000, a crédito (queda debiendo).\n"
        "¿Lo anoto?"
    )
    assert [b["text"] for b in botones(resumen)] == ["Anotar", "Corregir", "No lo anote"]

    tocar(bot, resumen, "Anotar")
    (f,) = fletes(db_session)
    assert (str(f.viaje_id), f.sentido, str(f.cliente_id)) == (viaje["id"], "regreso", con_clientes["pedro"]["id"])
    assert (f.valor_total, f.abonado, f.estado, f.es_interno) == (Decimal("600000"), 0, "pendiente", False)
    assert [(x.descripcion, x.unidad, x.cantidad, x.precio_unitario, x.valor) for x in f.lineas] == [
        ("tomate", "caja", Decimal("200"), Decimal("3000"), Decimal("600000"))
    ]
    assert f.created_by == vinculo.id
    assert f.observaciones.startswith("Por Telegram, Pedro Pérez: regreso: 200 cajas")
    (m,) = mensajes(db_session)
    assert (m.resultado, str(m.viaje_id)) == (RESULTADO_ANOTADO, viaje["id"])
    assert m.respuestas[anotador.RESPUESTA_FLETE_ANOTADO] == f.id.hex

    confirmacion = al_conductor(bot)[-1]
    assert confirmacion["texto"] == (
        f"Anotado el flete en el viaje #{viaje['numero']} (regreso): Pedro Ramírez, $600.000, "
        "a crédito (queda debiendo)."
    )
    assert [b["text"] for b in botones(confirmacion)] == ["Deshacer", "Ver en Lactis"]
    assert botones(confirmacion)[1]["url"].endswith(f"/transporte/viajes/{viaje['id']}")
    (aviso,) = al_dueno(bot)
    assert aviso["texto"].startswith(f"Pedro Pérez anotó un flete · viaje #{viaje['numero']} (regreso)")
    assert "• 200 cajas de tomate a $3.000 la caja: $600.000" in aviso["texto"]
    assert aviso["silencioso"] is True
    assert botones(aviso)[0]["callback_data"] == f"dz:{m.id.hex}"

    # Otro toque al mismo [Anotar]: ya quedó
    tocar(bot, resumen, "Anotar")
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert len(fletes(db_session)) == 1


def test_pregunta_lo_que_falta_una_cosa_a_la_vez(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 200), sentido="no_dice", pago="no_dice"))
    llega(mensaje(PEDRO_TG, "200 cajas de tomate para Don Pedro"))
    (precio,) = al_conductor(bot)
    assert precio["texto"].startswith("¿A cómo va la caja de tomate?") and precio["botones"] is None

    llega(mensaje(PEDRO_TG, "3500"))
    sentido = al_conductor(bot)[-1]
    assert sentido["texto"] == "¿El flete es de ida o de regreso?"
    tocar(bot, sentido, "Ida")
    pago = al_conductor(bot)[-1]
    assert pago["texto"] == "¿Pedro Ramírez ya pagó el flete o queda debiendo?"
    tocar(bot, pago, textos.BOTON_DE_CONTADO)
    resumen = al_conductor(bot)[-1]
    assert "Ida · Pedro Ramírez" in resumen["texto"]
    assert "• 200 cajas de tomate a $3.500 la caja: $700.000" in resumen["texto"]
    assert "Total: $700.000, pagado de contado." in resumen["texto"]
    assert fletes(db_session) == []

    tocar(bot, resumen, "Anotar")
    (f,) = fletes(db_session)
    assert (f.sentido, f.valor_total, f.abonado, f.estado) == ("ida", Decimal("700000"), Decimal("700000"), "pagada")
    assert len(f.abonos) == 1


def test_varios_productos_suman_exacto(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("queso costeño", "kg", 12.5, 1233), producto("papa", "bulto", 3, 20000)))
    llega(mensaje(PEDRO_TG, "12,5 kilos de queso a 1233 y 3 bultos de papa a 20 mil para Don Pedro, de regreso, fiado"))
    resumen = al_conductor(bot)[-1]
    # 12,5 × 1.233 = 15.412,50 y 3 × 20.000 = 60.000: el total es la suma exacta
    assert "• 12,5 kilos de queso costeño a $1.233 el kilo: $15.412,50" in resumen["texto"]
    assert "• 3 bultos de papa a $20.000 el bulto: $60.000" in resumen["texto"]
    assert "Total: $75.412,50" in resumen["texto"]
    tocar(bot, resumen, "Anotar")
    (f,) = fletes(db_session)
    assert f.valor_total == Decimal("75412.50") == sum(x.valor for x in f.lineas)


# ===================================================================== clientes
def test_ocasional_a_credito_se_ofrece_de_contado(escenario, db_session, bot, lector):
    lee(lector, flete(producto("yuca", "bulto", 10, 15000), cliente="Don Rafa"))
    llega(mensaje(PEDRO_TG, "10 bultos de yuca a 15 mil para Don Rafa, fiado, de regreso"))
    pregunta = al_conductor(bot)[-1]
    assert pregunta["texto"].startswith("«Don Rafa» no está en sus clientes de Lactis")
    tocar(bot, pregunta, textos.BOTON_SI_DE_CONTADO)
    resumen = al_conductor(bot)[-1]
    assert "Regreso · Don Rafa (no está en sus clientes de Lactis)" in resumen["texto"]
    assert "pagado de contado" in resumen["texto"]
    tocar(bot, resumen, "Anotar")
    (f,) = fletes(db_session)
    assert (f.cliente_id, f.cliente_nombre, f.estado) == (None, "Don Rafa", "pagada")


def test_ocasional_a_credito_no_lo_anote(escenario, db_session, bot, lector):
    lee(lector, flete(producto("yuca", "bulto", 10, 15000), cliente="Don Rafa"))
    llega(mensaje(PEDRO_TG, "10 bultos de yuca a 15 mil para Don Rafa, fiado, de regreso"))
    tocar(bot, al_conductor(bot)[-1], textos.BOTON_NO_LO_ANOTE)
    (m,) = mensajes(db_session)
    assert (m.resultado, m.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_RESPONDIO_NO)
    assert al_conductor(bot)[-1]["texto"] == textos.no_lo_anote()
    assert fletes(db_session) == []


def test_varios_clientes_parecidos_pregunta_cual(escenario, db_session, bot, lector):
    h, client = escenario["h"], escenario["client"]
    crear_cliente(client, h, "Pedro Ramírez")
    gomez = crear_cliente(client, h, "Pedro Gómez")
    lee(lector, flete(producto("tomate", "caja", 10, 3000), cliente="Pedro"))
    llega(mensaje(PEDRO_TG, "10 cajas de tomate para Pedro a 3000, regreso, crédito"))
    pregunta = al_conductor(bot)[-1]
    assert pregunta["texto"] == "¿Cuál de sus clientes es «Pedro»?"
    assert [b["text"] for b in botones(pregunta)] == ["Pedro Gómez", "Pedro Ramírez", "Otro: Pedro"]
    tocar(bot, pregunta, "Pedro Gómez")
    tocar(bot, al_conductor(bot)[-1], "Anotar")
    (f,) = fletes(db_session)
    assert str(f.cliente_id) == gomez["id"]


# ========================================================== queso de la casa
def test_el_queso_de_la_casa_va_interno_a_la_tarifa_del_carro(escenario, db_session, bot, lector):
    lee(lector, flete(producto("queso", "kg", 800), cliente=None, sentido="ida", pago="no_dice", queso_propio=True))
    llega(mensaje(PEDRO_TG, "van 800 kilos de queso de la casa"))
    resumen = al_conductor(bot)[-1]
    assert "Ida · Queso de la casa (no se le cobra a nadie)" in resumen["texto"]
    assert "• 800 kilos de queso a $1.200 el kilo: $960.000" in resumen["texto"]
    assert "(a la tarifa por kilo del carro)" in resumen["texto"]
    tocar(bot, resumen, "Anotar")
    (f,) = fletes(db_session)
    assert (f.es_interno, f.estado, f.kilos, f.tarifa_kilo, f.valor_total) == (
        True, "interno", Decimal("800"), Decimal("1200"), Decimal("960000")
    )
    assert f.cliente_id is None and f.cliente_nombre is None


# ================================================================ sin anotar
def test_sin_viaje_en_curso_no_se_anota(base_datos, db_session, bot, lector):
    vincular_conductor(db_session, base_datos["empresa_a"])
    lee(lector, flete(producto("tomate", "caja", 200, 3000)))
    llega(mensaje(PEDRO_TG, "200 cajas de tomate para Don Pedro a 3.000"))
    (m,) = mensajes(db_session)
    assert (m.resultado, m.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_FLETE_SIN_VIAJE)
    assert al_conductor(bot)[-1]["texto"] == textos.flete_sin_viaje()
    assert fletes(db_session) == []


def test_fletes_de_dos_clientes_piden_uno_por_mensaje(escenario, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 1, 1000)), flete(producto("papa", "bulto", 1, 1000), cliente="Rosa"))
    llega(mensaje(PEDRO_TG, "tomate para Don Pedro y papa para Rosa"))
    (m,) = mensajes(db_session)
    assert (m.resultado, m.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_VARIOS_FLETES)
    assert fletes(db_session) == []


def test_corregir_pide_lo_que_cambia_y_no_anota(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 200, 3000)))
    llega(mensaje(PEDRO_TG, "regreso: 200 cajas de tomate para Don Pedro a 3.000, a crédito"))
    tocar(bot, al_conductor(bot)[-1], "Corregir")
    assert al_conductor(bot)[-1]["texto"] == textos.flete_corregir()
    (m,) = mensajes(db_session)
    assert (m.resultado, m.pregunta["clase"]) == (RESULTADO_PREGUNTA, PREGUNTA_FALTA_DATO)
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, con_clientes["vinculo"].id).pregunta_pendiente_id == m.id
    assert fletes(db_session) == []


# =================================================================== Deshacer
def anotar_de_contado(bot, lector):
    lee(lector, flete(producto("tomate", "caja", 200, 3000), pago="contado"))
    llega(mensaje(PEDRO_TG, "regreso: 200 cajas de tomate para Don Pedro a 3.000, ya pagó"))
    tocar(bot, al_conductor(bot)[-1], "Anotar")


def test_el_conductor_deshace_su_flete_de_contado(con_clientes, db_session, bot, lector):
    anotar_de_contado(bot, lector)
    assert len(fletes(db_session)) == 1
    confirmacion = al_conductor(bot)[-1]
    tocar(bot, confirmacion, "Deshacer")
    (m,) = mensajes(db_session)
    seguro = f"dz2:{m.id.hex}"
    llega(toque(PEDRO_TG, seguro, message_id=1001 + bot.enviados.index(confirmacion)))
    assert bot.callbacks[-1]["texto"] == textos.deshacer_flete_listo_conductor()
    assert fletes(db_session) == []
    (m,) = mensajes(db_session)
    assert (m.resultado, m.deshecho_por) == (RESULTADO_DESHECHO, "Pedro Pérez")
    assert any("DESHECHO por Pedro Pérez" in e["texto"] for e in bot.ediciones if "texto" in e)


def test_el_dueno_deshace_y_le_avisa_al_conductor(con_clientes, db_session, bot, lector):
    anotar_de_contado(bot, lector)
    (aviso,) = al_dueno(bot)
    (m,) = mensajes(db_session)
    llega(toque(DUENO_TG, f"dz2:{m.id.hex}", message_id=1001 + bot.enviados.index(aviso)))
    assert bot.callbacks[-1]["texto"] == textos.deshacer_listo()
    assert fletes(db_session) == []
    viaje = con_clientes["viaje"]
    assert al_conductor(bot)[-1]["texto"] == (
        f"Admin.A Prueba quitó el flete de Pedro Ramírez por $600.000 del viaje #{viaje['numero']}."
    )


def test_con_un_abono_del_dueno_el_conductor_ya_no_lo_quita(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 200, 3000)))
    llega(mensaje(PEDRO_TG, "regreso: 200 cajas de tomate para Don Pedro a 3.000, a crédito"))
    tocar(bot, al_conductor(bot)[-1], "Anotar")
    (f,) = fletes(db_session)
    r = abonar(con_clientes["client"], con_clientes["h"], str(f.id), fecha=hoy_colombia().isoformat(),
               valor="100000")
    assert r.status_code in (200, 201), r.text
    (m,) = mensajes(db_session)
    llega(toque(PEDRO_TG, f"dz2:{m.id.hex}"))
    assert bot.callbacks[-1]["texto"] == textos.conductor_no_puede_deshacer()
    assert len(fletes(db_session)) == 1


# ============================================================== piezas puras
def test_cantidades_y_renglones():
    assert textos.cantidad_txt(Decimal("200")) == "200"
    assert textos.cantidad_txt(Decimal("1500")) == "1.500"
    assert textos.cantidad_txt(Decimal("12.50")) == "12,5"
    linea = textos.LineaFleteTxt("tomate", "caja", Decimal("1"), Decimal("3000"), Decimal("3000"))
    assert textos.linea_flete(linea) == "1 caja de tomate a $3.000 la caja: $3.000"
    fijo = textos.LineaFleteTxt("200 cajas de tomate", "fijo", Decimal("1"), Decimal("600000"), Decimal("600000"))
    assert textos.linea_flete(fijo) == "200 cajas de tomate: $600.000"
    assert textos.flete_pregunta_cantidad("tomate", "caja") == "¿Cuántas cajas de tomate lleva?"


def test_una_lectura_guardada_sin_fletes_sigue_sirviendo():
    vieja = {"tipo": "gastos", "gastos": [], "forma_pago": "no_dice", "falta": "nada",
             "completa_anterior": False, "nota": None}
    assert lectura.LecturaMensaje.model_validate(vieja).fletes == []
    assert decision.lectura_desde(vieja).fletes == ()


def test_el_esquema_y_el_modelo_de_fletes_cuadran():
    props = lectura.ESQUEMA_LECTURA["properties"]
    assert "flete" in props["tipo"]["enum"]
    item = props["fletes"]["items"]
    assert set(item["properties"]) == set(lectura.FleteLeido.model_fields) == set(item["required"])
    prod = item["properties"]["productos"]["items"]
    assert set(prod["properties"]) == set(lectura.ProductoLeido.model_fields) == set(prod["required"])
    g = gemini.esquema_gemini(lectura.ESQUEMA_LECTURA)
    assert g["properties"]["fletes"]["items"]["properties"]["cliente"]["nullable"] is True


# ================================================== lo que encontró la revisión
def lee_gasto(lector, valor, concepto, completa_anterior=False):
    lector.lectura = lectura.LecturaMensaje.model_validate({
        "tipo": "gastos", "fletes": [], "forma_pago": "no_dice", "falta": "nada",
        "completa_anterior": completa_anterior, "nota": None,
        "gastos": [{"valor_cop": valor, "valor_literal": str(valor), "categoria": "peaje",
                    "concepto": concepto, "lugar": None, "fecha": None, "forma_pago": "no_dice"}],
    })


def test_un_nombre_que_solo_se_parece_se_pregunta(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 10, 3000), cliente="Don Pedro"))
    llega(mensaje(PEDRO_TG, "10 cajas de tomate para Don Pedro a 3000, regreso, crédito"))
    pregunta = al_conductor(bot)[-1]
    assert pregunta["texto"] == "¿Cuál de sus clientes es «Don Pedro»?"
    assert [b["text"] for b in botones(pregunta)] == ["Pedro Ramírez", "Otro: Don Pedro"]
    tocar(bot, pregunta, "Otro: Don Pedro")
    # Ocasional a crédito: se ofrece de contado
    assert al_conductor(bot)[-1]["texto"].startswith("«Don Pedro» no está en sus clientes")


def test_corregir_no_vuelve_a_preguntar_lo_de_los_botones(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 200, 3000), sentido="no_dice", pago="no_dice"))
    llega(mensaje(PEDRO_TG, "200 cajas de tomate para Pedro Ramírez a 3000"))
    tocar(bot, al_conductor(bot)[-1], "Ida")
    tocar(bot, al_conductor(bot)[-1], textos.BOTON_A_CREDITO)
    tocar(bot, al_conductor(bot)[-1], "Corregir")
    # La corrección se lee con lo que ya se sabía (botones incluidos)…
    lee(lector, flete(producto("tomate", "caja", 250, 3000), sentido="no_dice", pago="no_dice"),
        completa_anterior=True)
    llega(mensaje(PEDRO_TG, "no, son 250 cajas"))
    leido = str(lector.llamadas[-1])
    assert "Flete hasta ahora: cliente Pedro Ramírez; de ida; a crédito; tomate: 200 caja a 3000 pesos" in leido
    # …y va directo al resumen, sin volver a preguntar ida/regreso ni contado/crédito
    resumen = al_conductor(bot)[-1]
    assert resumen["texto"].startswith("Así entendí el flete")
    assert "Ida · Pedro Ramírez" in resumen["texto"] and "$750.000, a crédito" in resumen["texto"]
    tocar(bot, resumen, "Anotar")
    (f,) = fletes(db_session)
    assert (f.sentido, f.valor_total) == ("ida", Decimal("750000"))


def test_el_precio_escrito_solo_no_se_pierde_en_la_continuacion(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 200), sentido="regreso", pago="credito"))
    llega(mensaje(PEDRO_TG, "200 cajas de tomate para Pedro Ramírez, regreso, crédito"))
    llega(mensaje(PEDRO_TG, "3000"))  # contesta «¿A cómo va la caja?» con la cifra sola
    tocar(bot, al_conductor(bot)[-1], "Corregir")
    lee(lector, flete(producto("tomate", "caja", 200, 3000), sentido="ida", pago="credito"),
        completa_anterior=True)
    llega(mensaje(PEDRO_TG, "es de ida"))
    assert "tomate: 200 caja a 3000 pesos" in str(lector.llamadas[-1])
    resumen = al_conductor(bot)[-1]
    assert "Ida · Pedro Ramírez" in resumen["texto"] and "Total: $600.000" in resumen["texto"]


def test_un_gasto_mientras_el_flete_espera_no_borra_el_flete(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 200)))
    llega(mensaje(PEDRO_TG, "200 cajas de tomate para Pedro Ramírez, regreso, crédito"))
    (pendiente,) = mensajes(db_session)
    lee_gasto(lector, 12500, "peaje", completa_anterior=True)
    llega(mensaje(PEDRO_TG, "peaje 12500 en la vía"))
    db_session.expire_all()
    viejo = next(m for m in mensajes(db_session) if m.id == pendiente.id)
    assert viejo.resultado == RESULTADO_PREGUNTA  # la pregunta del flete sigue abierta
    nuevo = next(m for m in mensajes(db_session) if m.id != pendiente.id)
    assert (nuevo.resultado, nuevo.continua_de_id) == (RESULTADO_ANOTADO, None)


def test_palabras_de_botones_dentro_de_un_gasto_no_contestan(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 200, 3000), sentido="no_dice"))
    llega(mensaje(PEDRO_TG, "200 cajas de tomate para Pedro Ramírez a 3000, crédito"))
    assert al_conductor(bot)[-1]["texto"] == "¿El flete es de ida o de regreso?"
    lee_gasto(lector, 10500, "peaje")
    llega(mensaje(PEDRO_TG, "peaje de regreso 10500"))
    (pendiente, gasto) = mensajes(db_session)
    assert pendiente.resultado == RESULTADO_PREGUNTA and "sentido" not in (pendiente.respuestas or {})
    assert gasto.resultado == RESULTADO_ANOTADO
    # Y la palabra sola sí contesta
    llega(mensaje(PEDRO_TG, "de regreso"))
    db_session.expire_all()
    assert db_session.get(type(pendiente), pendiente.id).respuestas["sentido"] == "regreso"


def test_no_lo_anote_en_el_resumen(con_clientes, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 200, 3000)))
    llega(mensaje(PEDRO_TG, "200 cajas de tomate para Pedro Ramírez a 3000, regreso, crédito"))
    tocar(bot, al_conductor(bot)[-1], textos.BOTON_NO_LO_ANOTE)
    (m,) = mensajes(db_session)
    assert (m.resultado, m.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_RESPONDIO_NO)
    assert fletes(db_session) == []


def test_si_algo_cambio_antes_de_anotar_muestra_el_resumen_otra_vez(escenario, db_session, bot, lector):
    from app.modules.transporte.models import Vehiculo

    lee(lector, flete(producto("queso", "kg", 800), cliente=None, sentido="ida", queso_propio=True))
    llega(mensaje(PEDRO_TG, "van 800 kilos de queso de la casa"))
    resumen = al_conductor(bot)[-1]
    assert "$960.000" in resumen["texto"]
    vehiculo = db_session.scalars(select(Vehiculo)).one()
    vehiculo.tarifa_kilo = Decimal("1500")
    db_session.commit()
    tocar(bot, resumen, "Anotar")
    assert fletes(db_session) == []  # no anota algo distinto de lo que vio
    otra = al_conductor(bot)[-1]
    assert otra["texto"].startswith("Algo cambió desde el resumen anterior.")
    assert "$1.200.000" in otra["texto"]
    tocar(bot, otra, "Anotar")
    (f,) = fletes(db_session)
    assert f.valor_total == Decimal("1200000")


def test_cifras_fuera_de_lo_que_acepta_lactis_se_preguntan(escenario, db_session, bot, lector):
    lee(lector, flete(producto("tomate", "caja", 1e30, 3000)))
    llega(mensaje(PEDRO_TG, "un montón de cajas"))
    assert al_conductor(bot)[-1]["texto"] == "¿Cuántas cajas de tomate lleva?"
    lee(lector, flete(producto("tomate", "caja", 9_000_000_000, 900_000)))
    llega(mensaje(PEDRO_TG, "otra cosa"))
    assert al_conductor(bot)[-1]["texto"] == textos.flete_cifra_muy_grande()
    assert fletes(db_session) == []
