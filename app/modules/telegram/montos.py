"""Montos en pesos dentro de lo que escribe o dice un conductor. Puro: sin base ni red.

Es la defensa principal contra una cifra inventada (T4 y enmienda A2). El modelo de IA
dice cuánto fue cada gasto, pero el bot solo lo anota si esa cifra está COMPLETA en lo que
el conductor mandó. Por eso aquí no se busca «un pedazo de texto que se parezca», sino los
TRAMOS de monto completos de la fuente: «almuerzo 115 mil» tiene un solo tramo, de
$115.000, y un «15 mil» que diga el modelo no está en él. Buscar el texto suelto lo habría
encontrado adentro de «115 mil» y el bot habría anotado $15.000 de un gasto de $115.000.

Qué se entiende como monto:
- dígitos con punto, apóstrofo o espacio como separador de miles: «180.000», «1'200.000»,
  «45 500», «$ 45.500»; y «45.500,00» (los centavos en cero de un recibo);
- coma o punto decimal antes de un multiplicador: «1,2 millones» = «1.2 millones» =
  1.200.000; «medio millón»;
- multiplicadores: mil, k, luca(s) = ×1.000; millón, millones, palo(s) = ×1.000.000;
- combinaciones: «1 millón 200 mil», «15 mil 500»;
- números en palabras hasta novecientos noventa y nueve, con mil y millones: «quince mil»,
  «ciento ochenta mil», «un millón doscientos mil»;
- se ignoran «$», «pesos», «de pesos» y «cop».

Lo que se ve como un monto pero no se puede leer con certeza («180,000», «2 barras»,
«12.50» sin multiplicador) queda como tramo con `valor=None`: está ahí, pero no respalda
ninguna cifra, y el bot pregunta. Equivocarse hacia la pregunta cuesta un toque; hacia
el otro lado cuesta plata.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Sequence

MIL = 1_000
MILLON = 1_000_000

# Las palabras se comparan sin tildes y en minúscula: la transcripción de voz y el
# teclado del celular las escriben de las dos formas («millón» / «millon»).
_MULTIPLICADORES = {
    "mil": MIL,
    "k": MIL,
    "luca": MIL,
    "lucas": MIL,
    "millon": MILLON,
    "millones": MILLON,
    "palo": MILLON,
    "palos": MILLON,
}
# Jerga que unos usan para mil y otros para un millón: no se adivina, se pregunta.
_JERGA_DUDOSA = frozenset(
    {"barra", "barras", "gamba", "gambas", "melon", "melones", "quina", "quinas"}
)
_MONEDA = frozenset({"pesos", "peso", "cop"})

_UNIDADES = {
    "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5,
    "seis": 6, "siete": 7, "ocho": 8, "nueve": 9,
}
# Los artículos «un», «una», «uno» solos no son plata: «un almuerzo de 15 mil» tiene un
# solo monto. Con multiplicador sí lo son («un millón», «una luca»).
_ARTICULOS = frozenset({"un", "una", "uno"})
_DIEZ_A_VEINTINUEVE = {
    "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15,
    "dieciseis": 16, "diecisiete": 17, "dieciocho": 18, "diecinueve": 19, "veinte": 20,
    "veintiun": 21, "veintiuno": 21, "veintiuna": 21, "veintidos": 22, "veintitres": 23,
    "veinticuatro": 24, "veinticinco": 25, "veintiseis": 26, "veintisiete": 27,
    "veintiocho": 28, "veintinueve": 29,
}
_DECENAS = {
    "treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60, "setenta": 70,
    "ochenta": 80, "noventa": 90,
}
_CENTENAS = {
    "cien": 100, "ciento": 100, "doscientos": 200, "doscientas": 200, "trescientos": 300,
    "trescientas": 300, "cuatrocientos": 400, "cuatrocientas": 400, "quinientos": 500,
    "quinientas": 500, "seiscientos": 600, "seiscientas": 600, "setecientos": 700,
    "setecientas": 700, "ochocientos": 800, "ochocientas": 800, "novecientos": 900,
    "novecientas": 900,
}
# «medio millón», «media luca»: solo valen con multiplicador.
_MEDIO = frozenset({"medio", "media"})

# Una cifra se parte en los espacios (el espacio como separador de miles se une después,
# cuando el grupo siguiente tiene justo tres dígitos). Las palabras aceptan las tildes
# sueltas (texto en NFD, como llega a veces desde un Mac) para no cortar «millón» en dos.
_TOKEN = re.compile(
    r"(?P<num>\d+(?:[.,'’]\d+)*)"
    r"|(?P<pal>[^\W\d_](?:[^\W\d_]|[̀-ͯ])*)"
    r"|(?P<signo>\$)"
    r"|(?P<esp>\s+)"
    r"|(?P<otro>.)",
    re.DOTALL,
)
_MILES = re.compile(r"^\d{1,3}(?:[.'’]\d{3})+$")
_CENTAVOS = re.compile(r"^(?P<entero>\d{1,3}(?:[.'’]\d{3})+|\d+),(?P<dec>\d{1,2})$")
_DECIMAL_PUNTO = re.compile(r"^(?P<entero>\d+)\.(?P<dec>\d{1,2})$")
_DECIMAL_COMA = re.compile(r"^(?P<entero>\d+),(?P<dec>\d{3})$")


@dataclass(frozen=True)
class Tramo:
    """Un monto completo dentro de la fuente.

    `inicio` y `fin` son posiciones en la cadena que se le pasó a `montos_en_texto`
    (`fin` excluido): `fuente[inicio:fin] == texto`. `valor` es None cuando el tramo
    parece plata pero no se puede leer con certeza."""

    inicio: int
    fin: int
    texto: str
    valor: int | None


@dataclass(frozen=True)
class Emparejamiento:
    """Qué tramo de la fuente respalda cada gasto que leyó el modelo (mismo orden).

    - `tramos[i]`: el tramo que respalda al gasto i, o None si ninguno lo respalda.
    - `confusos`: gastos cuyo valor sí está en la fuente, pero ese tramo ya lo tomó otro
      gasto («almuerzo y cena 15 mil» leído como dos gastos de $15.000). Va a la
      pregunta `varios_valores_confusos`.
    - `sin_tramo`: gastos cuyo valor no está en ningún tramo (o vienen sin valor). Va a
      la pregunta `falta_dato`.
    """

    tramos: tuple[Tramo | None, ...]
    confusos: tuple[int, ...]
    sin_tramo: tuple[int, ...]

    @property
    def ok(self) -> bool:
        """Todos los gastos tienen su propio tramo."""
        return not self.confusos and not self.sin_tramo

    def confirmar_mil(self, indice: int) -> bool:
        """El tramo del gasto es menor que mil («almuerzo 15»): se pregunta si fueron
        $15.000 antes de anotar (pregunta `confirmar_mil`)."""
        tramo = self.tramos[indice]
        return tramo is not None and tramo.valor is not None and tramo.valor < MIL


# ------------------------------------------------------------------ API pública
def monto(literal: str | None) -> int | None:
    """El valor en pesos de un literal que es SOLO un monto: «15 mil» -> 15000,
    «$ 45.500» -> 45500, «un millón doscientos mil» -> 1200000.

    None si el literal no es exactamente un monto («almuerzo 15 mil», «barras», «»):
    con plata no se adivina."""
    if not literal:
        return None
    limpio = literal.strip().rstrip(".,;:!?").strip()
    if not limpio:
        return None
    tramos = _tramos(limpio)
    if len(tramos) != 1:
        return None
    tramo = tramos[0]
    if tramo.inicio != 0 or tramo.fin != len(limpio):
        return None
    return tramo.valor


def montos_en_texto(fuente: str | None) -> list[Tramo]:
    """Los tramos MÁXIMOS de monto de la fuente, en orden.

    Máximos quiere decir que «15 mil 500» es UN tramo de 15.500 y no «15 mil» más «500»,
    y que «11.500» no contiene un «1.500». Un tramo nunca empieza ni termina dentro de otro
    número o palabra: «ABC123» y «120km» no son plata, ni «3/12» ni «4:15»."""
    if not fuente:
        return []
    return _tramos(fuente)


def emparejar(
    gastos: Sequence[tuple[int | None, str | None]],
    tramos: Sequence[Tramo],
) -> Emparejamiento:
    """Empareja cada gasto `(valor_cop, valor_literal)` con un tramo de la fuente.

    Es un emparejamiento de multiconjunto: cada tramo respalda a lo sumo UN gasto de todo
    el mensaje. Así «almuerzo y cena 15 mil» no se convierte en $30.000 solo porque el
    modelo leyó dos gastos de $15.000: el segundo queda en `confusos`.

    Un gasto se respalda con un tramo de su mismo valor; si no hay, con un tramo menor que
    mil cuyo valor por mil sea el suyo («almuerzo 15» leído como $15.000), y ese caso
    siempre pasa por `confirmar_mil`. El `valor_literal` del modelo solo sirve para
    escoger entre tramos del mismo valor: nunca basta por sí solo."""
    libres = list(tramos)
    asignados: list[Tramo | None] = [None] * len(gastos)

    def _tomar(indice: int, candidatos: list[Tramo]) -> None:
        literal = _normalizar_texto(gastos[indice][1] or "")
        escogido = next(
            (t for t in candidatos if literal and _normalizar_texto(t.texto) == literal),
            candidatos[0],
        )
        libres.remove(escogido)
        asignados[indice] = escogido

    # Primero los gastos cuyo literal es, letra por letra, un tramo que vale lo que dicen:
    # en «almuerzo 15 mil y cena 15» el que dijo «15» se queda con el «15».
    for indice, (valor, literal) in enumerate(gastos):
        norm = _normalizar_texto(literal or "")
        candidatos = [
            t for t in libres
            if valor is not None and norm and _normalizar_texto(t.texto) == norm
            and (t.valor == valor or _es_por_mil(t, valor))
        ]
        if candidatos:
            _tomar(indice, candidatos)
    # Después los de valor exacto, para que un «15 mil» no se lo gane un «15» suelto.
    for indice, (valor, _literal) in enumerate(gastos):
        if asignados[indice] is not None:
            continue
        candidatos = [t for t in libres if valor is not None and t.valor == valor]
        if candidatos:
            _tomar(indice, candidatos)
    for indice, (valor, _literal) in enumerate(gastos):
        if asignados[indice] is not None or valor is None:
            continue
        candidatos = [t for t in libres if _es_por_mil(t, valor)]
        if candidatos:
            _tomar(indice, candidatos)

    confusos: list[int] = []
    sin_tramo: list[int] = []
    for indice, (valor, _literal) in enumerate(gastos):
        if asignados[indice] is not None:
            continue
        existe = valor is not None and any(
            t.valor == valor or _es_por_mil(t, valor) for t in tramos
        )
        (confusos if existe else sin_tramo).append(indice)
    return Emparejamiento(tuple(asignados), tuple(confusos), tuple(sin_tramo))


# ------------------------------------------------------------------ internos
def _es_por_mil(tramo: Tramo, valor: int) -> bool:
    return tramo.valor is not None and tramo.valor < MIL and tramo.valor * MIL == valor


def _sin_tildes(palabra: str) -> str:
    descompuesta = unicodedata.normalize("NFD", palabra.casefold())
    return "".join(c for c in descompuesta if not unicodedata.combining(c))


def _normalizar_texto(texto: str) -> str:
    """NFC, minúsculas y espacios colapsados: «$ 45.500» y «$  45.500» son lo mismo."""
    return " ".join(unicodedata.normalize("NFC", texto).casefold().split())


@dataclass
class _Tok:
    tipo: str  # num | pal | signo | otro
    texto: str
    inicio: int
    fin: int
    norm: str
    # Lo que hay entre el token anterior y este: "" pegados, " " espacio en la misma
    # línea, "\n" un salto de línea (corta el monto).
    hueco: str


def _tokens(fuente: str) -> list[_Tok]:
    salida: list[_Tok] = []
    hueco = ""
    for m in _TOKEN.finditer(fuente):
        tipo = m.lastgroup or "otro"
        if tipo == "esp":
            hueco = "\n" if ("\n" in m.group() or "\r" in m.group()) else " "
            continue
        texto = m.group()
        norm = _sin_tildes(texto) if tipo == "pal" else texto
        salida.append(_Tok(tipo, texto, m.start(), m.end(), norm, hueco))
        hueco = ""
    return salida


_RECIBO_COMA_MILES = re.compile(r"^\$?\s*(?P<entero>\d{1,3}(?:,\d{3})+)(?:\.(?P<dec>\d{2}))?$")


def monto_de_recibo(literal: str | None) -> int | None:
    """Como `monto`, pero para lo IMPRESO en un recibo: también acepta la coma como
    separador de miles de las máquinas configuradas en inglés («$45,500», «1,023,600.00»).

    En lo que escribe el conductor «180,000» sigue siendo dudoso; en un recibo esa forma
    solo puede ser miles (nadie imprime 180 pesos con tres decimales)."""
    valor = monto(literal)
    if valor is not None or not literal:
        return valor
    m = _RECIBO_COMA_MILES.match(literal.strip().rstrip(";:!?").strip())
    if m is None or (m["dec"] is not None and set(m["dec"]) != {"0"}):
        return None
    return int(m["entero"].replace(",", ""))


def _cifra(texto: str, con_multiplicador: bool) -> tuple[Decimal | None, bool]:
    """(valor, es_entero) de una cifra escrita con dígitos. valor None = dudosa.

    La coma o el punto decimal solo valen delante de un multiplicador («1,2 millones»):
    sin él, «12.50» o «180,000» no se sabe si son centavos o miles, y se pregunta."""
    if texto.isdigit():
        return Decimal(texto), True
    if _MILES.match(texto):
        return Decimal(re.sub(r"[.'’]", "", texto)), True
    centavos = _CENTAVOS.match(texto)
    if centavos:
        entero = Decimal(re.sub(r"[.'’]", "", centavos["entero"]))
        if set(centavos["dec"]) == {"0"}:
            return entero, True  # «45.500,00» del recibo
        if con_multiplicador and centavos["entero"].isdigit():
            return Decimal(f"{centavos['entero']}.{centavos['dec']}"), False
        return None, False
    for patron in (_DECIMAL_PUNTO, _DECIMAL_COMA):
        decimal = patron.match(texto)
        if decimal and con_multiplicador:
            return Decimal(f"{decimal['entero']}.{decimal['dec']}"), False
    return None, False


def _num_suelto(fuente: str, tok: _Tok, siguiente: _Tok | None) -> bool:
    """La cifra no está pegada a otro número o palabra: «ABC123», «3/12», «4:15»,
    «#12», «19%» o «120km» no son plata. Sí lo son «15k», «15mil» y «$15.000»."""
    antes = fuente[tok.inicio - 1] if tok.inicio > 0 else ""
    antes2 = fuente[tok.inicio - 2] if tok.inicio > 1 else ""
    if antes and (antes.isalnum() or unicodedata.combining(antes)):
        return False
    if antes == "#" or (antes in "/:-" and antes and antes2.isdigit()):
        return False
    despues = fuente[tok.fin] if tok.fin < len(fuente) else ""
    despues2 = fuente[tok.fin + 1] if tok.fin + 1 < len(fuente) else ""
    if despues in ("%", "°", "º", "ª") and despues:
        return False
    if despues and despues in "/:-" and despues2.isdigit():
        return False
    if despues and despues.isalpha():
        # Solo un multiplicador puede ir pegado: «15k», «15mil», «2palos».
        return siguiente is not None and siguiente.tipo == "pal" and (
            siguiente.norm in _MULTIPLICADORES or siguiente.norm in _JERGA_DUDOSA
        ) and _palabra_suelta(fuente, siguiente, permitir_digito_antes=True)
    return True


