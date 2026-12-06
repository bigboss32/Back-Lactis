"""El procesador del bot: lo que pasa con cada mensaje que le llega a Lactis por Telegram
antes de que se anote un peso.

Lo que el dueño pidió y estas pruebas cuidan:
- nada se pierde ni se hace dos veces: un update lo toma un solo hilo; si el proceso se
  muere a medias, el barrido lo retoma; a los 3 intentos se le pide al conductor que lo
  mande otra vez (y no se gastan más lecturas de la IA);
- «Cuánto me queda», «Lo de hoy», /viaticos, /hoy y /ayuda se contestan sin la IA, con
  las mismas cifras de la pantalla de viáticos;
- quien no está vinculado recibe la explicación hasta 3 veces al día, y si pega el enlace
  en el chat queda vinculado igual;
- la factura de la IA tiene tope por empresa y por día, contado ANTES de cada llamada;
- sin IA, sin suscripción o con el tope lleno, al conductor se le dice que guarde los
  recibos y al dueño el motivo real, una vez al día;
- una respuesta corta a una pregunta con botones («sí», «el 12») se entiende sin la IA;
- [Desvincular] solo lo puede tocar un dueño de esa empresa con permiso de eliminar.

Nada sale a internet: Telegram, Claude y la voz son falsos.
"""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.fechas import hoy_colombia
from app.modules.telegram import lectura, procesador, textos, vinculos_service, voz
from app.modules.telegram.cliente import ArchivoMuyGrande, TelegramError
from app.modules.telegram.decision import Opcion
from app.modules.telegram.models import (
    MOTIVO_SIN_IA,
    MOTIVO_SUSCRIPCION,
    MOTIVO_TOPE_IA,
    RESULTADO_ANOTADO,
    RESULTADO_PREGUNTA,
    UPDATE_ERROR,
    UPDATE_IGNORADO,
    UPDATE_PROCESADO,
    UPDATE_PROCESANDO,
    VINCULO_ACTIVO,
    VINCULO_CONDUCTOR,
    VINCULO_PENDIENTE,
    VINCULO_USUARIO,
    IaConsumo,
    TelegramMensaje,
    TelegramUpdate,
    TelegramVinculo,
)
from app.modules.telegram.nombres import clave_conductor
from app.modules.transporte.models import VehiculoGasto
from tests.conftest import TestingSessionLocal, auth_headers
from tests.test_transporte import crear_vehiculo, crear_viaje

BOT_ID = 123456
BOT = "LactisPruebaBot"
PEDRO_TG = 5001
DUENO_TG = 7001
EXTRANO_TG = 9001
API = "/api/v1/transporte"


# ================================================================== dobles
class TelegramFalso:
    """Guarda todo lo que el bot manda. `archivos` = {file_id: bytes} para las descargas;
    `falla_enviar` = excepción que lanza `enviar` (None = funciona)."""

    def __init__(self):
        self.enviados: list[dict] = []
        self.copias: list[dict] = []
        self.ediciones: list[dict] = []
        self.callbacks: list[dict] = []
        self.escribiendo: list[int] = []
        self.archivos: dict[str, bytes] = {}
        self.webhook: dict = {"url": "", "pending_update_count": 0}
        self.registrados: list[tuple[str, str]] = []
        self.borrados = 0
        self.falla_enviar: Exception | None = None

    def enviar(self, chat_id, texto, botones=None, responder_a=None, *, teclado=None, silencioso=False):
        if self.falla_enviar is not None:
            raise self.falla_enviar
        self.enviados.append(
            {"chat_id": chat_id, "texto": str(texto), "botones": botones, "responder_a": responder_a,
             "teclado": teclado, "silencioso": silencioso}
        )
        return 1000 + len(self.enviados)

    def copiar(self, chat_id, de_chat_id, message_id, *, silencioso=False):
        """copyMessage: va en `copias` (no en `enviados`, que son los textos)."""
        if self.falla_enviar is not None:
            raise self.falla_enviar
        self.copias.append({"chat_id": chat_id, "de_chat_id": de_chat_id, "message_id": message_id,
                            "silencioso": silencioso, "antes_de": len(self.enviados)})
        return 5000 + len(self.copias)

    def editar(self, chat_id, message_id, texto, botones=None):
        self.ediciones.append({"chat_id": chat_id, "message_id": message_id, "texto": texto})

    def editar_botones(self, chat_id, message_id, botones=None):
        self.ediciones.append({"chat_id": chat_id, "message_id": message_id, "botones": botones})

    def responder_callback(self, callback_id, texto=None, alerta=False):
        self.callbacks.append({"id": callback_id, "texto": texto, "alerta": alerta})
        return True

    def accion_escribiendo(self, chat_id):
        self.escribiendo.append(chat_id)

    def archivo(self, file_id):
        return f"archivos/{file_id}", len(self.archivos[file_id])

    def descargar(self, ruta, max_bytes):
        datos = self.archivos[ruta.split("/", 1)[1]]
        if len(datos) > max_bytes:
            raise ArchivoMuyGrande("descarga", 413, "muy grande")
        return datos

    def webhook_info(self):
        return dict(self.webhook)

    def set_webhook(self, url, secret):
        self.registrados.append((url, secret))

    def borrar_webhook(self):
        self.borrados += 1

    def cerrar(self):
        pass

    def a(self, chat_id) -> list[str]:
        return [e["texto"] for e in self.enviados if e["chat_id"] == chat_id]


