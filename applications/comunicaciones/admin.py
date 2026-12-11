from django.contrib import admin
from django.utils.html import format_html
from .models import Alerta, Adjunto, AdjuntoConsecutivo, Area, Comunicacion, ConfiguracionSeguridad, Consecutivo, FiltroDelegacion, Historial, Regla, ReglaAlerta, Responsable


@admin.register(Alerta)
class AlertaAdmin(admin.ModelAdmin):
    list_display = (
        "comunicacion", "regla", "fecha_vencimiento", "dias_restantes",
        "semaforo", "estado",
    )
    list_filter = ("estado", "regla")
    search_fields = ("comunicacion__radicado", "comunicacion__asunto", "regla__nombre")
    readonly_fields = ("fecha_creacion", "fecha_actualizacion")

    @admin.display(description="Semáforo")
    def semaforo(self, alerta):
        color = alerta.color_semaforo
        colores = {"VERDE": "#198754", "AMARILLO": "#b58100", "ROJO": "#dc3545", "GRIS": "#6c757d"}
        return format_html(
            '<strong style="color: {}">● {}</strong>', colores[color], alerta.get_estado_display() if color == "GRIS" else color.title()
        )

admin.site.register(Responsable)
@admin.register(Regla)
class ReglaAdmin(admin.ModelAdmin):
    list_display = ("palabra", "coincidencia", "prioridad", "responsable", "activa")
    list_filter = ("coincidencia", "activa")


@admin.register(FiltroDelegacion)
class FiltroDelegacionAdmin(admin.ModelAdmin):
    list_display = ("palabra", "coincidencia", "activo")


@admin.register(ReglaAlerta)
class ReglaAlertaAdmin(admin.ModelAdmin):
    list_display = ("nombre", "palabras_clave", "plazo_dias", "tipo_dias", "dias_alerta", "buscar_en_cuerpo", "prioridad", "activa")
    list_filter = ("tipo_dias", "activa")
@admin.register(Comunicacion)
class ComunicacionAdmin(admin.ModelAdmin):
    list_display = ("radicado", "fecha", "remitente", "asunto", "estado", "seguridad_nivel", "seguridad_estado")
    list_filter = ("tipo", "estado", "seguridad_nivel", "seguridad_estado")
    search_fields = ("radicado", "consecutivo", "asunto", "remitente")
    # La decisión de seguridad se toma en la pantalla Seguridad (queda en el historial).
    readonly_fields = (
        "seguridad_nivel", "seguridad_puntaje", "seguridad_senales", "seguridad_estado",
        "seguridad_revisado_por", "seguridad_fecha_revision", "seguridad_observacion",
    )


admin.site.register(Adjunto)
admin.site.register(Historial)
admin.site.register(Consecutivo)
admin.site.register(AdjuntoConsecutivo)


@admin.register(Area)
class AreaAdmin(admin.ModelAdmin):
    list_display = ("nombre", "activa")
    filter_horizontal = ("miembros",)


@admin.register(ConfiguracionSeguridad)
class ConfiguracionSeguridadAdmin(admin.ModelAdmin):
    # Se edita en Seguridad > Configuración (valida los dominios y umbrales).
    list_display = ("__str__", "umbral_sospechoso", "umbral_peligroso", "actualizado_por", "fecha_actualizacion")
    readonly_fields = ("actualizado_por", "fecha_actualizacion")

    def has_add_permission(self, request):
        return not ConfiguracionSeguridad.objects.exists()