def _palabra_suelta(fuente: str, tok: _Tok, permitir_digito_antes: bool = False) -> bool:
    antes = fuente[tok.inicio - 1] if tok.inicio > 0 else ""
    despues = fuente[tok.fin] if tok.fin < len(fuente) else ""
    if despues.isdigit():
        return False
    if antes.isdigit() and not permitir_digito_antes:
        return False
    return True


def _palabras_numero(fuente: str, toks: list[_Tok], j: int) -> tuple[int, int] | None:
    """Número en palabras menor que mil desde toks[j]: (valor, índice siguiente)."""

    def palabra(k: int, primera: bool = False) -> str | None:
        if k >= len(toks) or toks[k].tipo != "pal":
            return None
        if not primera and toks[k].hueco != " ":
            return None
        if not _palabra_suelta(fuente, toks[k]):
            return None
        return toks[k].norm

    k = j
    total = 0
    usado = False
    p = palabra(k, primera=True)
    if p in _CENTENAS:
        total += _CENTENAS[p]
        k += 1
        usado = True
        if p == "cien":
            return total, k
        p = palabra(k)
    if p in _DECENAS:
        total += _DECENAS[p]
        k += 1
        usado = True
        if palabra(k) == "y" and palabra(k + 1) in _UNIDADES:
            total += _UNIDADES[palabra(k + 1)]  # type: ignore[index]
            k += 2
    elif p in _DIEZ_A_VEINTINUEVE:
        total += _DIEZ_A_VEINTINUEVE[p]
        k += 1
        usado = True
    elif p in _UNIDADES:
        total += _UNIDADES[p]
        k += 1
        usado = True
    return (total, k) if usado else None