class LectorFalso:
    """Reemplaza `lectura.leer`: corre el gancho de consumo como la de verdad y devuelve
    la lectura preparada (o lanza `error`)."""

    def __init__(self):
        self.llamadas: list[list[dict]] = []
        self.lectura = lectura.LecturaMensaje.model_validate(
            {
                "tipo": "gastos",
                "gastos": [{"valor_cop": 15000, "valor_literal": "15 mil", "categoria": "comida",
                            "concepto": "almuerzo", "lugar": None, "fecha": None}],
                "forma_pago": "el_conductor", "falta": "nada", "completa_anterior": False,
                "nota": None,
            }
        )
        self.uso = {"modelo": "claude-opus-5-5", "request_id": "req_1", "llamadas": 1}
        self.error: Exception | None = None

    def __call__(self, contenido, *, antes_de_cada_llamada=None):
        self.llamadas.append(contenido)
        if antes_de_cada_llamada is not None:
            antes_de_cada_llamada()
        if self.error is not None:
            raise self.error
        return self.lectura, self.uso


@pytest.fixture()
def bot(monkeypatch):
    """Bot «configurado» con valores de mentira, abierto para todas las empresas, con la
    IA configurada, procesando EN LÍNEA sobre la base de pruebas."""
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", f"{BOT_ID}:no-es-un-token-de-verdad")
    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_SECRET", "secreto-de-prueba")
    monkeypatch.setattr(settings, "TELEGRAM_BOT_USERNAME", BOT)
    monkeypatch.setattr(settings, "TELEGRAM_EMPRESAS_HABILITADAS", "*")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "llave-falsa")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", "openai")
    monkeypatch.setattr(procesador, "EN_LINEA", True)
    monkeypatch.setattr(procesador, "abrir_sesion", TestingSessionLocal)
    falso = TelegramFalso()
    monkeypatch.setattr(procesador, "nuevo_cliente", lambda: falso)
    monkeypatch.setattr(vinculos_service, "_nuevo_cliente", lambda: falso)
    monkeypatch.setattr(procesador, "_reducir_imagen", lambda datos, tipo: (datos, tipo))
    return falso


@pytest.fixture()
def lector(monkeypatch):
    falso = LectorFalso()
    monkeypatch.setattr(lectura, "leer", falso)
    return falso


@pytest.fixture()
def anotador(monkeypatch):
    """Reemplaza los puntos de entrada del anotador (que escribe otra tarea) y guarda con
    qué los llamó el procesador."""
    llamadas: dict[str, list] = {"gasto": [], "respuesta": [], "correccion": [], "callback": []}

    def gasto(db, cliente, entrante, leida, uso):
        llamadas["gasto"].append((entrante, leida, uso))

    def respuesta(db, cliente, entrante, mensaje_id, n, opcion):
        llamadas["respuesta"].append((entrante, mensaje_id, n, opcion))

    def correccion(db, cliente, entrante):
        llamadas["correccion"].append(entrante)

    def callback(db, cliente, cb):
        llamadas["callback"].append(cb)
        return procesador.RespuestaCallback("ok")

    monkeypatch.setattr(procesador, "atender_mensaje_de_gasto", gasto)
    monkeypatch.setattr(procesador, "atender_respuesta_escrita", respuesta)
    monkeypatch.setattr(procesador, "atender_correccion", correccion)
    monkeypatch.setattr(procesador, "atender_callback", callback)
    return llamadas


# ================================================================== ayudas
_siguiente = iter(range(1, 100_000))


def mensaje(user_id, texto=None, *, chat_type="private", fecha=None, **extra):
    """Un update de mensaje como lo manda Telegram."""
    update_id = next(_siguiente)
    momento = fecha or datetime.now(timezone.utc)
    cuerpo = {
        "message_id": update_id,
        "date": int(momento.timestamp()),
        "chat": {"id": user_id, "type": chat_type},
        "from": {"id": user_id, "is_bot": False, "first_name": "Pedro", "username": f"u{user_id}"},
        **extra,
    }
    if texto is not None:
        cuerpo["text"] = texto
    return {"update_id": update_id, "message": cuerpo}


def toque(user_id, data, *, texto="Aviso", chat_id=None, message_id=77):
    update_id = next(_siguiente)
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}",
            "from": {"id": user_id, "is_bot": False, "first_name": "Ana"},
            "message": {"message_id": message_id, "chat": {"id": chat_id or user_id, "type": "private"},
                        "text": texto},
            "data": data,
        },
    }


def llega(datos):
    """Lo que hace el webhook (guardar) y lo que hace el hilo (procesar)."""
    with TestingSessionLocal() as s:
        assert procesador.guardar_update(s, datos, BOT_ID)
    return procesador.procesar_update(BOT_ID, datos["update_id"])


def fila(db, datos) -> TelegramUpdate:
    db.expire_all()
    return db.get(TelegramUpdate, (BOT_ID, datos["update_id"]))


def vincular_conductor(db, empresa, nombre="Pedro Pérez", telegram_user_id=PEDRO_TG):
    vinculo = TelegramVinculo(
        empresa_id=empresa.id, tipo=VINCULO_CONDUCTOR, conductor_nombre=nombre,
        conductor_clave=clave_conductor(nombre), telegram_user_id=telegram_user_id,
        chat_id=telegram_user_id, estado=VINCULO_ACTIVO,
    )
    db.add(vinculo)
    db.commit()
    return vinculo


