from django.db import migrations


class Migration(migrations.Migration):
    """Corrige el nombre del campo renombrado por error en la migración 0012.

    El semáforo de alertas (Alerta.color_semaforo) usa ``dias_alerta``; con
    ``dias_prta`` la pantalla de Entradas fallaba al mostrar una alerta.
    """

    dependencies = [
        ("comunicaciones", "0019_consecutivo_correo_destinatario_and_more"),
    ]

    operations = [
        migrations.RenameField(
            model_name="reglaalerta",
            old_name="dias_prta",
            new_name="dias_alerta",
        ),
    ]
