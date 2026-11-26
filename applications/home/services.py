from datetime import datetime

from django.conf import settings

from applications.comunicaciones.models import Comunicacion


def desde_cuenta_actual(queryset):
    """Limita un queryset a lo creado desde que se conectó la cuenta de Gmail actual.

    El historial de cuentas anteriores se conserva en la base de datos, pero no
    se muestra en las pantallas. Con GMAIL_ACCOUNT_DESDE vacío se ve todo.
    No usar en la numeración de radicados/consecutivos: debe ser continua.
    """
    if settings.GMAIL_ACCOUNT_DESDE:
        queryset = queryset.filter(
            fecha_creacion__gte=datetime.fromisoformat(settings.GMAIL_ACCOUNT_DESDE)
        )
    return queryset


def comunicaciones_cuenta_actual():
    """Comunicaciones sincronizadas con la cuenta de Gmail actual."""
    return desde_cuenta_actual(Comunicacion.objects.all())


def consecutivos_cuenta_actual():
    """Consecutivos creados desde que se conectó la cuenta de Gmail actual."""
    from applications.comunicaciones.models import Consecutivo

    return desde_cuenta_actual(Consecutivo.objects.all())


class DashboardService:
    @staticmethod
    def obtener_indicadores():
        comunicaciones = comunicaciones_cuenta_actual()
        return {
            "entrantes": comunicaciones.filter(tipo="ENTRADA").count(),
            "salientes": comunicaciones.filter(tipo="SALIDA").count(),
            "radicados": comunicaciones.exclude(radicado__isnull=True).exclude(radicado="").count(),
            "pendientes": comunicaciones.exclude(estado="FINALIZADO").count(),
            "delegados": comunicaciones.filter(estado="DELEGADO").count(),
            "en_proceso": comunicaciones.filter(estado="EN_PROCESO").count(),
            "finalizados": comunicaciones.filter(estado="FINALIZADO").count(),
        }