def vincular_dueno(db, empresa, usuario, telegram_user_id=DUENO_TG, estado=VINCULO_ACTIVO):
    vinculo = TelegramVinculo(
        empresa_id=empresa.id, tipo=VINCULO_USUARIO, usuario_id=usuario.id,
        telegram_user_id=telegram_user_id, chat_id=telegram_user_id, estado=estado,
        telegram_usuario="eldueno",
    )
    db.add(vinculo)
    db.commit()
    return vinculo


def viaje_con_viaticos(client, h, entregado="100000", gastos=()):
    """Un viaje en curso de Pedro Pérez que salió hoy, con una entrega y sus gastos."""
    hoy = hoy_colombia().isoformat()
    vehiculo = crear_vehiculo(client, h)
    viaje = crear_viaje(
        client, h, vehiculo["id"], conductor_nombre="Pedro Pérez", fecha_salida=hoy,
        origen="San José", destino="Bogotá",
    )
    base = f"{API}/viajes/{viaje['id']}/viaticos"
    r = client.post(f"{base}/entregas", json={"fecha": hoy, "valor": entregado}, headers=h)
    assert r.status_code == 201, r.text
    for concepto, valor in gastos:
        r = client.post(f"{base}/gastos", json={"fecha": hoy, "concepto": concepto, "valor": valor},
                        headers=h)
        assert r.status_code == 201, r.text
    return viaje


# ============================================================= toma (A11)
def test_un_update_lo_toma_un_solo_hilo_y_se_retoma_si_el_proceso_murio(
    base_datos, db_session, bot
):
    datos = mensaje(EXTRANO_TG, "hola")
    with TestingSessionLocal() as s:
        assert procesador.guardar_update(s, datos, BOT_ID)
        assert not procesador.guardar_update(s, datos, BOT_ID)  # Telegram lo reenvió
    assert procesador.procesar_update(BOT_ID, datos["update_id"]) == UPDATE_PROCESADO
    # Ya procesado: otro hilo que llegue tarde no hace nada
    assert procesador.procesar_update(BOT_ID, datos["update_id"]) is None
    assert len(bot.a(EXTRANO_TG)) == 1

    # Un 'procesando' de hace 5 minutos es de un hilo vivo: no se toca
    f = fila(db_session, datos)
    f.estado, f.tomado_en = UPDATE_PROCESANDO, datetime.now(timezone.utc) - timedelta(minutes=5)
    db_session.commit()
    assert procesador.procesar_update(BOT_ID, datos["update_id"]) is None
    # De hace 11 minutos: el proceso murió a medias y se retoma
    fila(db_session, datos).tomado_en = datetime.now(timezone.utc) - timedelta(minutes=11)
    db_session.commit()
    assert procesador.procesar_update(BOT_ID, datos["update_id"]) == UPDATE_PROCESADO
    assert fila(db_session, datos).intentos == 2
    # Y como ya le había contestado, el reproceso no le repite la respuesta
    assert len(bot.a(EXTRANO_TG)) == 1


def test_error_pasajero_se_reintenta_y_al_tercero_se_le_pide_que_lo_mande_otra_vez(
    base_datos, db_session, bot, lector, anotador
):
    vincular_conductor(db_session, base_datos["empresa_a"])
    lector.error = lectura.LecturaFallida("ia_red", transitoria=True)
    datos = mensaje(PEDRO_TG, "almuerzo 15 mil")

    assert llega(datos) == UPDATE_ERROR
    assert fila(db_session, datos).error == "ia_red"
    assert bot.a(PEDRO_TG) == [textos.demorando()]

    # El barrido lo retoma después de la espera (2 min por intento)
    luego = datetime.now(timezone.utc) + timedelta(hours=1)
    assert procesador.barrer_pendientes(luego) == 1
    assert fila(db_session, datos).intentos == 2
    # El mismo barrido no lo vuelve a tomar enseguida: espera otra vez desde ese intento
    assert procesador.barrer_pendientes(luego) == 0
    assert procesador.barrer_pendientes(luego + timedelta(hours=1)) == 1
    f = fila(db_session, datos)
    assert (f.estado, f.intentos) == (UPDATE_ERROR, 3)
    assert bot.a(PEDRO_TG) == [textos.demorando(), textos.no_pude_leer("almuerzo 15 mil")]
    # Ya no se retoma más: cada intento era una lectura de la IA
    assert procesador.barrer_pendientes(luego + timedelta(hours=2)) == 0
    consumo = db_session.scalars(select(IaConsumo)).one()
    assert consumo.lecturas == 3
    assert anotador["gasto"] == []


