"""Invitados a los avisos: el dueño agrega, desde «Sus avisos», a personas SIN usuario de
Lactis (el contador, un socio, la familia) para que reciban en su Telegram los avisos de
los gastos anotados.

Lo que se cuida:
- el enlace es de un solo uso, vence, se puede anular, y uno nuevo con el mismo nombre
  anula el anterior; hay un tope de invitados por empresa;
- invitar pide `transporte:editar`, quitar pide `eliminar`, cambiar sus avisos `editar`;
- al abrir el enlace a los dueños se les cuenta quién lo abrió, con [Desvincular] solo a
  quien puede; un Telegram que ya recibe los avisos no se invita dos veces;
- el invitado recibe el aviso de cada gasto SIN botones (no tiene con qué entrar a
  Lactis: cualquier botón se lo rechazaría el servidor), o el resumen, o nada;
- lo que escriba no se lee ni se anota: el bot le dice que el chat es solo de avisos;
- quitarlo le avisa que ya no recibe, y deja de recibir.
"""
from __future__ import annotations

import importlib.util
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.pool import StaticPool

from app.modules.telegram import textos, vinculos_service
from app.modules.telegram.models import (
    AVISOS_NINGUNO,
    AVISOS_RESUMEN,
    BAJA_DESVINCULADO,
    BAJA_REEMPLAZADO,
    VINCULO_ACTIVO,
    VINCULO_INVITADO,
    TelegramCodigo,
    TelegramVinculo,
)
from app.modules.telegram.vinculos_service import (
    CANJE_INVITADO,
    CANJE_YA_RECIBE,
    MAX_INVITADOS,
    canjear_codigo,
)
from tests.conftest import auth_headers
from tests.test_telegram_anotar import escenario, lee  # noqa: F401
from tests.test_telegram_procesador import (  # noqa: F401
    API,
    DUENO_TG,
    PEDRO_TG,
    bot,
    lector,
    llega,
    mensaje,
    toque,
    vincular_dueno,
)
from tests.test_telegram_vinculos import usuario_con_rol

TG = f"{API}/telegram"
ANA_TG = 8101  # la invitada
OTRA_TG = 8102


