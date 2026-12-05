import io, sys, zlib
from app.modules.telegram import lectura


def _pdf_con_object_streams() -> bytes:
    objs = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
            b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>']
    cuerpo, cab, off = b'', [], 0
    for n, o in enumerate(objs, start=1):
        cab.append(f'{n} {off}'.encode()); cuerpo += o + b'\n'; off = len(cuerpo)
    cabecera = b' '.join(cab) + b'\n'
    crudo = zlib.compress(cabecera + cuerpo)
    out = io.BytesIO(); out.write(b'%PDF-1.5\n%\xe2\xe3\xcf\xd3\n'); offs = {}
    contenido = b'BT /F1 12 Tf 72 712 Td (Total 45.000) Tj ET'
    offs[4] = out.tell()
    out.write(b'4 0 obj\n<< /Length %d >>\nstream\n' % len(contenido) + contenido + b'\nendstream\nendobj\n')
    offs[5] = out.tell()
    out.write(b'5 0 obj\n<< /Type /ObjStm /N 3 /First %d /Filter /FlateDecode /Length %d >>\nstream\n'
              % (len(cabecera), len(crudo)) + crudo + b'\nendstream\nendobj\n')
    offs[6] = out.tell()
    filas = [bytes([0]) + (0).to_bytes(4, 'big') + (65535).to_bytes(2, 'big')]
    for idx in range(3):
        filas.append(bytes([2]) + (5).to_bytes(4, 'big') + idx.to_bytes(2, 'big'))
    for n in (4, 5, 6):
        filas.append(bytes([1]) + offs[n].to_bytes(4, 'big') + (0).to_bytes(2, 'big'))
    xref = b''.join(filas)
    out.write(b'6 0 obj\n<< /Type /XRef /Size 7 /W [1 4 2] /Root 1 0 R /Length %d >>\nstream\n' % len(xref)
              + xref + b'\nendstream\nendobj\n')
    out.write(b'startxref\n%d\n%%%%EOF\n' % offs[6])
    return out.getvalue()


def test_f4_pdf_con_object_streams_sin_pypdf(monkeypatch):
    datos = _pdf_con_object_streams()
    from pypdf import PdfReader
    assert len(PdfReader(io.BytesIO(datos)).pages) == 1
    assert lectura.pdf_admitido(datos)
    monkeypatch.setitem(sys.modules, 'pypdf', None)  # como en Render
    assert lectura.paginas_pdf(datos) == 1, lectura.paginas_pdf(datos)
