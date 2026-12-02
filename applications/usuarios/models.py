import os
import uuid

from django.conf import settings
from django.db import models


def _ruta_firma(instancia, nombre):
    # Nombre aleatorio: la imagen no queda en una URL fácil de adivinar.
    extension = os.path.splitext(nombre)[1].lower() or ".png"
    return f"firmas/{uuid.uuid4().hex}{extension}"


class FirmaUsuario(models.Model):
    """Imagen de la firma manuscrita de quien autoriza consecutivos."""

    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="firma",
    )
    imagen = models.ImageField(upload_to=_ruta_firma)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Firma de usuario"
        verbose_name_plural = "Firmas de usuarios"

    def __str__(self):
        return f"Firma de {self.usuario}"


def ruta_firma_de(usuario):
    """Ruta en disco de la firma del usuario, o None si no la ha cargado."""
    if not usuario:
        return None
    firma = FirmaUsuario.objects.filter(usuario=usuario).first()
    if firma and firma.imagen and os.path.exists(firma.imagen.path):
        return firma.imagen.path
    return None
