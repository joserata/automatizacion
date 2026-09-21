from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def marcar_registros_historicos(apps, schema_editor):
    Consecutivo = apps.get_model("comunicaciones", "Consecutivo")
    ComunicacionObservacion = apps.get_model("comunicaciones", "ComunicacionObservacion")
    Consecutivo.objects.filter(estado_flujo="BORRADOR").update(estado_flujo="AUTORIZADO")
    ComunicacionObservacion.objects.filter(estado="ABIERTA").update(estado="CERRADA")


class Migration(migrations.Migration):
    dependencies = [("comunicaciones", "0014_consecutivo_comunicacion_and_more")]

    operations = [
        migrations.AddField(
            model_name="consecutivo", name="estado_flujo",
            field=models.CharField(choices=[("BORRADOR", "Borrador"), ("EN_TRAMITE", "En trámite"), ("AUTORIZADO", "Autorizado y firmado")], default="BORRADOR", max_length=15),
        ),
        migrations.AddField(
            model_name="consecutivo", name="firmado_por",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="consecutivos_firmados", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(model_name="consecutivo", name="fecha_firma", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(
            model_name="comunicacionobservacion", name="estado",
            field=models.CharField(choices=[("ABIERTA", "Abierta"), ("CERRADA", "Cerrada")], default="ABIERTA", max_length=10),
        ),
        migrations.AddField(
            model_name="comunicacionobservacion", name="cerrada_por",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="observaciones_cerradas", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(model_name="comunicacionobservacion", name="fecha_cierre", field=models.DateTimeField(blank=True, null=True)),
        migrations.RunPython(marcar_registros_historicos, migrations.RunPython.noop),
    ]
