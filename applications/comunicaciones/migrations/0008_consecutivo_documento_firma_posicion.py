# Generated manually for the signed-consultant-document feature.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("comunicaciones", "0007_asignacion_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="consecutivo",
            name="documento",
            field=models.FileField(blank=True, null=True, upload_to="consecutivos_pdf/%Y/%m/", verbose_name="Documento firmado"),
        ),
        migrations.AddField(
            model_name="consecutivo",
            name="firma_x",
            field=models.FloatField(default=0.5),
        ),
        migrations.AddField(
            model_name="consecutivo",
            name="firma_y",
            field=models.FloatField(default=0.5),
        ),
    ]
