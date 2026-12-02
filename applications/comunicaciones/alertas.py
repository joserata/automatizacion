"""Creación automática de alertas a partir del asunto de comunicaciones entrantes."""

import re
import unicodedata
from datetime import timedelta

from django.utils import timezone

from .models import Alerta, ReglaAlerta


def normalizar(texto):
    texto = unicodedata.normalize("NFD", texto or "")
    texto = "".join(caracter for caracter in texto if unicodedata.category(caracter) != "Mn")
    return re.sub(r"\s+", " ", texto).strip().lower()


def expresiones_regla(regla):
    return [normalizar(expresion) for expresion in regla.palabras_clave.split(",") if expresion.strip()]


def crear_alertas_para_comunicacion(comunicacion):
    """Crea alertas idempotentemente; puede invocarse después de cada sincronización."""
    if comunicacion.tipo != "ENTRADA":
        return

    asunto = normalizar(comunicacion.asunto)
    if not asunto:
        return

    for regla in ReglaAlerta.objects.filter(activa=True):
        if not any(expresion in asunto for expresion in expresiones_regla(regla)):
            continue

        Alerta.objects.get_or_create(
            comunicacion=comunicacion,
            regla=regla,
            defaults={
                # Fecha en hora de Colombia: con .date() sobre la hora UTC, un
                # correo recibido después de las 7 p. m. ganaba un día de plazo.
                "fecha_vencimiento": (
                    timezone.localdate(comunicacion.fecha_recepcion)
                    + timedelta(days=regla.plazo_dias)
                ),
            },
        )
