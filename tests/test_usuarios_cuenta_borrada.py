"""Crear un usuario cuyo correo/username lo ocupa una cuenta BORRADA.

El UNIQUE de `usuarios.correo` y `usuarios.username` no filtra `deleted_at`, así
que una cuenta eliminada desde la pantalla sigue ocupando sus datos. Antes la
validación no la veía (preguntaba solo por las vivas), el INSERT chocaba contra
la base y el usuario recibía un 500 sin explicación. Ahora la cuenta se reutiliza
y la respuesta dice quién la había eliminado.
"""
import uuid

from tests.conftest import PASSWORD, auth_headers, login


def _roles_por_nombre(client, headers) -> dict[str, str]:
    respuesta = client.get("/api/v1/roles?page_size=100", headers=headers)
    assert respuesta.status_code == 200, respuesta.text
    return {rol["nombre"]: rol["id"] for rol in respuesta.json()["items"]}


def _payload(correo: str, username: str, **cambios) -> dict:
    datos = {
        "nombre": "Luis",
        "apellido": "Garzon",
        "documento": "1006418858",
        "correo": correo,
        "telefono": "3107591924",
        "username": username,
        "password": PASSWORD,
    }
    datos.update(cambios)
    return datos


def test_crear_reactiva_la_cuenta_borrada(client, base_datos):
    headers = auth_headers(client, "admin.a")
    roles = _roles_por_nombre(client, headers)

    creado = client.post(
        "/api/v1/usuarios",
        json=_payload("vuelve@pruebas.com", "luis.sanabria", rol_ids=[roles["Auxiliar"]]),
        headers=headers,
    )
    assert creado.status_code == 201, creado.text
    usuario_id = creado.json()["id"]

    # Una sesión abierta antes de eliminar: al reactivar debe quedar revocada
    tokens = login(client, "luis.sanabria")

    eliminado = client.delete(f"/api/v1/usuarios/{usuario_id}", headers=headers)
    assert eliminado.status_code == 204, eliminado.text

    # El listado ya no lo muestra, pero el correo y el username siguen ocupados
    visibles = client.get("/api/v1/usuarios?page_size=100", headers=headers).json()["items"]
    assert usuario_id not in {u["id"] for u in visibles}

    reactivado = client.post(
        "/api/v1/usuarios",
        json=_payload(
            "vuelve@pruebas.com",
            "luis.sanabria",
            nombre="Luis Alfonso",
            documento="12259244",
            password="OtraClave123*",
            rol_ids=[roles["Consulta"]],
        ),
        headers=headers,
    )
    assert reactivado.status_code == 201, reactivado.text
    cuerpo = reactivado.json()
    assert cuerpo["id"] == usuario_id, "se reutiliza la misma fila, no se crea otra"
    assert cuerpo["reactivado"] is True
    assert cuerpo["eliminado_por"] == "Admin.A Prueba"
    assert cuerpo["eliminado_en"] is not None
    assert cuerpo["nombre"] == "Luis Alfonso"
    assert cuerpo["documento"] == "12259244"
    assert [rol["nombre"] for rol in cuerpo["roles"]] == ["Consulta"]

    # La contraseña es la del formulario nuevo; la vieja ya no sirve
    login(client, "luis.sanabria", "OtraClave123*")

    # Y el refresh token de la cuenta borrada no revive con ella
    viejo = client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert viejo.status_code == 401, viejo.text


def test_cuenta_borrada_de_otra_empresa_no_se_reactiva(client, base_datos):
    headers_a = auth_headers(client, "admin.a")
    headers_b = auth_headers(client, "admin.b")
    roles = _roles_por_nombre(client, headers_a)

    creado = client.post(
        "/api/v1/usuarios",
        json=_payload("ajena@pruebas.com", "ajena", rol_ids=[roles["Auxiliar"]]),
        headers=headers_a,
    )
    assert creado.status_code == 201, creado.text
    assert client.delete(f"/api/v1/usuarios/{creado.json()['id']}", headers=headers_a).status_code == 204

    intento = client.post(
        "/api/v1/usuarios",
        json=_payload("ajena@pruebas.com", "otro.username", rol_ids=[roles["Consulta"]]),
        headers=headers_b,
    )
    assert intento.status_code == 409, intento.text
    assert "otra empresa" in intento.json()["error"]["detail"]


def test_duplicado_vivo_sigue_siendo_409(client, base_datos):
    headers = auth_headers(client, "admin.a")
    roles = _roles_por_nombre(client, headers)
    datos = _payload("vivo@pruebas.com", "vivo", rol_ids=[roles["Auxiliar"]])

    creado = client.post("/api/v1/usuarios", json=datos, headers=headers)
    assert creado.status_code == 201, creado.text

    mismo_correo = client.post(
        "/api/v1/usuarios",
        json=_payload("vivo@pruebas.com", "otro", rol_ids=[roles["Auxiliar"]]),
        headers=headers,
    )
    assert mismo_correo.status_code == 409, mismo_correo.text
    assert "ya está registrado" in mismo_correo.json()["error"]["detail"]

    mismo_username = client.post(
        "/api/v1/usuarios",
        json=_payload("otro@pruebas.com", "vivo", rol_ids=[roles["Auxiliar"]]),
        headers=headers,
    )
    assert mismo_username.status_code == 409, mismo_username.text
    assert "ya está en uso" in mismo_username.json()["error"]["detail"]