def _multiplicador(fuente: str, toks: list[_Tok], k: int) -> tuple[str, int] | None:
    """('x', multiplicador) o ('jerga', 0) si toks[k] es uno; si no, None."""
    if k >= len(toks):
        return None
    tok = toks[k]
    if tok.tipo != "pal" or tok.hueco not in ("", " "):
        return None
    if not _palabra_suelta(fuente, tok, permitir_digito_antes=True):
        return None
    if tok.norm in _MULTIPLICADORES:
        return "x", _MULTIPLICADORES[tok.norm]
    if tok.norm in _JERGA_DUDOSA:
        return "jerga", 0
    return None


def _base(fuente: str, toks: list[_Tok], k: int, primera: bool):
    """La cifra de un segmento desde toks[k]: (valor, es_entero, dudosa, índice
    siguiente, es_palabra_sola) o None. `es_palabra_sola` marca «un»/«una»/«uno»."""
    tok = toks[k]
    if tok.tipo == "num":
        siguiente = toks[k + 1] if k + 1 < len(toks) else None
        if not _num_suelto(fuente, tok, siguiente):
            return None
        # El espacio como separador de miles: «45 500», «1 200 000».
        fin = k + 1
        texto = tok.texto
        while (
            fin < len(toks)
            and toks[fin].tipo == "num"
            and toks[fin].hueco == " "
            and len(toks[fin].texto) == 3
            and toks[fin].texto.isdigit()
            and (texto.isdigit() and len(texto) <= 3 or re.fullmatch(r"\d{1,3}(?: \d{3})+", texto))
            and fuente[toks[fin - 1].fin:toks[fin].inicio] in (" ", " ", " ")
            and _num_suelto(fuente, toks[fin], toks[fin + 1] if fin + 1 < len(toks) else None)
        ):
            texto = f"{texto} {toks[fin].texto}"
            fin += 1
        if fin > k + 1:
            return Decimal(texto.replace(" ", "")), True, False, fin, False
        con_mult = _multiplicador(fuente, toks, k + 1) is not None
        valor, entero = _cifra(tok.texto, con_mult)
        return valor, entero, valor is None, k + 1, False
    if tok.tipo == "pal":
        if not _palabra_suelta(fuente, tok):
            return None
        if tok.norm in _MEDIO:
            if _multiplicador(fuente, toks, k + 1) is None:
                return None
            return Decimal("0.5"), False, False, k + 1, False
        if primera and tok.norm == "mil":
            # «mil quinientos»: el mil sin cifra delante vale uno por mil.
            return Decimal(1), True, False, k, False
        leido = _palabras_numero(fuente, toks, k)
        if leido is None:
            return None
        valor, fin = leido
        solo_articulo = fin == k + 1 and tok.norm in _ARTICULOS
        return Decimal(valor), True, False, fin, solo_articulo
    return None


