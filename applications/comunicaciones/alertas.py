"""Alertas de plazo a partir del asunto (y el cuerpo) de comunicaciones entrantes.

* Se crean al recibir el correo si el asunto, o el cuerpo sin historial
  citado ni firma (si la regla lo indica), coincide con una regla activa.
* No se crean para correos en cuarentena o con amenaza confirmada.
* El vencimiento se cuenta en días hábiles (festivos de Colombia) o
  calendario, según la regla, desde el día siguiente a la recepción.
* Si cambia el plazo de una regla, se recalculan sus alertas activas.
* Se cierran ("Atendida") cuando la respuesta con consecutivo queda firmada.
"""

import re
import unicodedata
from datetime import timedelta

from django.utils import timezone

from .festivos import sumar_dias_habiles
from .models import Alerta, ReglaAlerta


def normalizar(texto):
    texto = unicodedata.normalize("NFD", texto or "")
    texto = "".join(caracter for caracter in texto if unicodedata.category(caracter) != "Mn")
    return re.sub(r"\s+", " ", texto).strip().lower()


def expresiones_regla(regla):
    return [normalizar(expresion) for expresion in regla.palabras_clave.split(",") if expresion.strip()]


def calcular_vencimiento(regla, recibido):
    """Fecha de vencimiento para un correo recibido en `recibido` (fecha local)."""
    if regla.tipo_dias == "HABILES":
        return sumar_dias_habiles(recibido, regla.plazo_dias)
    return recibido + timedelta(days=regla.plazo_dias)


def _fecha_recibido(comunicacion):
    # Fecha en hora de Colombia: con .date() sobre la hora UTC, un correo
    # recibido después de las 7 p. m. ganaba un día de plazo.
    return timezone.localdate(comunicacion.fecha_recepcion)


def _aparece(expresion, texto):
    """La expresión empieza en el inicio de una palabra ("tutela" no salta en "retutelar")."""
    return re.search(r"(?<!\w)" + re.escape(expresion), texto) is not None


def crear_alertas_para_comunicacion(comunicacion):
    """Crea alertas idempotentemente; puede invocarse después de cada sincronización.

    Un correo en cuarentena o con amenaza confirmada no genera alertas (y se
    quitan las activas que tuviera): no se puede atender hasta que el
    Administrador lo libere. Al liberarlo se guardan sus campos de seguridad,
    esta función vuelve a correr y crea las alertas con el plazo original.
    """
    if comunicacion.tipo != "ENTRADA":
        return

    if comunicacion.bloqueada_por_seguridad:
        Alerta.objects.filter(comunicacion=comunicacion, estado="ACTIVA").delete()
        return

    asunto = normalizar(comunicacion.asunto)
    cuerpo = None  # se calcula solo si alguna regla lo necesita

    for regla in ReglaAlerta.objects.filter(activa=True):
        expresiones = expresiones_regla(regla)
        coincide = any(_aparece(expresion, asunto) for expresion in expresiones)
        if not coincide and regla.buscar_en_cuerpo:
            if cuerpo is None:
                from .texto_correo import texto_propio

                cuerpo = normalizar(texto_propio("", comunicacion.mensaje))
            coincide = any(_aparece(expresion, cuerpo) for expresion in expresiones)
        if not coincide:
            continue

        Alerta.objects.get_or_create(
            comunicacion=comunicacion,
            regla=regla,
            defaults={"fecha_vencimiento": calcular_vencimiento(regla, _fecha_recibido(comunicacion))},
        )


def recalcular_alertas_de_regla(regla):
    """Ajusta el vencimiento de las alertas activas si cambió el plazo o el tipo de días."""
    actualizadas = 0
    for alerta in Alerta.objects.filter(regla=regla, estado="ACTIVA").select_related("comunicacion"):
        nueva = calcular_vencimiento(regla, _fecha_recibido(alerta.comunicacion))
        if nueva != alerta.fecha_vencimiento:
            alerta.fecha_vencimiento = nueva
            alerta.save(update_fields=["fecha_vencimiento", "fecha_actualizacion"])
            actualizadas += 1
    return actualizadas


def cerrar_alertas_por_respuesta(consecutivo):
    """Marca como atendidas las alertas activas del radicado que se respondió."""
    if not consecutivo.comunicacion_id:
        return 0
    ahora = consecutivo.fecha_firma or timezone.now()
    alertas = list(Alerta.objects.filter(comunicacion_id=consecutivo.comunicacion_id, estado="ACTIVA"))
    for alerta in alertas:
        a_tiempo = timezone.localdate(ahora) <= alerta.fecha_vencimiento
        alerta.estado = "ATENDIDA"
        alerta.fecha_atencion = ahora
        alerta.observaciones = (
            f"{alerta.observaciones}\n" if alerta.observaciones else ""
        ) + f"Atendida con {consecutivo.consecutivo} ({'a tiempo' if a_tiempo else 'fuera de plazo'})."
        alerta.save(update_fields=["estado", "fecha_atencion", "observaciones", "fecha_actualizacion"])
    return len(alertas)
