"""Vincular Telegram: el dueño genera un enlace en «Transporte > Telegram», se lo manda
al conductor por WhatsApp y el conductor toca INICIAR. Desde ahí lo que el conductor
mande queda en SU viaje en curso.

Lo que el dueño pidió y estas pruebas cuidan:
- el código no queda legible en la base (solo su SHA-256), sirve una sola vez, vence y
  se puede anular; uno nuevo para el mismo conductor anula el anterior;
- un Telegram es conductor de una sola empresa, y un conductor tiene un solo Telegram
  (si cambia de celular, el viejo se cae y al dueño se le avisa con sonido);
- el Telegram propio del dueño queda pendiente hasta que él lo confirma en Lactis;
- la página dice en qué viaje en curso va a anotar el bot a cada conductor, con la
  misma regla de nombres que usa el bot («Don Pedro» es Pedro);
- cada endpoint pide su permiso de transporte.

Nada sale a internet: el cliente de Telegram es un falso que guarda lo que se mandó.
"""
import hashlib
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.deps import bloqueo_de_suscripcion
from app.modules.notificaciones.models import TIPO_TELEGRAM_GASTO, Notificacion
from app.modules.telegram import textos, vinculos_service
from app.modules.telegram.models import (
    BAJA_DESVINCULADO,
    BAJA_REEMPLAZADO,
    BAJA_SIN_CONFIRMAR,
    BAJA_USUARIO_SIN_ACCESO,
    TelegramCodigo,
    TelegramVinculo,
)
from app.modules.telegram.nombres import coincide_flexible, palabras_de_nombre, vinculo_del_viaje
from app.modules.telegram.vinculos_service import (
    CANJE_BOT_APAGADO,
    CANJE_CONDUCTOR,
    CANJE_INVALIDO,
    CANJE_OTRA_EMPRESA,
    CANJE_USUARIO_PENDIENTE,
    canjear_codigo,
    codigo_en_texto,
    contexto_conductor,
    dar_de_baja_pendientes_vencidos,
    duenos_para_avisar,
    viajes_en_curso_de,
)
from app.modules.transporte.models import Viaje
from app.modules.usuarios.models import Rol, Usuario
from tests.conftest import PASSWORD, auth_headers
from tests.test_transporte import crear_vehiculo, crear_viaje

API = "/api/v1/transporte"
TG = f"{API}/telegram"
BOT = "LactisPruebaBot"

# Telegram de prueba (ids inventados)
PEDRO_TG = 5001
PEDRO_TG_NUEVO = 5002
DUENO_TG = 7001


@pytest.fixture()
def bot(monkeypatch):
    """El bot «configurado» con valores de mentira y abierto para todas las empresas.
    Devuelve la lista donde el cliente falso guarda lo que mandó."""
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "123456:no-es-un-token-de-verdad")
    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_SECRET", "secreto-de-prueba")
    monkeypatch.setattr(settings, "TELEGRAM_BOT_USERNAME", BOT)
    monkeypatch.setattr(settings, "TELEGRAM_EMPRESAS_HABILITADAS", "*")
    enviados: list[dict] = []

    class TelegramFalso:
        def enviar(self, chat_id, texto, botones=None, responder_a=None, silencioso=False):
            enviados.append({"chat_id": chat_id, "texto": texto, "botones": botones})
            return len(enviados)

    monkeypatch.setattr(vinculos_service, "_nuevo_cliente", lambda: TelegramFalso())
    return enviados


def usuario_con_rol(db_session, empresa, nombre_rol, username):
    from app.core.security import hash_password

    rol = db_session.scalars(select(Rol).where(Rol.nombre == nombre_rol)).one()
    usuario = Usuario(
        nombre=username.title(), apellido="Prueba", correo=f"{username}@test.local",
        username=username, hashed_password=hash_password(PASSWORD), empresa_id=empresa.id,
    )
    usuario.roles = [rol]
    db_session.add(usuario)
    db_session.commit()
    return usuario


