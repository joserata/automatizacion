from django.db.models.signals import post_save
from django.dispatch import receiver

from .alertas import (
    cerrar_alertas_por_respuesta,
    crear_alertas_para_comunicacion,
    recalcular_alertas_de_regla,
)
from .models import Comunicacion, Consecutivo, ReglaAlerta


@receiver(post_save, sender=Comunicacion)
def crear_alertas_al_recibir_comunicacion(sender, instance, **kwargs):
    crear_alertas_para_comunicacion(instance)


@receiver(post_save, sender=ReglaAlerta)
def recalcular_al_cambiar_regla(sender, instance, created, **kwargs):
    if not created:
        recalcular_alertas_de_regla(instance)


@receiver(post_save, sender=Consecutivo)
def cerrar_alertas_al_firmar_respuesta(sender, instance, **kwargs):
    # La respuesta cuenta cuando queda autorizada y firmada (cualquier vía:
    # firma inmediata del Consultor/Administrador o firma de un borrador).
    if instance.estado_flujo == "AUTORIZADO" and instance.comunicacion_id:
        cerrar_alertas_por_respuesta(instance)
