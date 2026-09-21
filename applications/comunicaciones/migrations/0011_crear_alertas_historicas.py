from django.db import migrations


def crear_alertas_historicas(apps, schema_editor):
    Comunicacion = apps.get_model("comunicaciones", "Comunicacion")
    ReglaAlerta = apps.get_model("comunicaciones", "ReglaAlerta")
    Alerta = apps.get_model("comunicaciones", "Alerta")

    import re
    import unicodedata
    from datetime import timedelta

    def normalizar(texto):
        texto = unicodedata.normalize("NFD", texto or "")
        texto = "".join(
            c for c in texto
            if unicodedata.category(c) != "Mn"
        )
        return re.sub(r"\s+", " ", texto).strip().lower()

    reglas = list(
        ReglaAlerta.objects.filter(activa=True).values(
            "id",
            "palabras_clave",
            "plazo_dias",
        )
    )

    for comunicacion in Comunicacion.objects.filter(
        tipo="ENTRADA"
    ).iterator():

        asunto = normalizar(comunicacion.asunto)

        if not asunto:
            continue

        for regla in reglas:

            expresiones = [
                normalizar(valor)
                for valor in regla["palabras_clave"].split(",")
                if valor.strip()
            ]

            if any(expresion in asunto for expresion in expresiones):

                Alerta.objects.get_or_create(
                    comunicacion_id=comunicacion.id,
                    regla_id=regla["id"],
                    defaults={
                        "fecha_vencimiento": (
                            comunicacion.fecha_recepcion.date()
                            + timedelta(days=regla["plazo_dias"])
                        ),
                    },
                )


class Migration(migrations.Migration):

    dependencies = [
        (
            "comunicaciones",
            "0010_remove_consecutivo_unique_consecutivo_por_usuario_and_more",
        )
    ]

    operations = [
        migrations.RunPython(
            crear_alertas_historicas,
            migrations.RunPython.noop,
        )
    ]