def generar(client, h, nombre="Pedro Pérez"):
    r = client.post(f"{TG}/codigos", json={"conductor_nombre": nombre}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def canjear(db, codigo, telegram_user_id, **kw):
    """Lo que hace el procesador con /start: canjear y hacer commit."""
    resultado = canjear_codigo(
        db, codigo, telegram_user_id=telegram_user_id, chat_id=telegram_user_id, **kw
    )
    db.commit()
    return resultado


def vincular_dueno(client, db, h, telegram_user_id=DUENO_TG):
    """El dueño vincula su Telegram y lo confirma en Lactis."""
    r = client.post(f"{TG}/codigos/mio", headers=h)
    assert r.status_code == 201, r.text
    assert canjear(db, r.json()["codigo"], telegram_user_id, telegram_usuario="eldueno").resultado \
        == CANJE_USUARIO_PENDIENTE
    r = client.post(f"{TG}/vinculos/mio/confirmar", headers=h)
    assert r.status_code == 200, r.text


# ============================================================ código y enlace
def test_el_codigo_solo_queda_como_hash_y_el_enlace_es_el_de_telegram(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    creado = generar(client, h, "  pedro   Pérez ")

    codigo = creado["codigo"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", codigo)
    assert creado["enlace"] == f"https://t.me/{BOT}?start={codigo}"
    assert creado["conductor_nombre"] == "pedro Pérez"  # sin viajes: espacios limpios
    assert creado["tiene_viajes"] is False and creado["ya_vinculado"] is False
    assert creado["qr_svg"].startswith('<svg xmlns="http://www.w3.org/2000/svg"')

    fila = db_session.get(TelegramCodigo, uuid.UUID(creado["id"]))
    assert fila.codigo_hash == hashlib.sha256(codigo.encode()).hexdigest()
    # El código no está en ninguna columna de la fila
    assert all(codigo not in str(getattr(fila, c.key)) for c in TelegramCodigo.__table__.columns)
    # Vence a las TELEGRAM_CODIGO_HORAS (48 h)
    vence = datetime.fromisoformat(creado["vence_en"])
    faltan = vence - datetime.now(timezone.utc)
    assert timedelta(hours=47, minutes=59) < faltan <= timedelta(hours=48)

    # La página lo lista sin el código ni el hash
    estado = client.get(TG, headers=h).json()
    assert [c["id"] for c in estado["codigos_pendientes"]] == [creado["id"]]
    assert "codigo" not in estado["codigos_pendientes"][0]
    assert "codigo_hash" not in str(estado)


def test_el_nombre_toma_la_escritura_del_viaje_y_avisa_si_ya_tiene_telegram(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    crear_viaje(client, h, vehiculo["id"], conductor_nombre="Pedro Pérez")

    creado = generar(client, h, "PEDRO PÉREZ")
    assert creado["conductor_nombre"] == "Pedro Pérez"
    assert creado["tiene_viajes"] is True
    assert canjear(db_session, creado["codigo"], PEDRO_TG).resultado == CANJE_CONDUCTOR

    otro = generar(client, h, "pedro pérez")
    assert otro["ya_vinculado"] is True


def test_un_codigo_nuevo_anula_el_pendiente_del_mismo_conductor(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    primero = generar(client, h, "Pedro Pérez")
    juan = generar(client, h, "Juan")
    segundo = generar(client, h, "pedro  pérez")

    pendientes = {c["id"] for c in client.get(TG, headers=h).json()["codigos_pendientes"]}
    assert pendientes == {juan["id"], segundo["id"]}
    resultado = canjear(db_session, primero["codigo"], PEDRO_TG)
    assert resultado.resultado == CANJE_INVALIDO
    assert resultado.respuesta == textos.codigo_invalido()
    assert canjear(db_session, segundo["codigo"], PEDRO_TG).resultado == CANJE_CONDUCTOR


def test_un_solo_uso_vencido_y_anulado(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    # Un solo uso
    uno = generar(client, h, "Pedro")
    assert canjear(db_session, uno["codigo"], PEDRO_TG).resultado == CANJE_CONDUCTOR
    assert canjear(db_session, uno["codigo"], 9999).resultado == CANJE_INVALIDO
    # Vencido: 48 h y un minuto después ya no sirve
    dos = generar(client, h, "Juan")
    despues = datetime.now(timezone.utc) + timedelta(hours=48, minutes=1)
    assert canjear(db_session, dos["codigo"], 6001, ahora=despues).resultado == CANJE_INVALIDO
    # Anulado
    tres = generar(client, h, "Luis")
    r = client.delete(f"{TG}/codigos/{tres['id']}", headers=h)
    assert r.status_code == 204, r.text
    assert canjear(db_session, tres["codigo"], 6002).resultado == CANJE_INVALIDO
    # Uno que ya se usó no se anula: no hay nada que anular
    r = client.delete(f"{TG}/codigos/{uno['id']}", headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "codigo_usado"
    # Basura con forma rara ni se busca
    assert canjear(db_session, "<script>", 6003).resultado == CANJE_INVALIDO


def test_sin_bot_configurado_o_sin_activar_no_hay_codigos(client, base_datos, db_session, bot, monkeypatch):
    h = auth_headers(client, "admin.a")
    monkeypatch.setattr(settings, "TELEGRAM_EMPRESAS_HABILITADAS", "")
    r = client.post(f"{TG}/codigos", json={"conductor_nombre": "Pedro"}, headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "telegram_no_habilitado"
    assert client.get(TG, headers=h).json()["habilitado"] is False

    monkeypatch.setattr(settings, "TELEGRAM_EMPRESAS_HABILITADAS", str(base_datos["empresa_b"].id))
    r = client.post(f"{TG}/codigos/mio", headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "telegram_no_habilitado"

    monkeypatch.setattr(settings, "TELEGRAM_EMPRESAS_HABILITADAS", "*")
    creado = generar(client, h, "Pedro")
    # Si después se cierra la empresa, el enlace que ya salió tampoco sirve
    monkeypatch.setattr(settings, "TELEGRAM_EMPRESAS_HABILITADAS", "")
    cerrado = canjear(db_session, creado["codigo"], PEDRO_TG)
    # ...y se dice el motivo real: no es que el enlace «no sirva»
    assert (cerrado.resultado, cerrado.respuesta) == (CANJE_BOT_APAGADO, textos.bot_no_activo_empresa())

    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "")
    r = client.post(f"{TG}/codigos", json={"conductor_nombre": "Pedro"}, headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "telegram_no_configurado"
    estado = client.get(TG, headers=h).json()
    assert estado["bot_configurado"] is False


# ================================================================== canje
def test_vincular_conductor_le_avisa_a_los_duenos(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    vincular_dueno(client, db_session, h)
    creado = generar(client, h, "Pedro Pérez")

    resultado = canjear(
        db_session, creado["codigo"], PEDRO_TG, telegram_usuario="@pedrito", telegram_nombre="Pedro"
    )
    assert resultado.resultado == CANJE_CONDUCTOR
    assert resultado.respuesta == textos.bienvenida_conductor("Pedro Pérez", "Quesera A")
    assert resultado.teclado_fijo is True
    vinculo = db_session.get(TelegramVinculo, resultado.vinculo_id)
    assert vinculo.estado == "activo"
    assert vinculo.conductor_clave == "pedro perez"  # sin tildes: «Pedro Perez» es el mismo
    assert vinculo.telegram_usuario == "pedrito"
    # Autoría: quien generó el código, desde Telegram
    assert vinculo.created_by == base_datos["admin_a"].id
    codigo = db_session.get(TelegramCodigo, vinculo_id_codigo(db_session, vinculo))
    assert codigo.usado_en is not None

    [aviso] = resultado.avisos
    assert aviso.chat_id == DUENO_TG
    assert aviso.texto == textos.aviso_dueno_conductor_vinculado("Pedro Pérez", "@pedrito")
    assert aviso.botones == [[{"text": "Desvincular", "callback_data": f"dv:{vinculo.id.hex}"}]]
    assert aviso.con_sonido is False


def vinculo_id_codigo(db, vinculo):
    return db.scalars(select(TelegramCodigo.id).where(TelegramCodigo.vinculo_id == vinculo.id)).one()


def test_conductor_de_otra_empresa_no_se_vincula(client, base_datos, db_session, bot):
    ha = auth_headers(client, "admin.a")
    hb = auth_headers(client, "admin.b")
    assert canjear(db_session, generar(client, ha, "Pedro")["codigo"], PEDRO_TG).resultado \
        == CANJE_CONDUCTOR

    codigo_b = generar(client, hb, "Pedro")
    resultado = canjear(db_session, codigo_b["codigo"], PEDRO_TG)
    assert resultado.resultado == CANJE_OTRA_EMPRESA
    assert resultado.respuesta == textos.conductor_de_otra_empresa()
    # El código de B no se gastó: cuando A lo suelte, sirve
    assert client.get(TG, headers=hb).json()["codigos_pendientes"][0]["id"] == codigo_b["id"]
    vinculo_a = client.get(TG, headers=ha).json()["vinculos"][0]
    assert client.delete(f"{TG}/vinculos/{vinculo_a['id']}", headers=ha).status_code == 204
    assert canjear(db_session, codigo_b["codigo"], PEDRO_TG).resultado == CANJE_CONDUCTOR


def test_el_conductor_cambia_de_telegram_y_el_viejo_se_cae(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    vincular_dueno(client, db_session, h)
    viejo = canjear(db_session, generar(client, h, "Pedro Pérez")["codigo"], PEDRO_TG)

    nuevo = canjear(
        db_session, generar(client, h, "pedro pérez")["codigo"], PEDRO_TG_NUEVO,
        telegram_nombre="Pedro Celular Nuevo",
    )
    assert nuevo.resultado == CANJE_CONDUCTOR
    db_session.expire_all()
    anterior = db_session.get(TelegramVinculo, viejo.vinculo_id)
    assert anterior.deleted_at is not None and anterior.estado == "inactivo"
    assert anterior.motivo_baja == BAJA_REEMPLAZADO

    por_chat = {a.chat_id: a for a in nuevo.avisos}
    assert por_chat[PEDRO_TG].texto == textos.ya_no_vinculado("Quesera A")
    assert por_chat[DUENO_TG].texto == textos.aviso_dueno_telegram_cambio("Pedro Pérez", "Pedro Celular Nuevo")
    assert por_chat[DUENO_TG].con_sonido is True
    vinculos = client.get(TG, headers=h).json()["vinculos"]
    assert [v["id"] for v in vinculos] == [str(nuevo.vinculo_id)]


def test_el_mismo_telegram_vuelve_a_vincularse_en_la_misma_empresa(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    primero = canjear(db_session, generar(client, h, "Pedro")["codigo"], PEDRO_TG)
    segundo = canjear(db_session, generar(client, h, "Juan")["codigo"], PEDRO_TG)
    assert segundo.resultado == CANJE_CONDUCTOR
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, primero.vinculo_id).motivo_baja == BAJA_REEMPLAZADO
    assert [v["conductor_nombre"] for v in client.get(TG, headers=h).json()["vinculos"]] == ["Juan"]


def test_desvincular_le_avisa_al_conductor_despues_de_guardar(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    resultado = canjear(db_session, generar(client, h, "Pedro")["codigo"], PEDRO_TG)

    r = client.delete(f"{TG}/vinculos/{resultado.vinculo_id}", headers=h)
    assert r.status_code == 204, r.text
    assert bot == [{"chat_id": PEDRO_TG, "texto": textos.conductor_desvinculado(), "botones": None}]
    db_session.expire_all()
    vinculo = db_session.get(TelegramVinculo, resultado.vinculo_id)
    assert vinculo.motivo_baja == BAJA_DESVINCULADO and vinculo.estado == "inactivo"
    assert client.get(TG, headers=h).json()["vinculos"] == []
    # Otra vez: ya no existe
    assert client.delete(f"{TG}/vinculos/{resultado.vinculo_id}", headers=h).status_code == 404


def test_un_vinculo_de_otra_empresa_no_se_ve_ni_se_toca(client, base_datos, db_session, bot):
    ha = auth_headers(client, "admin.a")
    hb = auth_headers(client, "admin.b")
    creado = generar(client, ha, "Pedro")
    resultado = canjear(db_session, creado["codigo"], PEDRO_TG)
    assert client.delete(f"{TG}/vinculos/{resultado.vinculo_id}", headers=hb).status_code == 404
    assert client.delete(f"{TG}/codigos/{creado['id']}", headers=hb).status_code == 404
    assert client.get(TG, headers=hb).json()["vinculos"] == []


# ============================================================ el Telegram propio
def test_el_telegram_propio_queda_pendiente_hasta_que_lo_confirma(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    r = client.post(f"{TG}/codigos/mio", headers=h)
    assert r.status_code == 201, r.text
    creado = r.json()
    assert creado["tipo"] == "usuario" and creado["conductor_nombre"] is None
    faltan = datetime.fromisoformat(creado["vence_en"]) - datetime.now(timezone.utc)
    assert timedelta(minutes=29) < faltan <= timedelta(minutes=30)
    # El código propio no sale en «Enlaces sin usar» (esa lista es de conductores)
    assert client.get(TG, headers=h).json()["codigos_pendientes"] == []

    resultado = canjear(
        db_session, creado["codigo"], DUENO_TG, telegram_usuario="eldueno", telegram_nombre="Don Jefe"
    )
    assert resultado.resultado == CANJE_USUARIO_PENDIENTE
    assert resultado.respuesta == textos.dueno_falta_confirmar()
    assert resultado.avisos == []

    mio = client.get(TG, headers=h).json()["mi_vinculo"]
    assert mio["estado"] == "pendiente"
    assert mio["telegram_usuario"] == "eldueno" and mio["telegram_nombre"] == "Don Jefe"
    assert mio["confirmar_antes_de"] is not None
    assert "chat_id" not in mio
    # Pendiente: no recibe avisos
    assert duenos_para_avisar(db_session, base_datos["empresa_a"].id) == []

    r = client.post(f"{TG}/vinculos/mio/confirmar", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["estado"] == "activo"
    assert bot == [{"chat_id": DUENO_TG, "texto": textos.dueno_confirmado(), "botones": None}]
    [notificacion] = db_session.scalars(
        select(Notificacion).where(Notificacion.tipo == TIPO_TELEGRAM_GASTO)
    ).all()
    assert notificacion.usuario_id == base_datos["admin_a"].id
    assert notificacion.mensaje == "Quedó vinculado su Telegram @eldueno."
    assert [v.chat_id for v in duenos_para_avisar(db_session, base_datos["empresa_a"].id)] == [DUENO_TG]
    # Confirmar dos veces no hace nada más
    assert client.post(f"{TG}/vinculos/mio/confirmar", headers=h).status_code == 200
    assert len(bot) == 1

    # Avisos: resumen
    r = client.patch(f"{TG}/vinculos/mio", json={"avisos_modo": "resumen"}, headers=h)
    assert r.status_code == 200 and r.json()["avisos_modo"] == "resumen"
    r = client.patch(f"{TG}/vinculos/mio", json={"avisos_modo": "a veces"}, headers=h)
    assert r.status_code == 422

    # Dejar de recibir
    assert client.post(f"{TG}/vinculos/mio/desvincular", headers=h).status_code == 204
    assert bot[-1] == {"chat_id": DUENO_TG, "texto": "Ya no le llegan aquí los avisos de Quesera A.",
                       "botones": None}
    assert client.get(TG, headers=h).json()["mi_vinculo"] is None
    assert client.post(f"{TG}/vinculos/mio/desvincular", headers=h).status_code == 404
    assert client.patch(f"{TG}/vinculos/mio", json={"avisos_modo": "ninguno"}, headers=h).status_code == 404


def test_no_soy_yo_y_pendiente_vencido(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    # «No soy yo»: se cae sin escribirle a ese Telegram (puede ser de un extraño)
    codigo = client.post(f"{TG}/codigos/mio", headers=h).json()["codigo"]
    canjear(db_session, codigo, 8888)
    assert client.post(f"{TG}/vinculos/mio/desvincular", headers=h).status_code == 204
    assert bot == []

    # Pasados 30 minutos ya no se confirma, y el barrido lo da de baja
    codigo = client.post(f"{TG}/codigos/mio", headers=h).json()["codigo"]
    resultado = canjear(db_session, codigo, DUENO_TG)
    vinculo = db_session.get(TelegramVinculo, resultado.vinculo_id)
    vinculo.vinculado_en = datetime.now(timezone.utc) - timedelta(minutes=31)
    db_session.commit()
    r = client.post(f"{TG}/vinculos/mio/confirmar", headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "vinculo_vencido"
    assert dar_de_baja_pendientes_vencidos(db_session) == 1
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, resultado.vinculo_id).motivo_baja == BAJA_SIN_CONFIRMAR


def test_un_nuevo_telegram_propio_reemplaza_al_anterior(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    vincular_dueno(client, db_session, h, telegram_user_id=DUENO_TG)
    vincular_dueno(client, db_session, h, telegram_user_id=DUENO_TG + 1)
    mio = client.get(TG, headers=h).json()["mi_vinculo"]
    assert mio["estado"] == "activo"
    vivos = db_session.scalars(
        select(TelegramVinculo).where(TelegramVinculo.deleted_at.is_(None))
    ).all()
    assert [v.telegram_user_id for v in vivos] == [DUENO_TG + 1]


def test_el_dueno_que_pierde_el_acceso_deja_de_recibir_avisos(client, base_datos, db_session, bot):
    empresa = base_datos["empresa_a"]
    usuario_con_rol(db_session, empresa, "Consulta", "mira.transporte")
    h = auth_headers(client, "mira.transporte")
    vincular_dueno(client, db_session, h)
    assert len(duenos_para_avisar(db_session, empresa.id)) == 1
    # Con solo 'consultar' no le llegan los de Deshacer
    assert duenos_para_avisar(db_session, empresa.id, "eliminar") == []

    usuario = db_session.scalars(select(Usuario).where(Usuario.username == "mira.transporte")).one()
    usuario.bloqueado = True
    db_session.commit()
    assert duenos_para_avisar(db_session, empresa.id) == []
    db_session.commit()
    vinculo = db_session.scalars(select(TelegramVinculo)).one()
    assert vinculo.motivo_baja == BAJA_USUARIO_SIN_ACCESO


# ============================================================ viaje en curso
def test_la_pagina_dice_en_que_viaje_anota_el_bot(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    v1 = crear_viaje(client, h, vehiculo["id"], conductor_nombre="Don Pedro", destino="Bogotá",
                     fecha_salida="2026-07-10")
    v2 = crear_viaje(client, h, vehiculo["id"], conductor_nombre="pedro", destino="Tunja",
                     fecha_salida="2026-07-12")
    crear_viaje(client, h, vehiculo["id"], conductor_nombre="Juan Gómez", destino="Neiva")
    finalizado = crear_viaje(client, h, vehiculo["id"], conductor_nombre="Pedro", destino="Cali")
    db_session.get(Viaje, uuid.UUID(finalizado["id"])).estado = "finalizado"
    db_session.commit()

    pedro = canjear(db_session, generar(client, h, "Pedro")["codigo"], PEDRO_TG)
    canjear(db_session, generar(client, h, "Luis")["codigo"], 6010)

    filas = {v["conductor_nombre"]: v for v in client.get(TG, headers=h).json()["vinculos"]}
    # Nombre del vínculo con la escritura del viaje más reciente con esa clave
    assert set(filas) == {"pedro", "Luis"}
    assert filas["pedro"]["viajes_en_curso"] == 2
    assert filas["pedro"]["viaje_en_curso"]["id"] == v2["id"]  # el más reciente
    assert filas["pedro"]["viaje_en_curso"]["destino"] == "Tunja"
    assert filas["Luis"]["viaje_en_curso"] is None and filas["Luis"]["viajes_en_curso"] == 0

    vinculo = db_session.get(TelegramVinculo, pedro.vinculo_id)
    assert [str(v.id) for v in viajes_en_curso_de(db_session, vinculo)] == [v1["id"], v2["id"]]


def test_dos_vinculos_que_coinciden_a_medias_no_se_quedan_con_el_viaje(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    crear_viaje(client, h, vehiculo["id"], conductor_nombre="Pedro Pérez Gómez")
    canjear(db_session, generar(client, h, "Pedro")["codigo"], PEDRO_TG)
    canjear(db_session, generar(client, h, "Pedro Pérez")["codigo"], PEDRO_TG_NUEVO)
    filas = client.get(TG, headers=h).json()["vinculos"]
    assert all(f["viaje_en_curso"] is None for f in filas)


def test_reglas_de_nombres():
    assert palabras_de_nombre("  Don   Pedro Pérez ") == ("pedro", "perez")
    assert palabras_de_nombre("Don") == ()
    assert coincide_flexible("Don Pedro", "pedro")
    assert coincide_flexible("Señor Pedro Pérez", "Pedro")
    assert coincide_flexible("sr. pedro", "PEDRO")
    assert not coincide_flexible("Ana", "Anabel")
    assert not coincide_flexible("Pedro", "Pedrito")
    assert not coincide_flexible("Juan Pedro", "Pedro")  # solo el comienzo
    a, b = "a", "b"
    assert vinculo_del_viaje("PEDRO", [(a, "Pedro"), (b, "Pedro Pérez")]) == a  # exacto gana
    assert vinculo_del_viaje("Pedro Pérez Gómez", [(a, "Pedro"), (b, "Pedro Pérez")]) is None
    assert vinculo_del_viaje("Don Pedro", [(a, "Pedro"), (b, "Juan")]) == a
    assert vinculo_del_viaje(None, [(a, "Pedro")]) is None


def test_codigo_pegado_en_el_chat():
    codigo = "Ab_cd-EF0123456789xyzQ"
    assert codigo_en_texto(f"https://t.me/{BOT}?start={codigo}") == codigo
    assert codigo_en_texto(f"este es el código {codigo} que me mandaron") == codigo
    assert codigo_en_texto("almuerzo 15 mil") is None
    assert codigo_en_texto(None) is None


# ================================================================ sugerencias
def test_sugerencias_unidas_por_clave_con_los_vinculados(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    crear_viaje(client, h, vehiculo["id"], conductor_nombre="JOSE LAVADO", fecha_salida="2026-07-01")
    crear_viaje(client, h, vehiculo["id"], conductor_nombre="José  Lavado", fecha_salida="2026-07-01")
    crear_viaje(client, h, vehiculo["id"], conductor_nombre="jose lavado", fecha_salida="2026-07-05")
    anulado = crear_viaje(client, h, vehiculo["id"], conductor_nombre="Ana", fecha_salida="2026-07-02")
    db_session.get(Viaje, uuid.UUID(anulado["id"])).estado = "anulado"
    db_session.commit()
    canjear(db_session, generar(client, h, "Ana")["codigo"], 6020)
    canjear(db_session, generar(client, h, "Zoila Sin Viajes")["codigo"], 6021)

    r = client.get(f"{API}/conductores/sugerencias", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["conductores"] == [
        {"nombre": "Ana", "vinculado": True, "tiene_viajes": True},
        # «José» y «Jose» son dos escrituras distintas: no se adivinan tildes
        {"nombre": "jose lavado", "vinculado": False, "tiene_viajes": True},
        {"nombre": "José Lavado", "vinculado": False, "tiene_viajes": True},
        {"nombre": "Zoila Sin Viajes", "vinculado": True, "tiene_viajes": False},
    ]
    # Otra empresa no ve nada de esto
    hb = auth_headers(client, "admin.b")
    assert client.get(f"{API}/conductores/sugerencias", headers=hb).json()["conductores"] == []


# ==================================================================== permisos
def test_permisos_de_cada_endpoint(client, base_datos, db_session, bot):
    empresa = base_datos["empresa_a"]
    usuario_con_rol(db_session, empresa, "Consulta", "mira.transporte")
    usuario_con_rol(db_session, empresa, "Supervisor", "supervisa.transporte")
    usuario_con_rol(db_session, empresa, "Producción", "sin.transporte")
    ha = auth_headers(client, "admin.a")
    creado = generar(client, ha, "Pedro")
    vinculo = canjear(db_session, generar(client, ha, "Juan")["codigo"], PEDRO_TG)

    # Sin transporte: nada
    h = auth_headers(client, "sin.transporte")
    assert client.get(TG, headers=h).status_code == 403
    assert client.get(f"{API}/conductores/sugerencias", headers=h).status_code == 403
    assert client.post(f"{TG}/codigos/mio", headers=h).status_code == 403

    # Consulta: mira y vincula SU Telegram, pero no genera enlaces de conductor ni borra
    h = auth_headers(client, "mira.transporte")
    assert client.get(TG, headers=h).status_code == 200
    assert client.get(f"{API}/conductores/sugerencias", headers=h).status_code == 200
    assert client.post(f"{TG}/codigos/mio", headers=h).status_code == 201
    assert client.post(f"{TG}/codigos", json={"conductor_nombre": "X"}, headers=h).status_code == 403
    assert client.delete(f"{TG}/codigos/{creado['id']}", headers=h).status_code == 403
    assert client.delete(f"{TG}/vinculos/{vinculo.vinculo_id}", headers=h).status_code == 403

    # Supervisor: genera enlaces, pero anular y desvincular piden 'eliminar'
    h = auth_headers(client, "supervisa.transporte")
    assert client.post(f"{TG}/codigos", json={"conductor_nombre": "X"}, headers=h).status_code == 201
    assert client.delete(f"{TG}/codigos/{creado['id']}", headers=h).status_code == 403
    assert client.delete(f"{TG}/vinculos/{vinculo.vinculo_id}", headers=h).status_code == 403

    # Superadmin (con la empresa en el header)
    hs = {**auth_headers(client, "superadmin"), "X-Empresa-Id": str(empresa.id)}
    estado = client.get(TG, headers=hs).json()
    assert estado["es_superadmin"] is True
    assert client.get(TG, headers=ha).json()["es_superadmin"] is False
    assert client.delete(f"{TG}/codigos/{creado['id']}", headers=hs).status_code == 204
    assert client.delete(f"{TG}/vinculos/{vinculo.vinculo_id}", headers=hs).status_code == 204


def test_la_pagina_nunca_devuelve_chat_id_ni_token(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    vincular_dueno(client, db_session, h)
    canjear(db_session, generar(client, h, "Pedro")["codigo"], PEDRO_TG)
    generar(client, h, "Juan")
    texto = client.get(TG, headers=h).text
    assert "chat_id" not in texto
    assert str(PEDRO_TG) not in texto and str(DUENO_TG) not in texto
    assert settings.TELEGRAM_BOT_TOKEN not in texto
    assert '"bot_usuario":"LactisPruebaBot"' in texto


# ============================================================ contexto y paywall
def test_contexto_del_conductor_no_es_superadmin(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    resultado = canjear(db_session, generar(client, h, "Pedro")["codigo"], PEDRO_TG)
    ctx = contexto_conductor(db_session.get(TelegramVinculo, resultado.vinculo_id))
    assert ctx.is_superadmin is False
    assert ctx.user_id == resultado.vinculo_id and ctx.ip == "telegram"
    assert ctx.empresa_ids == frozenset({base_datos["empresa_a"].id})
    assert not ctx.tiene_permiso("transporte", "administrar")
    assert not ctx.tiene_permiso("caja", "consultar")


def test_el_paywall_es_el_mismo_para_el_bot(client, base_datos, db_session):
    empresa = base_datos["empresa_a"]
    assert bloqueo_de_suscripcion(db_session, empresa.id) is None
    empresa.deleted_at = datetime.now(timezone.utc)
    db_session.commit()
    assert bloqueo_de_suscripcion(db_session, empresa.id) == {"code": "empresa_no_disponible"}
    assert vinculos_service.suscripcion_bloqueada(db_session, empresa.id) is True
    assert bloqueo_de_suscripcion(db_session, uuid.uuid4()) == {
        "code": "empresa_no_disponible"
    }