def test_barrido_cierra_el_colgado_sin_intentos_y_corre_las_tareas(
    base_datos, db_session, bot, monkeypatch
):
    vincular_conductor(db_session, base_datos["empresa_a"])
    colgado = mensaje(PEDRO_TG, "peaje 12500")
    viejo = mensaje(EXTRANO_TG, "hola")
    with TestingSessionLocal() as s:
        procesador.guardar_update(s, colgado, BOT_ID)
        procesador.guardar_update(s, viejo, BOT_ID)
    hace_rato = datetime.now(timezone.utc) - timedelta(minutes=30)
    f = fila(db_session, colgado)
    f.estado, f.intentos, f.tomado_en = UPDATE_PROCESANDO, 3, hace_rato
    db_session.commit()
    v = fila(db_session, viejo)
    v.estado, v.recibido_en = UPDATE_PROCESADO, datetime.now(timezone.utc) - timedelta(days=91)
    db_session.commit()
    corridas = []
    monkeypatch.setattr(
        procesador, "tareas_barrido", [*procesador.tareas_barrido, lambda db, ahora: corridas.append(ahora)]
    )

    procesador.barrer_pendientes()

    f = fila(db_session, colgado)
    assert (f.estado, f.error) == (UPDATE_ERROR, "no_termino")
    assert bot.a(PEDRO_TG) == [textos.no_pude_leer("peaje 12500")]
    assert fila(db_session, viejo) is None  # procesado de hace más de 90 días: se borra
    assert len(corridas) == 1


def test_sin_bot_configurado_el_barrido_no_corre(base_datos, db_session, bot, monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "")
    assert procesador.barrer_pendientes() == 0
    assert procesador.iniciar_barrido() is None


# ======================================================= desconocidos y vincular
def test_al_desconocido_se_le_contesta_tres_veces_al_dia(base_datos, db_session, bot):
    for _ in range(5):
        llega(mensaje(EXTRANO_TG, "hola, buenas"))
    assert bot.a(EXTRANO_TG) == [textos.desconocido()] * 3


def test_start_vincula_con_teclado_fijo_y_avisa_al_dueno_sin_sonido(
    client, base_datos, db_session, bot
):
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    codigo = client.post(f"{API}/telegram/codigos", json={"conductor_nombre": "Pedro Pérez"},
                         headers=h).json()["codigo"]

    assert llega(mensaje(PEDRO_TG, f"/start {codigo}")) == UPDATE_PROCESADO

    bienvenida = next(e for e in bot.enviados if e["chat_id"] == PEDRO_TG)
    assert bienvenida["texto"] == textos.bienvenida_conductor("Pedro Pérez", "Quesera A")
    assert bienvenida["teclado"] == [["Cuánto me queda", "Lo de hoy"]]
    aviso = next(e for e in bot.enviados if e["chat_id"] == DUENO_TG)
    assert aviso["silencioso"] is True  # informativo: sin sonido (U4)
    assert aviso["botones"][0][0]["callback_data"].startswith("dv:")


def test_el_enlace_pegado_en_el_chat_tambien_vincula(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    creado = client.post(f"{API}/telegram/codigos", json={"conductor_nombre": "Pedro Pérez"},
                         headers=h).json()
    llega(mensaje(PEDRO_TG, f"me mandaron esto {creado['enlace']}"))
    db_session.expire_all()
    vinculo = db_session.scalars(select(TelegramVinculo)).one()
    assert (vinculo.telegram_user_id, vinculo.conductor_nombre) == (PEDRO_TG, "Pedro Pérez")
    # Un código que no sirve se contesta como tal
    llega(mensaje(EXTRANO_TG, "/start Ab_cd-EF0123456789xyzQ"))
    assert bot.a(EXTRANO_TG) == [textos.codigo_invalido()]


def test_el_chat_del_dueno_es_para_avisos(base_datos, db_session, bot):
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"], estado=VINCULO_PENDIENTE)
    llega(mensaje(DUENO_TG, "hola"))
    assert bot.a(DUENO_TG) == [textos.dueno_falta_confirmar()]
    db_session.scalars(select(TelegramVinculo)).one().estado = VINCULO_ACTIVO
    db_session.commit()
    llega(mensaje(DUENO_TG, "/ayuda"))
    llega(mensaje(DUENO_TG, "almuerzo 15 mil"))
    assert bot.a(DUENO_TG)[1:] == [textos.ayuda_dueno(), textos.dueno_otra_cosa()]


def test_grupos_y_editados(base_datos, db_session, bot, anotador):
    vincular_conductor(db_session, base_datos["empresa_a"])
    grupo = mensaje(PEDRO_TG, "almuerzo 15 mil", chat_type="group")
    assert llega(grupo) == UPDATE_IGNORADO
    editado = mensaje(PEDRO_TG, "almuerzo 15 mil")
    editado["edited_message"] = editado.pop("message")
    assert llega(editado) == UPDATE_PROCESADO
    assert bot.enviados[-1]["texto"] == textos.mensaje_editado()
    assert bot.enviados[-1]["responder_a"] == editado["edited_message"]["message_id"]
    assert anotador["gasto"] == []


# ========================================================= consultas sin Claude
def test_saldo_lo_de_hoy_y_ayuda_se_contestan_sin_la_ia(client, base_datos, db_session, bot, lector):
    vincular_conductor(db_session, base_datos["empresa_a"])
    h = auth_headers(client, "admin.a")
    viaje_con_viaticos(client, h, "100000", [("almuerzo", "15000"), ("peaje", "12500")])

    llega(mensaje(PEDRO_TG, "/viaticos"))
    llega(mensaje(PEDRO_TG, "Cuánto me queda"))
    llega(mensaje(PEDRO_TG, "lo de hoy"))
    llega(mensaje(PEDRO_TG, "/ayuda"))

    saldo = (
        "Viaje #1, San José → Bogotá:\n"
        "Le entregaron $100.000 y ha gastado $27.500.\n"
        "Le quedan $72.500."
    )
    respuestas = bot.a(PEDRO_TG)
    assert respuestas[0] == saldo and respuestas[1] == saldo
    # Los renglones van en el orden de la pantalla de viáticos; en SQLite dos gastos del
    # mismo segundo empatan, así que aquí solo se mira que estén los dos.
    renglones = respuestas[2].split("\n")
    assert renglones[0] == "Hoy en el viaje #1:"
    assert sorted(renglones[1:3]) == ["• almuerzo $15.000", "• peaje $12.500"]
    assert renglones[3:] == ["Total $27.500.", "Le quedan $72.500 de viáticos."]
    assert respuestas[3] == textos.ayuda_conductor()
    assert bot.enviados[3]["teclado"] == [["Cuánto me queda", "Lo de hoy"]]
    assert lector.llamadas == []


def test_sin_viaje_en_curso_el_saldo_lo_dice(base_datos, db_session, bot):
    vincular_conductor(db_session, base_datos["empresa_a"])
    llega(mensaje(PEDRO_TG, "/hoy"))
    assert bot.a(PEDRO_TG) == [textos.consulta_sin_viaje()]


def test_deshacer_va_a_la_correccion_y_lo_raro_no_se_lee(base_datos, db_session, bot, anotador, lector):
    vincular_conductor(db_session, base_datos["empresa_a"])
    llega(mensaje(PEDRO_TG, "/deshacer"))
    assert len(anotador["correccion"]) == 1
    llega(mensaje(PEDRO_TG, None, sticker={"file_id": "s1"}))
    assert bot.a(PEDRO_TG) == [textos.tipo_no_soportado()]
    assert lector.llamadas == []


# ============================================================ el gasto (§1.6)
def test_el_gasto_se_lee_y_pasa_al_anotador_con_la_fecha_del_mensaje(
    base_datos, db_session, bot, lector, anotador
):
    vincular_conductor(db_session, base_datos["empresa_a"])
    # Las 8 p. m. del 3 dic en Colombia ya es 4 dic en UTC: vale la fecha de Colombia
    momento = datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc)
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil", fecha=momento,
                  forward_origin={"type": "user"}, reply_to_message={"message_id": 33}))

    (entrante, leida, uso), = anotador["gasto"]
    assert entrante.fecha_mensaje == date(2026, 12, 3)
    assert entrante.momento == momento
    assert (entrante.clase, entrante.texto) == ("texto", "almuerzo 15 mil")
    assert entrante.reenviado is True and entrante.responde_a == 33
    assert leida is lector.lectura and uso is lector.uso
    texto_claude = lector.llamadas[0][-1]["text"]
    assert "<mensaje>almuerzo 15 mil</mensaje>" in texto_claude
    assert bot.escribiendo == [PEDRO_TG]
    assert db_session.scalars(select(IaConsumo)).one().lecturas == 1
    db_session.expire_all()
    assert db_session.scalars(select(TelegramVinculo)).one().ultimo_mensaje_en is not None


