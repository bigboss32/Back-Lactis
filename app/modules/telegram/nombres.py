"""De qué conductor vinculado es un viaje, por el NOMBRE escrito en el viaje.

En transporte no hay tabla de conductores: el viaje solo guarda el texto
`Viaje.conductor_nombre`, que el dueño escribe a mano. El bot tiene que adivinar lo
menos posible y aun así encontrar el viaje cuando el dueño escribió «Don Pedro» y el
vínculo dice «Pedro», o el viaje dice «Pedro Pérez» y el vínculo solo «Pedro».

La regla, en orden:
1. Clave exacta (`clave_conductor`: la de la caja, `clave_de_nombre`, y además SIN
   TILDES, porque «Pedro Perez» escrito en el celular y «Pedro Pérez» en el viaje son el
   mismo conductor y la diferencia no se nota a simple vista): si coincide, es ese.
2. Si no, coincidencia flexible: se quitan los tratamientos del comienzo («don»,
   «doña», «sr», «señor») y un nombre tiene que ser el COMIENZO del otro, palabra por
   palabra. Por palabras y no por letras: «Ana» no puede quedarse con los viajes de
   «Anabel».
3. Si la coincidencia flexible da dos o más vínculos para el mismo viaje, no se usa:
   el bot no puede escoger entre dos conductores, y anotar en el viaje de otro es peor
   que preguntar.

Funciones puras, sin base de datos: las usan el bot (para escoger el viaje) y la
página (columna «Viaje en curso»), y así las dos dicen lo mismo.
"""
import unicodedata
import uuid
from collections.abc import Iterable

from app.modules.transporte.caja_repository import clave_de_nombre

# Solo al COMIENZO del nombre. «sr.» es la misma palabra con punto. Sin tildes, como la
# clave («doña» -> «dona»).
TRATAMIENTOS = frozenset({"don", "dona", "sr", "sr.", "senor"})


def clave_conductor(nombre: str | None) -> str:
    """La clave con la que el bot reconoce a un conductor: `clave_de_nombre` sin tildes
    (NFD y fuera las marcas). «Pedro Pérez», «pedro perez» y «PEDRO PÉREZ» dan
    «pedro perez». Es la que se guarda en `telegram_vinculos.conductor_clave`."""
    descompuesto = unicodedata.normalize("NFD", clave_de_nombre(nombre))
    return "".join(c for c in descompuesto if not unicodedata.combining(c))


def palabras_de_nombre(nombre: str | None) -> tuple[str, ...]:
    """Las palabras de la clave del nombre, sin los tratamientos del comienzo.

    «Don  Pedro Pérez» -> ("pedro", "perez"). Un nombre que es solo un tratamiento
    («Don») queda vacío y no coincide con nadie.
    """
    palabras = clave_conductor(nombre).split()
    while palabras and palabras[0] in TRATAMIENTOS:
        palabras.pop(0)
    return tuple(palabras)


def coincide_flexible(nombre_a: str | None, nombre_b: str | None) -> bool:
    """Si uno de los dos nombres es el comienzo del otro, palabra por palabra, una vez
    quitados los tratamientos. «Don Pedro» ~ «Pedro»; «Pedro Pérez» ~ «Pedro»;
    «Pedro» !~ «Pedrito»; «Ana» !~ «Anabel»."""
    a, b = palabras_de_nombre(nombre_a), palabras_de_nombre(nombre_b)
    if not a or not b:
        return False
    corto, largo = (a, b) if len(a) <= len(b) else (b, a)
    return largo[: len(corto)] == corto


def vinculo_del_viaje(
    conductor_del_viaje: str | None,
    vinculos: Iterable[tuple[uuid.UUID, str | None]],
) -> uuid.UUID | None:
    """El id del vínculo al que pertenece un viaje, o None.

    `vinculos` son los vínculos de conductor ACTIVOS de la empresa como pares
    (id, conductor_nombre). Hace falta la lista completa (y no solo el vínculo que
    pregunta) por la regla 3: la coincidencia flexible solo vale si sale UNO.
    """
    clave = clave_conductor(conductor_del_viaje)
    if not clave:
        return None
    lista = list(vinculos)
    exactos = {vid for vid, nombre in lista if clave_conductor(nombre) == clave}
    if exactos:
        # El índice único (empresa, conductor_clave) deja uno solo; si por algún motivo
        # hubiera dos, no se escoge.
        return next(iter(exactos)) if len(exactos) == 1 else None
    flexibles = {vid for vid, nombre in lista if coincide_flexible(conductor_del_viaje, nombre)}
    return next(iter(flexibles)) if len(flexibles) == 1 else None