def _leer_desde(fuente: str, toks: list[_Tok], i: int):
    """El monto máximo que empieza en toks[i]: (índice siguiente, valor) o None."""
    k = i
    if toks[k].tipo == "signo" or (toks[k].tipo == "pal" and toks[k].norm == "cop"):
        k += 1
        if k >= len(toks) or toks[k].hueco not in ("", " "):
            return None
    total = Decimal(0)
    dudoso = False
    previo: int | None = None  # multiplicador del segmento anterior
    segmentos = 0
    ultimo = k  # índice siguiente al último token aceptado
    solo_articulo = False
    hay_multiplicador = False
    while k < len(toks):
        if segmentos and toks[k].hueco != " ":
            break
        if segmentos == 0 and k > i and toks[k].hueco not in ("", " "):
            return None
        base = _base(fuente, toks, k, primera=segmentos == 0)
        if base is None:
            break
        valor, entero, base_dudosa, despues, articulo = base
        mult = _multiplicador(fuente, toks, despues)
        if mult is not None and mult[0] == "jerga":
            # «2 barras»: parece plata, pero no se sabe cuánta.
            if segmentos == 0:
                dudoso, ultimo, segmentos = True, despues + 1, 1
            break
        factor = mult[1] if mult else 1
        siguiente = despues + 1 if mult else despues
        if segmentos == 0:
            if base_dudosa:
                dudoso, ultimo, segmentos = True, siguiente, 1
                break
            if not entero and factor == 1:
                break
            total = valor * factor
            solo_articulo = articulo and factor == 1
            hay_multiplicador = factor > 1
        else:
            # Segmentos que siguen: cada uno menor que el multiplicador anterior. El
            # último sin multiplicador tiene que llenar los ceros: «15 mil 500» sí, pero
            # «15 mil 2 gaseosas» no es 15.002.
            if base_dudosa or not entero or previo is None or previo == 1:
                break
            if factor > 1:
                if factor >= previo or valor * factor >= previo:
                    break
            elif not (Decimal(previo) / 10 <= valor < previo):
                break
            total += valor * factor
        segmentos += 1
        ultimo = siguiente
        previo = factor
        k = siguiente
        if factor == 1:
            break
    if segmentos == 0:
        return None
    if solo_articulo and segmentos == 1 and ultimo == i + 1:
        return None
    # Sufijo de moneda: «45.500 pesos», «1,2 millones de pesos», «45.500 COP».
    if ultimo < len(toks) and toks[ultimo].tipo == "pal" and toks[ultimo].hueco == " ":
        if toks[ultimo].norm in _MONEDA:
            ultimo += 1
        elif (
            toks[ultimo].norm == "de"
            and hay_multiplicador
            and ultimo + 1 < len(toks)
            and toks[ultimo + 1].hueco == " "
            and toks[ultimo + 1].norm in ("pesos", "peso")
        ):
            ultimo += 2
    if dudoso:
        return ultimo, None
    if total != total.to_integral_value():
        return ultimo, None  # «1,2345 mil» no da pesos enteros
    return ultimo, int(total)


def _tramos(fuente: str) -> list[Tramo]:
    toks = _tokens(fuente)
    tramos: list[Tramo] = []
    i = 0
    while i < len(toks):
        leido = None
        if toks[i].tipo in ("num", "pal", "signo"):
            try:
                leido = _leer_desde(fuente, toks, i)
            except InvalidOperation:  # pragma: no cover - cifras imposibles
                leido = None
        if leido is None:
            i += 1
            continue
        fin, valor = leido
        inicio, final = toks[i].inicio, toks[fin - 1].fin
        tramos.append(Tramo(inicio, final, fuente[inicio:final], valor))
        i = fin
    return tramos
