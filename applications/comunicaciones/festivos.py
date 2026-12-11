"""Días hábiles en Colombia (lunes a viernes sin festivos).

Los términos legales de las peticiones (Ley 1755 de 2015) y de muchas
respuestas a entes de control se cuentan en días HÁBILES. Los festivos se
calculan para cualquier año:

* Fijos: 1 ene, 1 may, 20 jul, 7 ago, 8 dic, 25 dic.
* Trasladables al lunes siguiente (Ley 51 de 1983, "Ley Emiliani"):
  6 ene, 19 mar, 29 jun, 15 ago, 12 oct, 1 nov, 11 nov.
* Según la Pascua: Jueves y Viernes Santo; Ascensión (+43 días),
  Corpus Christi (+64) y Sagrado Corazón (+71), que ya caen en lunes.
"""

from datetime import date, timedelta
from functools import lru_cache

_FIJOS = ((1, 1), (5, 1), (7, 20), (8, 7), (12, 8), (12, 25))
_TRASLADABLES = ((1, 6), (3, 19), (6, 29), (8, 15), (10, 12), (11, 1), (11, 11))
# Días después del domingo de Pascua.
_SEGUN_PASCUA = (-3, -2, 43, 64, 71)


def domingo_de_pascua(anio):
    """Algoritmo de Meeus/Jones/Butcher (calendario gregoriano)."""
    a, b, c = anio % 19, anio // 100, anio % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    dia = (h + l - 7 * m + 114) % 31 + 1
    return date(anio, mes, dia)


def _al_lunes(fecha):
    return fecha + timedelta(days=(7 - fecha.weekday()) % 7)


@lru_cache(maxsize=64)
def festivos_colombia(anio):
    """Conjunto de fechas festivas de Colombia en el año."""
    festivos = {date(anio, mes, dia) for mes, dia in _FIJOS}
    festivos |= {_al_lunes(date(anio, mes, dia)) for mes, dia in _TRASLADABLES}
    pascua = domingo_de_pascua(anio)
    festivos |= {pascua + timedelta(days=d) for d in _SEGUN_PASCUA}
    return frozenset(festivos)


def es_habil(fecha):
    return fecha.weekday() < 5 and fecha not in festivos_colombia(fecha.year)


def sumar_dias_habiles(desde, dias):
    """Fecha en que vence un término de `dias` hábiles que empieza a contar
    el día hábil SIGUIENTE a `desde` (así se cuentan los términos legales).

    Si el correo llega un sábado, el primer día del término es el lunes hábil.
    """
    fecha, contados = desde, 0
    while contados < dias:
        fecha += timedelta(days=1)
        if es_habil(fecha):
            contados += 1
    return fecha


def dias_habiles_entre(desde, hasta):
    """Días hábiles que faltan de `desde` a `hasta` (negativo si ya pasó).

    0 = vence `desde` (hoy). Se cuentan los hábiles de (desde, hasta].
    """
    if hasta == desde:
        return 0
    signo = 1 if hasta > desde else -1
    inicio, fin = (desde, hasta) if signo == 1 else (hasta, desde)
    contados = sum(1 for n in range(1, (fin - inicio).days + 1) if es_habil(inicio + timedelta(days=n)))
    # Si ya venció, al menos -1 aunque el intervalo sean solo días no hábiles.
    return signo * contados if signo == 1 else -max(contados, 1)