def test_empresa_no_habilitada_no_lee_pero_contesta(base_datos, db_session, bot, lector, monkeypatch):
    """Con el bot apagado para la empresa no se lee nada con Claude, pero el conductor no
    se queda sin respuesta (antes el gasto se perdía en silencio): se le pide que guarde
    el recibo, y el dueño se entera una vez al día."""
    monkeypatch.setattr(settings, "TELEGRAM_EMPRESAS_HABILITADAS", str(base_datos["empresa_b"].id))
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    assert llega(mensaje(PEDRO_TG, "almuerzo 15 mil")) == UPDATE_PROCESADO
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    assert lector.llamadas == []
    assert bot.a(PEDRO_TG) == ["Ahora no puedo anotar gastos. Guárdeme los recibos y avísele al dueño."] * 2
    assert bot.a(DUENO_TG) == [textos.aviso_dueno_bot_apagado()]
    motivos = db_session.scalars(select(TelegramMensaje.motivo)).all()
    assert motivos == ["bot_apagado", "bot_apagado"]
    # «Cuánto me queda» no mueve plata: se contesta igual
    llega(mensaje(PEDRO_TG, textos.TECLADO_CUANTO_ME_QUEDA))
    assert bot.a(PEDRO_TG)[-1] == textos.consulta_sin_viaje()


def test_sin_ia_se_le_dice_que_guarde_los_recibos_y_al_dueno_una_vez_al_dia(
    base_datos, db_session, bot, lector, monkeypatch
):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))

    assert bot.a(PEDRO_TG) == [textos.no_puedo_anotar_ahora()] * 2
    assert bot.a(DUENO_TG) == [textos.aviso_dueno_sin_ia()]
    avisos_dueno = [e for e in bot.enviados if e["chat_id"] == DUENO_TG]
    assert avisos_dueno[0]["silencioso"] is False  # pide acción: con sonido
    motivos = db_session.scalars(select(TelegramMensaje.motivo)).all()
    assert motivos == [MOTIVO_SIN_IA, MOTIVO_SIN_IA]
    assert lector.llamadas == []


def test_suscripcion_bloqueada_no_anota(base_datos, db_session, bot, lector):
    vincular_conductor(db_session, base_datos["empresa_a"])
    base_datos["empresa_a"].deleted_at = datetime.now(timezone.utc)
    db_session.commit()
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert bot.a(PEDRO_TG) == [textos.no_puedo_anotar_ahora()]
    assert db_session.scalars(select(TelegramMensaje.motivo)).all() == [MOTIVO_SUSCRIPCION]
    assert lector.llamadas == []