def test_editar_con_correo_de_cuenta_borrada_da_409(client, base_datos):
    headers = auth_headers(client, "admin.a")
    roles = _roles_por_nombre(client, headers)

    creado = client.post(
        "/api/v1/usuarios",
        json=_payload("borrado@pruebas.com", "borrado", rol_ids=[roles["Auxiliar"]]),
        headers=headers,
    )
    assert creado.status_code == 201, creado.text
    assert client.delete(f"/api/v1/usuarios/{creado.json()['id']}", headers=headers).status_code == 204

    edicion = client.put(
        f"/api/v1/usuarios/{base_datos['admin_a'].id}",
        json={"correo": "borrado@pruebas.com"},
        headers=headers,
    )
    assert edicion.status_code == 409, edicion.text
    assert "se borró" in edicion.json()["error"]["detail"]


def test_la_reactivacion_queda_en_la_bitacora_con_quien_la_borro(
    client, base_datos, db_session
):
    from sqlalchemy import select

    from app.modules.auditoria.models import Auditoria

    headers = auth_headers(client, "admin.a")
    roles = _roles_por_nombre(client, headers)
    datos = _payload("bitacora@pruebas.com", "bitacora", rol_ids=[roles["Auxiliar"]])

    creado = client.post("/api/v1/usuarios", json=datos, headers=headers)
    assert creado.status_code == 201, creado.text
    usuario_id = uuid.UUID(creado.json()["id"])
    assert client.delete(f"/api/v1/usuarios/{usuario_id}", headers=headers).status_code == 204
    assert client.post("/api/v1/usuarios", json=datos, headers=headers).status_code == 201

    fila = db_session.scalars(
        select(Auditoria)
        .where(
            Auditoria.entidad == "Usuario",
            Auditoria.entidad_id == usuario_id,
            Auditoria.accion == "restaurar",
        )
        .order_by(Auditoria.created_at.desc())
    ).first()
    assert fila is not None, "la reactivación debe quedar en la bitácora"
    assert fila.antes is not None and fila.antes["eliminado_por"] == "Admin.A Prueba"
    assert fila.antes["deleted_at"] is not None
    assert fila.despues is not None and fila.despues["deleted_at"] is None


def test_el_listado_puede_mostrar_los_borrados_con_quien_los_borro(client, base_datos):
    """La pantalla de Usuarios ofrece "Ver eliminados": el listado tiene que
    devolver las cuentas borradas, con el nombre de quien las borró y la fecha."""
    headers = auth_headers(client, "admin.a")
    roles = _roles_por_nombre(client, headers)

    creado = client.post(
        "/api/v1/usuarios",
        json=_payload("listado@pruebas.com", "listado", rol_ids=[roles["Auxiliar"]]),
        headers=headers,
    )
    assert creado.status_code == 201, creado.text
    usuario_id = creado.json()["id"]
    assert client.delete(f"/api/v1/usuarios/{usuario_id}", headers=headers).status_code == 204

    # Sin el filtro, la cuenta borrada sigue sin aparecer (comportamiento de siempre)
    vivos = client.get("/api/v1/usuarios?page_size=100", headers=headers).json()
    assert usuario_id not in {u["id"] for u in vivos["items"]}

    # Con incluir_eliminados sí, y la fila dice quién la borró y cuándo
    todos = client.get(
        "/api/v1/usuarios?page_size=100&incluir_eliminados=true", headers=headers
    )
    assert todos.status_code == 200, todos.text
    fila = next((u for u in todos.json()["items"] if u["id"] == usuario_id), None)
    assert fila is not None, "la cuenta borrada debe verse con incluir_eliminados"
    assert fila["eliminado_por"] == "Admin.A Prueba"
    assert fila["eliminado_en"] is not None
    assert fila["reactivado"] is False

    # El alcance por empresa se mantiene: B no ve la cuenta borrada de A
    headers_b = auth_headers(client, "admin.b")
    ajenos = client.get(
        "/api/v1/usuarios?page_size=100&incluir_eliminados=true", headers=headers_b
    ).json()
    assert usuario_id not in {u["id"] for u in ajenos["items"]}


def test_una_carrera_de_unicidad_da_409_y_no_500(client, base_datos, monkeypatch):
    """Si otra petición inserta el mismo correo entre la validación y el INSERT,
    el índice de la base es el que avisa. Eso también tiene que ser un 409."""
    from app.modules.usuarios.repository import UsuarioRepository

    headers = auth_headers(client, "admin.a")
    roles = _roles_por_nombre(client, headers)
    datos = _payload("carrera@pruebas.com", "carrera", rol_ids=[roles["Auxiliar"]])
    assert client.post("/api/v1/usuarios", json=datos, headers=headers).status_code == 201

    # La validación "no ve" el duplicado, como si la otra petición hubiera
    # insertado justo después de comprobar
    monkeypatch.setattr(
        UsuarioRepository, "correo_ocupado", lambda self, correo, exclude_id=None: None
    )
    monkeypatch.setattr(
        UsuarioRepository, "username_ocupado", lambda self, username, exclude_id=None: None
    )

    carrera = client.post(
        "/api/v1/usuarios",
        json=_payload("carrera@pruebas.com", "carrera.otro", rol_ids=[roles["Auxiliar"]]),
        headers=headers,
    )
    assert carrera.status_code == 409, carrera.text
    assert "acaban de quedar ocupados" in carrera.json()["error"]["detail"]
