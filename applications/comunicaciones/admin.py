from django.contrib import admin
from django.utils.html import format_html
from .models import Alerta, Adjunto, Comunicacion, Consecutivo, FiltroDelegacion, Historial, Regla, ReglaAlerta, Responsable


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
admin.site.register(Regla)
admin.site.register(FiltroDelegacion)
admin.site.register(ReglaAlerta)
admin.site.register(Comunicacion)
admin.site.register(Adjunto)
admin.site.register(Historial)
admin.site.register(Consecutivo)