def test_tope_de_lecturas_corta_antes_de_llamar(
    base_datos, db_session, bot, lector, anotador, monkeypatch
):
    monkeypatch.setattr(settings, "TELEGRAM_MAX_LECTURAS_DIA_EMPRESA", 1)
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    assert len(anotador["gasto"]) == 1
    assert bot.a(PEDRO_TG) == [textos.no_puedo_anotar_ahora()]
    assert bot.a(DUENO_TG) == [textos.aviso_dueno_tope_lecturas()]
    assert db_session.scalars(select(TelegramMensaje.motivo)).all() == [MOTIVO_TOPE_IA]
    assert db_session.scalars(select(IaConsumo)).one().lecturas == 1


def test_consumir_es_un_tope_atomico_por_empresa_global_y_de_voz(base_datos, db_session, monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_MAX_LECTURAS_DIA_EMPRESA", 2)
    monkeypatch.setattr(settings, "TELEGRAM_MAX_LECTURAS_DIA_GLOBAL", 3)
    monkeypatch.setattr(settings, "VOZ_MAX_MINUTOS_DIA_EMPRESA", 1)
    a, b = base_datos["empresa_a"].id, base_datos["empresa_b"].id
    procesador.consumir(db_session, a, lecturas=1)
    procesador.consumir(db_session, a, lecturas=1)
    with pytest.raises(procesador.TopeAlcanzado) as tope:
        procesador.consumir(db_session, a, lecturas=1)
    assert tope.value.cual == procesador.TOPE_LECTURAS_EMPRESA
    procesador.consumir(db_session, b, lecturas=1)
    with pytest.raises(procesador.TopeAlcanzado) as tope:
        procesador.consumir(db_session, b, lecturas=1)  # 4 en total pasa el global de 3
    assert tope.value.cual == procesador.TOPE_LECTURAS_GLOBAL
    procesador.consumir(db_session, a, segundos=50)
    with pytest.raises(procesador.TopeAlcanzado) as tope:
        procesador.consumir(db_session, a, segundos=11)
    assert tope.value.cual == procesador.TOPE_VOZ
    db_session.commit()
    filas = {f.empresa_id: (f.lecturas, f.segundos_voz) for f in db_session.scalars(select(IaConsumo))}
    assert filas == {a: (2, 50), b: (1, 0)}  # lo rechazado no quedó sumado


def test_la_rafaga_se_avisa_una_vez_y_no_se_lee(base_datos, db_session, bot, lector, anotador):
    vincular_conductor(db_session, base_datos["empresa_a"])
    for i in range(20):
        with TestingSessionLocal() as s:
            procesador.guardar_update(s, mensaje(PEDRO_TG, f"cosa {i}"), BOT_ID)
    primero = mensaje(PEDRO_TG, "almuerzo 15 mil")
    segundo = mensaje(PEDRO_TG, "peaje 12500")
    assert llega(primero) == UPDATE_IGNORADO
    assert llega(segundo) == UPDATE_IGNORADO
    assert bot.a(PEDRO_TG) == [textos.muchos_mensajes()]
    assert lector.llamadas == []


def test_errores_de_la_ia_que_no_se_arreglan_reintentando(
    base_datos, db_session, bot, lector, anotador
):
    vincular_conductor(db_session, base_datos["empresa_a"])
    lector.error = lectura.LecturaFallida("ia_rechazo", transitoria=False)
    assert llega(mensaje(PEDRO_TG, "almuerzo 15 mil")) == UPDATE_PROCESADO
    lector.error = lectura.LecturaFallida("ia_config:AuthenticationError", transitoria=False)
    assert llega(mensaje(PEDRO_TG, "peaje 12500")) == UPDATE_PROCESADO
    assert bot.a(PEDRO_TG) == [textos.no_pude_leer_bien(), textos.error_del_sistema()]
    resultados = db_session.scalars(
        select(TelegramMensaje.resultado).order_by(TelegramMensaje.created_at)
    ).all()
    assert sorted(resultados) == ["error", "no_anotado"]


# ============================================================ U3 y continuación
def pregunta_abierta(db, vinculo, *, clase="duplicado", opciones=None, acepta_cifra=False):
    opciones = opciones if opciones is not None else [
        Opcion("Sí, era el mismo", "mismo", "si").a_dict(),
        Opcion("No, es otro", "otro", "no").a_dict(),
    ]
    m = TelegramMensaje(
        empresa_id=vinculo.empresa_id, vinculo_id=vinculo.id, bot_id=BOT_ID,
        update_id=next(_siguiente), chat_id=PEDRO_TG, telegram_message_id=1,
        fecha_mensaje=datetime.now(timezone.utc), clase="texto", texto="almuerzo 15 mil",
        resultado=RESULTADO_PREGUNTA, respuesta_message_id=900, n_pregunta=2,
        pregunta={"clase": clase, "texto": "¿?", "clave": "dup:0", "n": 2, "opciones": opciones,
                  "acepta_cifra": acepta_cifra},
    )
    db.add(m)
    db.commit()
    return m


def test_respuesta_escrita_a_la_pregunta_sin_la_ia(base_datos, db_session, bot, lector, anotador):
    vinculo = vincular_conductor(db_session, base_datos["empresa_a"])
    abierta = pregunta_abierta(db_session, vinculo)

    llega(mensaje(PEDRO_TG, "sí señor"))
    (_, mensaje_id, n, opcion), = anotador["respuesta"]
    assert (mensaje_id, n, opcion.valor) == (abierta.id, 2, "mismo")

    llega(mensaje(PEDRO_TG, "gracias"))
    assert bot.enviados[-1]["texto"] == textos.toque_un_boton()
    assert bot.enviados[-1]["responder_a"] == 900  # reply a la pregunta

    # Con una cifra, y la pregunta no es de valor: es un gasto nuevo
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    assert len(lector.llamadas) == 1 and len(anotador["gasto"]) == 1


def test_un_gasto_sin_cifra_con_un_boton_pendiente_se_lee_y_no_se_pierde(
    base_datos, db_session, bot, lector, anotador
):
    """Con «¿De cuál viaje?» abierta, «cena» (o «acpm», «hotel») es OTRO gasto: antes
    recibía «Tóqueme uno de los botones…» y quedaba sin leer ni anotar, sin decírselo."""
    vinculo = vincular_conductor(db_session, base_datos["empresa_a"])
    pregunta_abierta(db_session, vinculo, clase="viaje_cual", opciones=[
        Opcion("#13 a Bogotá (salió 4 dic)", "v13", palabras=("13", "bogota")).a_dict(),
        Opcion("#14 a Neiva (salió 4 dic)", "v14", palabras=("14", "neiva")).a_dict(),
        Opcion("Ninguno", "ninguno", "no").a_dict(),
    ])

    for texto in ("cena", "acpm de la bomba"):
        llega(mensaje(PEDRO_TG, texto))
    assert len(lector.llamadas) == 2 and len(anotador["gasto"]) == 2
    assert textos.toque_un_boton() not in bot.a(PEDRO_TG)

    # Un intento de contestar sin tocar el botón sigue pidiendo el botón, sin leerlo
    for texto in ("¿cuál?", "el primero", "ese mismo"):
        llega(mensaje(PEDRO_TG, texto))
        assert bot.enviados[-1]["texto"] == textos.toque_un_boton()
    # El destino de un botón lo contesta
    llega(mensaje(PEDRO_TG, "el de Neiva"))
    assert anotador["respuesta"][-1][3].valor == "v14"
    assert len(lector.llamadas) == 2


def test_la_continuacion_le_pasa_a_claude_el_mensaje_anterior(
    base_datos, db_session, bot, lector, anotador
):
    vinculo = vincular_conductor(db_session, base_datos["empresa_a"])
    anterior = pregunta_abierta(db_session, vinculo, clase="falta_dato", opciones=[])
    vinculo.pregunta_pendiente_id = anterior.id
    db_session.commit()

    llega(mensaje(PEDRO_TG, "era un almuerzo", reply_to_message={"message_id": 900}))

    (entrante, _, _), = anotador["gasto"]
    assert entrante.anterior_id == anterior.id and entrante.responde_a_anterior is True
    assert "<mensaje_anterior>almuerzo 15 mil</mensaje_anterior>" in lector.llamadas[0][-1]["text"]


# ============================================================ fotos, PDF y voz
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200
PDF = b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n%%EOF"


def test_la_foto_se_baja_y_va_antes_del_texto(base_datos, db_session, bot, lector, anotador):
    vincular_conductor(db_session, base_datos["empresa_a"])
    bot.archivos["F1"] = JPEG
    llega(mensaje(PEDRO_TG, None, caption="almuerzo", photo=[
        {"file_id": "F0", "file_unique_id": "U0", "file_size": 10, "width": 90, "height": 90},
        {"file_id": "F1", "file_unique_id": "U1", "file_size": 204, "width": 1280, "height": 960},
    ]))
    (entrante, _, _), = anotador["gasto"]
    assert (entrante.clase, entrante.archivo_unique_id, entrante.archivo_tipo) == ("foto", "U1", "image/jpeg")
    assert entrante.archivo == JPEG and entrante.texto == "almuerzo"
    bloques = lector.llamadas[0]
    assert bloques[0]["type"] == "image" and bloques[-1]["type"] == "text"


def test_pdf_admitido_y_documento_que_no_se_puede_leer(base_datos, db_session, bot, lector, anotador):
    vincular_conductor(db_session, base_datos["empresa_a"])
    bot.archivos["P1"] = PDF
    bot.archivos["Z1"] = b"PK\x03\x04 un zip"
    llega(mensaje(PEDRO_TG, None, document={"file_id": "P1", "file_unique_id": "UP", "file_size": len(PDF)}))
    llega(mensaje(PEDRO_TG, None, document={"file_id": "Z1", "file_unique_id": "UZ", "file_size": 14}))
    assert lector.llamadas[0][0]["type"] == "document"
    assert len(anotador["gasto"]) == 1
    assert bot.a(PEDRO_TG) == [textos.archivo_no_soportado()]


def test_la_foto_ya_anotada_no_se_vuelve_a_leer(client, base_datos, db_session, bot, lector):
    vinculo = vincular_conductor(db_session, base_datos["empresa_a"])
    h = auth_headers(client, "admin.a")
    viaje_con_viaticos(client, h, "100000", [("almuerzo", "45500")])
    m = TelegramMensaje(
        empresa_id=vinculo.empresa_id, vinculo_id=vinculo.id, bot_id=BOT_ID,
        update_id=next(_siguiente), chat_id=PEDRO_TG, telegram_message_id=1,
        fecha_mensaje=datetime.now(timezone.utc), clase="foto", archivo_unique_id="U9",
        resultado=RESULTADO_ANOTADO,
    )
    db_session.add(m)
    db_session.flush()
    db_session.scalars(select(VehiculoGasto)).one().telegram_mensaje_id = m.id
    db_session.commit()

    llega(mensaje(PEDRO_TG, None, photo=[{"file_id": "F9", "file_unique_id": "U9", "file_size": 5}]))
    assert bot.a(PEDRO_TG) == [textos.foto_repetida(hoy_colombia(), hoy_colombia(), [("almuerzo", 45500)])]
    assert lector.llamadas == []


def test_voz_se_transcribe_cobrando_los_segundos_antes(
    base_datos, db_session, bot, lector, anotador, monkeypatch
):
    vincular_conductor(db_session, base_datos["empresa_a"])
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "llave-falsa")
    monkeypatch.setattr(
        voz, "transcribir",
        lambda audio, mime, **kw: voz.Transcripcion("tanqueé ciento ochenta mil en Puerto Boyacá", 9),
    )
    bot.archivos["V1"] = b"o" * 100
    llega(mensaje(PEDRO_TG, None, voice={"file_id": "V1", "file_unique_id": "UV", "duration": 8,
                                         "file_size": 100, "mime_type": "audio/ogg"}))
    (entrante, _, _), = anotador["gasto"]
    assert entrante.transcripcion == "tanqueé ciento ochenta mil en Puerto Boyacá"
    assert entrante.segundos_voz == 9
    assert "<transcripcion>" in lector.llamadas[0][-1]["text"]
    # Se cobraron 8 antes de llamar y el segundo de más que reportó el proveedor después
    assert db_session.scalars(select(IaConsumo)).one().segundos_voz == 9

    # Larga: ni se baja
    llega(mensaje(PEDRO_TG, None, voice={"file_id": "V2", "file_unique_id": "U2", "duration": 121}))
    # Sin llave de voz
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    llega(mensaje(PEDRO_TG, None, voice={"file_id": "V1", "file_unique_id": "U3", "duration": 3}))
    assert bot.a(PEDRO_TG) == [textos.voz_muy_larga(), textos.voz_no_disponible()]


