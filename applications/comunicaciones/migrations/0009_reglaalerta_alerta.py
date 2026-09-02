# Generated manually for the configurable traffic-light alerts feature.
from django.db import migrations, models
import django.db.models.deletion


def crear_reglas_iniciales(apps, schema_editor):
    ReglaAlerta = apps.get_model("comunicaciones", "ReglaAlerta")
    reglas = [
        ("Derecho de petición", "derecho de petición,derechos de petición", 15, 3, 10),
        ("Tutela", "tutela", 10, 3, 20),
        (
            "Organismos de control y dependencias",
            "veeduría,contraloría,procuraduría,produraduría,control interno,vicerrectoría general",
            10,
            3,
            30,
        ),
    ]
    for nombre, palabras_clave, plazo_dias, dias_alerta, prioridad in reglas:
        ReglaAlerta.objects.get_or_create(
            nombre=nombre,
            defaults={
                "palabras_clave": palabras_clave,
                "plazo_dias": plazo_dias,
                "dias_alerta": dias_alerta,
                "prioridad": prioridad,
            },
        )


class Migration(migrations.Migration):
    dependencies = [("comunicaciones", "0008_consecutivo_documento_firma_posicion")]

    operations = [
        migrations.CreateModel(
            name="ReglaAlerta",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nombre", models.CharField(max_length=150, unique=True)),
                ("palabras_clave", models.TextField(help_text="Separe las expresiones que deben coincidir en el asunto con comas.")),
                ("plazo_dias", models.PositiveIntegerField(help_text="Plazo en días calendario contado desde la recepción.")),
                ("dias_alerta", models.PositiveIntegerField(default=3, help_text="Días restantes a partir de los cuales el semáforo se muestra amarillo.")),
                ("activa", models.BooleanField(default=True)),
                ("prioridad", models.PositiveSmallIntegerField(default=100, help_text="Una regla con menor número tiene precedencia si hay varias coincidencias.")),
            ],
            options={"verbose_name": "Regla de alerta", "verbose_name_plural": "Reglas de alertas", "ordering": ["prioridad", "nombre"]},
        ),
        migrations.CreateModel(
            name="Alerta",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("fecha_vencimiento", models.DateField(db_index=True)),
                ("estado", models.CharField(choices=[("ACTIVA", "Activa"), ("ATENDIDA", "Atendida"), ("CANCELADA", "Cancelada")], db_index=True, default="ACTIVA", max_length=10)),
                ("observaciones", models.TextField(blank=True)),
                ("fecha_creacion", models.DateTimeField(auto_now_add=True)),
                ("fecha_actualizacion", models.DateTimeField(auto_now=True)),
                ("comunicacion", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="alertas", to="comunicaciones.comunicacion")),
                ("regla", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="alertas", to="comunicaciones.reglaalerta")),
            ],
            options={"verbose_name": "Alerta", "verbose_name_plural": "Alertas", "ordering": ["fecha_vencimiento", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="alerta",
            constraint=models.UniqueConstraint(fields=("comunicacion", "regla"), name="alerta_unica_por_regla_y_comunicacion"),
        ),
        migrations.RunPython(crear_reglas_iniciales, migrations.RunPython.noop),
    ]
