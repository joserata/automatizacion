from datetime import datetime

from django.conf import settings
from django.db.models import Q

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


# ==========================================================
# VISIBILIDAD DE ENTRADAS POR ROL (única fuente de verdad)
# ==========================================================
# La usan la vista de Entradas, la Bandeja de respuesta, el panel del
# Operador y los avisos. Cambiar aquí cambia todas a la vez.

def _es_el_usuario(prefijo, user):
    """Q: el responsable en `prefijo` está activo y es el usuario (enlace o correo)."""
    q = Q(**{f"{prefijo}usuario": user})
    if user.email:
        q |= Q(**{f"{prefijo}correo__iexact": user.email})
    return Q(**{f"{prefijo}activo": True}) & q


def filtro_delegado_a(user):
    """Q de las entradas delegadas al usuario.

    Una entrada es del usuario si está a cargo de:
      * un responsable que es él (principal o en una asignación activa), o
      * un área activa de la que él es miembro (principal o asignación activa).
    "Es él" = responsable activo enlazado a su usuario o con su mismo correo.
    """
    return (
        _es_el_usuario("responsable__", user)
        | (Q(asignaciones__activa=True) & _es_el_usuario("asignaciones__responsable__", user))
        | (Q(area__activa=True) & _es_el_usuario("area__miembros__", user))
        | (
            Q(asignaciones__activa=True, asignaciones__area__activa=True)
            & _es_el_usuario("asignaciones__area__miembros__", user)
        )
    )


def sin_delegar(queryset):
    """Entradas que no están a cargo de ninguna persona ni área.

    Las bloqueadas por seguridad (cuarentena / amenaza) no cuentan: no se
    pueden asignar y se atienden en el panel de Seguridad.
    """
    return queryset.filter(responsable__isnull=True, area__isnull=True).exclude(
        seguridad_estado__in=Comunicacion.ESTADOS_BLOQUEADOS
    )


def sin_bloqueo_de_seguridad(queryset):
    """Excluye las comunicaciones en cuarentena o con amenaza confirmada."""
    return queryset.exclude(seguridad_estado__in=Comunicacion.ESTADOS_BLOQUEADOS)


def entradas_delegadas_a(user):
    """Entradas delegadas al usuario (lo que ve un Operador)."""
    return (
        comunicaciones_cuenta_actual()
        .filter(tipo="ENTRADA", estado="DELEGADO")
        .filter(filtro_delegado_a(user))
        .distinct()
    )


def entradas_visibles(user):
    """Entradas que el usuario puede ver según su rol.

    Administrador y Consultor: todas. Transacción: las remitidas a
    Transacción. Operador: las que le delegaron. Otros: ninguna.
    """
    comunicaciones = (
        comunicaciones_cuenta_actual()
        .filter(tipo="ENTRADA")
        .select_related("responsable", "usuario", "area")
        .order_by("-fecha")
    )
    grupos = set(user.groups.values_list("name", flat=True))

    if user.is_superuser or "Administrador" in grupos:
        return comunicaciones
    if "Transaccion" in grupos:
        return comunicaciones.filter(remitido_transaccion=True)
    if "Operador" in grupos:
        return comunicaciones.filter(estado="DELEGADO").filter(filtro_delegado_a(user)).distinct()
    if "Consultor" in grupos:
        return comunicaciones
    return comunicaciones.none()


class DashboardService:
    @staticmethod
    def obtener_indicadores():
        comunicaciones = comunicaciones_cuenta_actual()
        return {
            "entrantes": comunicaciones.filter(tipo="ENTRADA").count(),
            "salientes": consecutivos_cuenta_actual().count(),
            "radicados": comunicaciones.exclude(radicado__isnull=True).exclude(radicado="").count(),
            "pendientes": comunicaciones.exclude(estado="FINALIZADO").count(),
            "delegados": comunicaciones.filter(estado="DELEGADO").count(),
            "en_proceso": comunicaciones.filter(estado="EN_PROCESO").count(),
            "finalizados": comunicaciones.filter(estado="FINALIZADO").count(),
        }