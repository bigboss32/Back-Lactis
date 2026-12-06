"""LOS ADJUNTOS DE TRANSPORTE Y DEL BOT VAN A R2, NO AL DISCO DE RENDER.

El disco del servidor de Render se borra en cada despliegue o reinicio: las facturas de
los gastos de transporte, mantenimientos y documentos, y las fotos que manda el bot,
quedaban en `uploads/` y al día siguiente `/uploads/...` respondía «Not Found».

Lo que se mide:
  · con R2 configurado, `save_upload` sube el archivo a R2 con la MISMA ruta que guarda
    en la base, y no escribe nada en el disco;
  · `GET /uploads/<ruta>` sirve el archivo del disco si está ahí (los viejos, el
    portátil), y si no redirige a un enlace firmado de R2 que no se guarda en caché;
  · una ruta que no está en ningún lado sigue dando 404, y una ruta rara («..») ni
    siquiera se le pregunta a R2;
  · si la transacción del bot se revierte, la foto que alcanzó a subir se borra de R2;
  · `R2Client.existe` distingue «no está» de «R2 no contestó».

R2 es un doble en memoria: nada sale a internet.
"""
from __future__ import annotations

import io

import pytest
from fastapi import UploadFile

from app.core.config import settings
from app.utils import files
from tests.conftest import auth_headers
from tests.test_transporte import API, crear_vehiculo


class R2Falso:
    objetos: dict[str, tuple[bytes, str]] = {}
    borrados: list[str] = []
    firmados: list[tuple[str, int]] = []
    revisados: list[str] = []

    def subir(self, *, clave, contenido, content_type):
        R2Falso.objetos[clave] = (contenido, content_type)

    def existe(self, clave):
        R2Falso.revisados.append(clave)
        return clave in R2Falso.objetos

    def enlace_firmado(self, *, clave, segundos, nombre_descarga=None):
        R2Falso.firmados.append((clave, segundos))
        return f"https://r2.ejemplo/{clave}?firma=x"

    def borrar(self, clave):
        R2Falso.borrados.append(clave)
        R2Falso.objetos.pop(clave, None)


@pytest.fixture()
def r2(monkeypatch, tmp_path):
    R2Falso.objetos, R2Falso.borrados, R2Falso.firmados, R2Falso.revisados = {}, [], [], []
    monkeypatch.setattr(files, "R2Client", R2Falso)
    monkeypatch.setattr(files, "r2_configurado", lambda: True)
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    return R2Falso


def _gasto(client, h):
    vehiculo = crear_vehiculo(client, h, placa="R2A123")
    r = client.post(
        f"{API}/gastos",
        json={"vehiculo_id": vehiculo["id"], "fecha": "2026-07-10", "categoria": "combustible",
              "valor": "80000"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_la_factura_de_un_gasto_va_a_r2_con_la_ruta_que_queda_en_la_base(client, base_datos, r2, tmp_path):
    h = auth_headers(client, "admin.a")
    gasto = _gasto(client, h)
    r = client.post(
        f"{API}/gastos/{gasto['id']}/adjunto",
        files={"file": ("factura.png", b"png de mentira", "image/png")},
        headers=h,
    )
    assert r.status_code == 200, r.text
    ruta = r.json()["adjunto_url"]
    assert ruta.startswith(f"{base_datos['empresa_a'].id}/transporte/") and ruta.endswith(".png")
    assert r2.objetos == {ruta: (b"png de mentira", "image/png")}
    assert list(tmp_path.rglob("*.*")) == []  # nada en el disco que se borra

    # Abrirla: redirige a un enlace firmado, corto y sin caché
    v = client.get(f"/uploads/{ruta}", follow_redirects=False)
    assert v.status_code == 307
    assert v.headers["location"] == f"https://r2.ejemplo/{ruta}?firma=x"
    assert v.headers["cache-control"] == "no-store"
    assert r2.firmados == [(ruta, settings.R2_URL_VER_MINUTOS * 60)]


def test_los_archivos_que_siguen_en_el_disco_se_sirven_del_disco(client, r2, tmp_path):
    ruta = "global/logos/" + "a" * 32 + ".png"
    (tmp_path / "global" / "logos").mkdir(parents=True)
    (tmp_path / ruta).write_bytes(b"logo viejo")
    v = client.get(f"/uploads/{ruta}", follow_redirects=False)
    assert v.status_code == 200 and v.content == b"logo viejo"
    assert v.headers["content-type"] == "image/png"
    assert r2.revisados == []


def test_lo_que_no_esta_en_ningun_lado_es_404_y_lo_raro_no_se_le_pregunta_a_r2(client, r2):
    perdida = "8c24030b-6601-4448-bf29-782af48ad7a1/transporte/" + "9" * 32 + ".png"
    v = client.get(f"/uploads/{perdida}", follow_redirects=False)
    assert v.status_code == 404 and v.json() == {"detail": "Not Found"}
    assert r2.revisados == [perdida]
    for rara in ("../app/main.py", "a/b/c/d.png", "global/logos/noeshex.png", "global/logos/" + "a" * 32 + ".exe"):
        assert client.get(f"/uploads/{rara}", follow_redirects=False).status_code == 404, rara
    assert r2.revisados == [perdida]
    assert r2.firmados == []


def test_sin_r2_se_guarda_y_se_sirve_del_disco(client, monkeypatch, tmp_path):
    monkeypatch.setattr(files, "r2_configurado", lambda: False)
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    ruta = files.save_upload(
        UploadFile(file=io.BytesIO(b"%PDF"), filename="soat.pdf"), empresa_id=None, subdir="transporte"
    )
    assert (tmp_path / ruta).read_bytes() == b"%PDF"
    v = client.get(f"/uploads/{ruta}")
    assert v.status_code == 200 and v.content == b"%PDF"


def test_borrar_una_subida_huerfana_la_quita_del_disco_y_de_r2(r2, tmp_path):
    ruta = files.save_upload(
        UploadFile(file=io.BytesIO(b"foto"), filename="recibo.jpg"), empresa_id=None, subdir="transporte"
    )
    assert ruta in r2.objetos
    files.borrar_subida(ruta)
    assert r2.borrados == [ruta] and r2.objetos == {}


def test_si_r2_falla_al_borrar_no_tumba_nada(r2, monkeypatch):
    def revienta(self, clave):
        raise RuntimeError("sin red")

    monkeypatch.setattr(R2Falso, "borrar", revienta)
    files.borrar_subida("global/transporte/" + "b" * 32 + ".jpg")  # no lanza


def test_r2_existe_distingue_no_esta_de_no_contesto():
    from app.core.storage import R2Client

    class ErrorS3(Exception):
        def __init__(self, codigo):
            self.response = {"Error": {"Code": codigo}}

    class S3:
        def __init__(self, error=None):
            self.error = error

        def head_object(self, Bucket, Key):
            if self.error:
                raise self.error

    cliente = R2Client.__new__(R2Client)
    cliente._bucket = "b"
    cliente._s3 = S3()
    assert cliente.existe("x") is True
    for codigo in ("404", "NoSuchKey", "NotFound"):
        cliente._s3 = S3(ErrorS3(codigo))
        assert cliente.existe("x") is False, codigo
    cliente._s3 = S3(ErrorS3("AccessDenied"))
    assert cliente.existe("x") is True
    cliente._s3 = S3(RuntimeError("red"))
    assert cliente.existe("x") is True