# ================================================================= callbacks
def test_desvincular_desde_telegram_solo_un_dueno_con_permiso(base_datos, db_session, bot):
    conductor = vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    # Un extraño (o el dueño de otra empresa) no puede
    vincular_dueno(db_session, base_datos["empresa_b"], base_datos["admin_b"], telegram_user_id=7002)
    llega(toque(7002, f"dv:{conductor.id.hex}"))
    assert bot.callbacks[-1] == {"id": bot.callbacks[-1]["id"], "texto": textos.no_puede_desvincular(),
                                 "alerta": True}
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, conductor.id).deleted_at is None

    llega(toque(DUENO_TG, f"dv:{conductor.id.hex}", texto="Pedro vinculó su Telegram"))
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, conductor.id).deleted_at is not None
    assert bot.ediciones[-1]["texto"] == "Pedro vinculó su Telegram\n\nDesvinculado por Admin.A Prueba."
    assert bot.a(PEDRO_TG) == [textos.conductor_desvinculado()]
    # Doble toque: ya quedó
    llega(toque(DUENO_TG, f"dv:{conductor.id.hex}"))
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()


def test_los_demas_botones_van_al_anotador_y_el_toque_siempre_se_contesta(
    base_datos, db_session, bot, anotador, monkeypatch
):
    llega(toque(PEDRO_TG, "dz:abc"))
    assert anotador["callback"][0].prefijo == "dz"
    assert bot.callbacks[-1]["texto"] == "ok"

    def revienta(db, cliente, cb):
        raise RuntimeError("se cayó")

    monkeypatch.setattr(procesador, "atender_callback", revienta)
    datos = toque(PEDRO_TG, "pq:abc:1:0")
    assert llega(datos) == UPDATE_ERROR
    assert bot.callbacks[-1]["id"] == datos["callback_query"]["id"]


