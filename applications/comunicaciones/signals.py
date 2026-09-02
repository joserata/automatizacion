from django.db.models.signals import post_save
from django.dispatch import receiver

from .alertas import crear_alertas_para_comunicacion
from .models import Comunicacion


@receiver(post_save, sender=Comunicacion)
def crear_alertas_al_recibir_comunicacion(sender, instance, **kwargs):
    crear_alertas_para_comunicacion(instance)