def invitar(client, h, nombre="Ana Contadora"):
    r = client.post(f"{TG}/codigos/invitado", json={"nombre": nombre}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def canjear(db, codigo, telegram_user_id=ANA_TG, **kw):
    resultado = canjear_codigo(
        db, codigo, telegram_user_id=telegram_user_id, chat_id=telegram_user_id, **kw
    )
    db.commit()
    return resultado


def invitados(db) -> list[TelegramVinculo]:
    db.expire_all()
    return list(
        db.scalars(
            select(TelegramVinculo).where(
                TelegramVinculo.tipo == VINCULO_INVITADO, TelegramVinculo.deleted_at.is_(None)
            )
        ).all()
    )


# ============================================================ el enlace
def test_invitar_da_un_enlace_de_un_solo_uso_con_el_nombre(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    creado = invitar(client, h, "  Ana   Contadora ")
    assert creado["tipo"] == "invitado" and creado["invitado_nombre"] == "Ana Contadora"
    assert creado["enlace"].endswith(f"?start={creado['codigo']}")
    assert creado["qr_svg"].startswith("<svg")
    fila = db_session.get(TelegramCodigo, uuid.UUID(creado["id"]))
    venc = fila.vence_en if fila.vence_en.tzinfo else fila.vence_en.replace(tzinfo=timezone.utc)
    assert venc > datetime.now(timezone.utc) + timedelta(hours=1)

    estado = client.get(TG, headers=h).json()
    assert [c["invitado_nombre"] for c in estado["invitaciones_pendientes"]] == ["Ana Contadora"]
    # Los enlaces de conductor van aparte
    assert estado["codigos_pendientes"] == []
    assert estado["invitados"] == [] and estado["max_invitados"] == MAX_INVITADOS


def test_un_enlace_nuevo_con_el_mismo_nombre_anula_el_anterior(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    viejo = invitar(client, h, "Ana")
    invitar(client, h, "ana")
    assert canjear(db_session, viejo["codigo"]).respuesta == textos.codigo_invalido()
    assert len(client.get(TG, headers=h).json()["invitaciones_pendientes"]) == 1


def test_sin_nombre_no_hay_enlace_y_hay_un_tope(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    r = client.post(f"{TG}/codigos/invitado", json={"nombre": "   "}, headers=h)
    assert r.status_code == 422
    for i in range(MAX_INVITADOS):
        invitar(client, h, f"Persona {i}")
    r = client.post(f"{TG}/codigos/invitado", json={"nombre": "Una más"}, headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "demasiados_invitados"


def test_cada_accion_pide_su_permiso(client, base_datos, db_session, bot):
    empresa = base_datos["empresa_a"]
    usuario_con_rol(db_session, empresa, "Consulta", "mira.transporte")
    h_admin = auth_headers(client, "admin.a")
    h_mira = auth_headers(client, "mira.transporte")
    assert client.post(f"{TG}/codigos/invitado", json={"nombre": "Ana"}, headers=h_mira).status_code == 403
    assert canjear(db_session, invitar(client, h_admin)["codigo"]).resultado == CANJE_INVITADO
    (ana,) = invitados(db_session)
    r = client.patch(f"{TG}/vinculos/{ana.id}/avisos", json={"avisos_modo": "resumen"}, headers=h_mira)
    assert r.status_code == 403
    assert client.delete(f"{TG}/vinculos/{ana.id}", headers=h_mira).status_code == 403
    # Quien solo consulta sí ve la lista
    assert [i["invitado_nombre"] for i in client.get(TG, headers=h_mira).json()["invitados"]] == [
        "Ana Contadora"]


# ============================================================ abrir el enlace
def test_al_abrirlo_recibe_los_avisos_y_los_duenos_se_enteran(client, base_datos, db_session, bot):
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    creado = invitar(client, h)

    assert llega(mensaje(ANA_TG, f"/start {creado['codigo']}")) == "procesado"

    (ana,) = invitados(db_session)
    assert (ana.estado, ana.invitado_nombre, ana.usuario_id) == (VINCULO_ACTIVO, "Ana Contadora", None)
    assert bot.a(ANA_TG) == [textos.bienvenida_invitado("Ana Contadora", "Quesera A")]
    aviso = next(e for e in bot.enviados if e["chat_id"] == DUENO_TG)
    assert aviso["texto"].startswith("Ana Contadora ya recibe los avisos de los gastos")
    assert aviso["silencioso"] is True
    assert aviso["botones"][0][0]["callback_data"] == f"dv:{ana.id.hex}"
    # La página lo muestra; el enlace ya no está entre los sin usar
    estado = client.get(TG, headers=h).json()
    assert [i["invitado_nombre"] for i in estado["invitados"]] == ["Ana Contadora"]
    assert estado["invitados"][0]["avisos_modo"] == "cada_gasto"
    assert estado["invitaciones_pendientes"] == []
    # Volver a abrir su enlace no es «ese enlace no sirve»
    assert canjear(db_session, creado["codigo"]).resultado == CANJE_YA_RECIBE


def test_el_dueno_que_solo_consulta_no_recibe_el_boton_desvincular(client, base_datos, db_session, bot):
    empresa = base_datos["empresa_a"]
    mira = usuario_con_rol(db_session, empresa, "Consulta", "mira.transporte")
    vincular_dueno(db_session, empresa, mira, telegram_user_id=7002)
    llega(mensaje(ANA_TG, f"/start {invitar(client, auth_headers(client, 'admin.a'))['codigo']}"))
    aviso = next(e for e in bot.enviados if e["chat_id"] == 7002)
    assert aviso["botones"] is None and "pídale a quien administra Lactis" in aviso["texto"]


def test_un_telegram_que_ya_recibe_no_se_invita_dos_veces_y_el_enlace_no_se_gasta(
    client, base_datos, db_session, bot
):
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    creado = invitar(client, h)
    # El dueño abre el enlace de la invitada en su propio Telegram
    r = canjear(db_session, creado["codigo"], DUENO_TG)
    assert r.resultado == CANJE_YA_RECIBE and r.respuesta == textos.ya_recibe_avisos("Quesera A")
    assert invitados(db_session) == []
    # El enlace sigue sirviéndole a la invitada
    assert canjear(db_session, creado["codigo"]).resultado == CANJE_INVITADO
    # Y otro enlace abierto por ella tampoco la duplica
    assert canjear(db_session, invitar(client, h, "Ana otra vez")["codigo"]).resultado == CANJE_YA_RECIBE
    assert len(invitados(db_session)) == 1


def test_con_los_avisos_apagados_no_se_le_dice_que_ya_los_recibe(client, base_datos, db_session, bot):
    """«Este Telegram ya recibe los avisos» sería falso si ese vínculo los tiene en
    «Ninguno»: se le dice que los tiene apagados y cómo prenderlos."""
    dueno = vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    dueno.avisos_modo = AVISOS_NINGUNO
    db_session.commit()
    h = auth_headers(client, "admin.a")
    creado = invitar(client, h)
    r = canjear(db_session, creado["codigo"], DUENO_TG)
    assert r.resultado == CANJE_YA_RECIBE
    assert r.respuesta == textos.ya_vinculado_sin_avisos("Quesera A", es_usuario=True)
    assert "avisos apagados" in r.respuesta and "Sus avisos" in r.respuesta
    assert invitados(db_session) == []

    # La invitada a la que le apagaron los avisos abre otro enlace, o el suyo otra vez
    assert canjear(db_session, creado["codigo"]).resultado == CANJE_INVITADO
    (ana,) = invitados(db_session)
    ana.avisos_modo = AVISOS_NINGUNO
    db_session.commit()
    otro = canjear(db_session, invitar(client, h, "Ana otra vez")["codigo"])
    assert otro.resultado == CANJE_YA_RECIBE
    assert otro.respuesta == textos.ya_vinculado_sin_avisos("Quesera A", es_usuario=False)
    assert "pídale a quien lo invitó" in otro.respuesta
    assert canjear(db_session, creado["codigo"]).respuesta == otro.respuesta
    assert len(invitados(db_session)) == 1


def test_si_ese_telegram_despues_vincula_un_usuario_el_invitado_sobra(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    canjear(db_session, invitar(client, h)["codigo"])
    # Ana resulta tener usuario: vincula su Telegram propio y lo confirma
    r = client.post(f"{TG}/codigos/mio", headers=h)
    canjear(db_session, r.json()["codigo"])
    assert client.post(f"{TG}/vinculos/mio/confirmar", headers=h).status_code == 200
    assert invitados(db_session) == []
    baja = db_session.scalars(
        select(TelegramVinculo).where(TelegramVinculo.tipo == VINCULO_INVITADO)
    ).one()
    assert baja.motivo_baja == BAJA_REEMPLAZADO


# ============================================================ los avisos
def test_el_invitado_recibe_cada_gasto_sin_botones(escenario, db_session, bot, lector, client):
    canjear(db_session, invitar(client, escenario["h"])["codigo"])
    bot.enviados.clear()
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))

    al_dueno = [e for e in bot.enviados if e["chat_id"] == DUENO_TG]
    a_ana = [e for e in bot.enviados if e["chat_id"] == ANA_TG]
    assert len(al_dueno) == 1 and len(a_ana) == 1
    assert a_ana[0]["texto"] == al_dueno[0]["texto"]
    assert a_ana[0]["botones"] is None and a_ana[0]["silencioso"] is True
    assert al_dueno[0]["botones"]  # el dueño sí tiene [Deshacer] [Ver en Lactis]


def test_al_deshacer_el_aviso_del_invitado_tambien_dice_deshecho(escenario, db_session, bot, lector, client):
    canjear(db_session, invitar(client, escenario["h"])["codigo"])
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    aviso = next(e for e in bot.enviados if e["chat_id"] == DUENO_TG)
    deshacer = aviso["botones"][0][0]["callback_data"]  # dz:<mensaje>
    message_id = 1001 + bot.enviados.index(aviso)
    llega(toque(DUENO_TG, deshacer, texto=aviso["texto"], message_id=message_id))
    llega(toque(DUENO_TG, deshacer.replace("dz:", "dz2:"), texto=aviso["texto"], message_id=message_id))
    a_ana = [e for e in bot.ediciones if e["chat_id"] == ANA_TG]
    assert a_ana and "DESHECHO" in a_ana[-1]["texto"]


def test_con_resumen_o_ninguno_no_le_llega_cada_gasto(escenario, db_session, bot, lector, client):
    h = escenario["h"]
    canjear(db_session, invitar(client, h)["codigo"])
    (ana,) = invitados(db_session)
    r = client.patch(f"{TG}/vinculos/{ana.id}/avisos", json={"avisos_modo": "resumen"}, headers=h)
    assert r.status_code == 200 and r.json()["avisos_modo"] == AVISOS_RESUMEN
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert bot.a(ANA_TG) == []


def test_cambiar_los_avisos_solo_aplica_a_invitados(escenario, db_session, bot, client):
    r = client.patch(
        f"{TG}/vinculos/{escenario['vinculo'].id}/avisos", json={"avisos_modo": "ninguno"},
        headers=escenario["h"],
    )
    assert r.status_code == 404


def test_el_resumen_diario_tambien_le_llega_al_invitado(escenario, db_session, bot, lector, client):
    from app.modules.telegram import barrido

    h = escenario["h"]
    canjear(db_session, invitar(client, h)["codigo"])
    (ana,) = invitados(db_session)
    client.patch(f"{TG}/vinculos/{ana.id}/avisos", json={"avisos_modo": "resumen"}, headers=h)
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    bot.enviados.clear()
    from app.core.fechas import hoy_colombia

    # 8:30 p. m. de hoy en Colombia (UTC-5, sin horario de verano)
    noche = datetime.combine(hoy_colombia(), datetime.min.time(), timezone(timedelta(hours=-5))).replace(
        hour=20, minute=30).astimezone(timezone.utc)
    barrido.tarea_resumen_diario(db_session, noche)
    (resumen,) = bot.a(ANA_TG)
    assert "$15.000" in resumen
    barrido.tarea_resumen_diario(db_session, noche + timedelta(minutes=5))
    assert len(bot.a(ANA_TG)) == 1  # uno al día


# ============================================================ lo que escribe
def test_lo_que_escribe_el_invitado_no_se_lee_ni_se_anota(escenario, db_session, bot, lector, client):
    canjear(db_session, invitar(client, escenario["h"])["codigo"])
    llega(mensaje(ANA_TG, "almuerzo 15 mil"))
    llega(mensaje(ANA_TG, "/ayuda"))
    assert bot.a(ANA_TG) == [textos.invitado_escribe("Quesera A")] * 2
    assert lector.llamadas == []


# ============================================================ quitarlo
def test_quitarlo_le_avisa_y_deja_de_recibir(escenario, db_session, bot, lector, client):
    h = escenario["h"]
    canjear(db_session, invitar(client, h)["codigo"])
    (ana,) = invitados(db_session)
    assert client.delete(f"{TG}/vinculos/{ana.id}", headers=h).status_code == 204
    assert bot.a(ANA_TG)[-1] == textos.avisos_apagados("Quesera A")
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, ana.id).motivo_baja == BAJA_DESVINCULADO
    assert client.get(TG, headers=h).json()["invitados"] == []
    bot.enviados.clear()
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert bot.a(ANA_TG) == []
    # Lo que escriba ahora es de un desconocido
    llega(mensaje(ANA_TG, "hola"))
    assert bot.a(ANA_TG) == [textos.desconocido()]


def test_el_boton_desvincular_del_aviso_quita_al_invitado(client, base_datos, db_session, bot):
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    llega(mensaje(ANA_TG, f"/start {invitar(client, auth_headers(client, 'admin.a'))['codigo']}"))
    aviso = next(e for e in bot.enviados if e["chat_id"] == DUENO_TG)
    llega(toque(DUENO_TG, aviso["botones"][0][0]["callback_data"]))
    assert invitados(db_session) == []
    assert bot.callbacks[-1]["texto"] == textos.desvinculado_listo()
    assert bot.a(ANA_TG)[-1] == textos.avisos_apagados("Quesera A")


def test_quien_no_puede_quitarlo_recibe_el_texto_del_invitado(client, base_datos, db_session, bot):
    empresa = base_datos["empresa_a"]
    mira = usuario_con_rol(db_session, empresa, "Consulta", "mira.transporte")
    vincular_dueno(db_session, empresa, mira, telegram_user_id=7002)
    canjear(db_session, invitar(client, auth_headers(client, "admin.a"))["codigo"])
    (ana,) = invitados(db_session)
    llega(toque(7002, f"dv:{ana.id.hex}"))
    assert bot.callbacks[-1] == {
        "id": bot.callbacks[-1]["id"], "texto": textos.no_puede_desvincular(True), "alerta": True}
    assert len(invitados(db_session)) == 1


def test_un_invitado_de_otra_empresa_no_se_ve_ni_se_quita(client, base_datos, db_session, bot):
    canjear(db_session, invitar(client, auth_headers(client, "admin.a"))["codigo"])
    (ana,) = invitados(db_session)
    h_b = auth_headers(client, "admin.b")
    assert client.get(TG, headers=h_b).json()["invitados"] == []
    assert client.delete(f"{TG}/vinculos/{ana.id}", headers=h_b).status_code == 404
    r = client.patch(f"{TG}/vinculos/{ana.id}/avisos", json={"avisos_modo": "ninguno"}, headers=h_b)
    assert r.status_code == 404


# ============================================================ la migración
def _migracion():
    back = Path(__file__).resolve().parents[1]
    ruta = back / "alembic" / "versions" / "d8f3a6c1e5b2_invitados_a_los_avisos.py"
    spec = importlib.util.spec_from_file_location("migracion_invitados", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def test_la_migracion_cuelga_de_la_voz_y_es_la_unica_cabeza():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    back = Path(__file__).resolve().parents[1]
    script = ScriptDirectory.from_config(Config(str(back / "alembic.ini")))
    assert len(script.get_heads()) == 1
    migracion = _migracion()
    assert (migracion.revision, migracion.down_revision) == ("d8f3a6c1e5b2", "c7e2b5a9d4f1")


def test_bajar_y_subir_la_migracion_conserva_los_indices_parciales():
    """En SQLite el batch rehace la tabla: los índices únicos parciales (sin su WHERE un
    conductor desvinculado no podría volver) tienen que quedar como estaban."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    import app.models_registry  # noqa: F401
    from app.core.database import Base

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    migracion = _migracion()

    def indices():
        with engine.connect() as conn:
            return {
                fila[0]: fila[1] for fila in conn.execute(text(
                    "SELECT name, sql FROM sqlite_master WHERE type='index' "
                    "AND tbl_name='telegram_vinculos' AND sql IS NOT NULL"
                ))
            }

    def correr(funcion):
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                funcion()

    del_modelo = indices()
    assert "uq_tg_invitado_chat" in del_modelo
    correr(migracion.downgrade)
    abajo = indices()
    assert "uq_tg_invitado_chat" not in abajo
    assert abajo == {k: v for k, v in del_modelo.items() if k != "uq_tg_invitado_chat"}
    with engine.connect() as conn:
        columnas = {c[1] for c in conn.execute(text("PRAGMA table_info(telegram_vinculos)"))}
    assert "invitado_nombre" not in columnas
    correr(migracion.upgrade)
    assert indices() == del_modelo
    with engine.connect() as conn:
        tabla = conn.execute(text(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='telegram_vinculos'"
        )).scalar_one()
    assert "'invitado'" in tabla and "invitado_nombre IS NOT NULL" in tabla
    Base.metadata.drop_all(bind=engine)
