"""Numeración única de consecutivos de salida (N.1.014-NNNN-AA).

Hay dos lugares que guardan consecutivos:

* ``Consecutivo.consecutivo``: respuestas creadas desde el formulario.
* ``Comunicacion.consecutivo``: correos enviados (SALIDA) sincronizados de
  Gmail, y la entrada a la que se le asoció una respuesta.

Ambos comparten un único contador por año. El siguiente número es el mayor
que exista en cualquiera de los dos + 1, de modo que nunca se repite un número
aunque haya huecos históricos.
"""

import re

from django.utils import timezone

PREFIJO = "N.1.014"
_PATRON = re.compile(r"^N\.1\.014-(\d+)-(\d{2})$")


def formatear(numero, anio):
    return f"{PREFIJO}-{numero:04d}-{str(anio)[2:]}"


def _numeros_del_anio(queryset, sufijo, bloquear):
    queryset = queryset.filter(consecutivo__endswith=f"-{sufijo}")
    if bloquear:
        queryset = queryset.select_for_update()
    for valor in queryset.values_list("consecutivo", flat=True):
        coincidencia = _PATRON.match(valor or "")
        if coincidencia and coincidencia.group(2) == sufijo:
            yield int(coincidencia.group(1))


def ultimo_numero(anio=None, bloquear=False):
    """Mayor número usado en el año entre respuestas y salidas."""
    from .models import Comunicacion, Consecutivo

    anio = anio or timezone.localdate().year
    sufijo = str(anio)[2:]
    numeros = list(_numeros_del_anio(Consecutivo.objects.all(), sufijo, bloquear))
    numeros += list(_numeros_del_anio(Comunicacion.objects.all(), sufijo, bloquear))
    return max(numeros, default=0)


def siguiente_consecutivo(anio=None, bloquear=False):
    """Siguiente número disponible.

    Con ``bloquear=True`` debe llamarse dentro de ``transaction.atomic()``:
    bloquea las filas del año para que dos usuarios no reciban el mismo número.
    Sin bloqueo sirve solo para mostrar una vista previa.
    """
    anio = anio or timezone.localdate().year
    return formatear(ultimo_numero(anio, bloquear) + 1, anio)