def test_un_telegram_que_bloqueo_el_bot_no_se_reintenta(base_datos, db_session, bot):
    bot.falla_enviar = TelegramError("sendMessage", 403, "Forbidden: bot was blocked by the user")
    datos = mensaje(EXTRANO_TG, "hola")
    assert llega(datos) == UPDATE_ERROR
    f = fila(db_session, datos)
    assert f.intentos == 3 and f.error == "telegram_403"
    assert procesador.barrer_pendientes(datetime.now(timezone.utc) + timedelta(hours=1)) == 0


def test_el_gasto_llega_al_anotador_de_verdad(base_datos, db_session, bot, lector):
    """El procesador le pasa el gasto al anotador (anotador.py, sus pruebas están en
    test_telegram_anotar.py). Sin viaje en curso no se anota nada: se le dice al
    conductor y el mensaje queda reenviado al dueño."""
    vincular_conductor(db_session, base_datos["empresa_a"])
    datos = mensaje(PEDRO_TG, "almuerzo 15 mil")
    assert llega(datos) == UPDATE_PROCESADO
    assert db_session.scalars(select(VehiculoGasto)).all() == []
    assert db_session.scalars(select(TelegramMensaje.resultado)).all() == ["reenviado"]
    assert len(bot.a(PEDRO_TG)) == 1
