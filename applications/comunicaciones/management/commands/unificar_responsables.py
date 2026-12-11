"""Unifica dos responsables duplicados (misma persona registrada dos veces).

    python manage.py unificar_responsables --conservar 1 --eliminar 3 [--simular]

Pasa al que se conserva las comunicaciones, asignaciones y reglas del otro, y
luego borra el duplicado. Si una comunicación quedaba asignada a los dos, se
deja una sola asignación activa. Si el duplicado tenía usuario y el que se
conserva no, el usuario también se pasa.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from applications.comunicaciones.models import Asignacion, Comunicacion, Regla, Responsable


class Command(BaseCommand):
    help = "Unifica dos responsables duplicados."

    def add_arguments(self, parser):
        parser.add_argument("--conservar", type=int, required=True)
        parser.add_argument("--eliminar", type=int, required=True)
        parser.add_argument("--simular", action="store_true")

    def handle(self, *args, conservar, eliminar, simular, **opciones):
        if conservar == eliminar:
            raise CommandError("Indique dos responsables distintos.")
        try:
            destino = Responsable.objects.get(pk=conservar)
            origen = Responsable.objects.get(pk=eliminar)
        except Responsable.DoesNotExist as error:
            raise CommandError(str(error))

        with transaction.atomic():
            comunicaciones = Comunicacion.objects.filter(responsable=origen).update(responsable=destino)
            reglas = Regla.objects.filter(responsable=origen).update(responsable=destino)

            ya_activas = set(
                Asignacion.objects.filter(responsable=destino, activa=True)
                .values_list("comunicacion_id", flat=True)
            )
            duplicadas = Asignacion.objects.filter(
                responsable=origen, activa=True, comunicacion_id__in=ya_activas,
            ).update(activa=False)
            asignaciones = Asignacion.objects.filter(responsable=origen).update(responsable=destino)

            if origen.usuario_id and not destino.usuario_id:
                destino.usuario_id = origen.usuario_id
                destino.save(update_fields=["usuario"])

            origen.delete()

            self.stdout.write(
                f"{origen.nombre} (id {eliminar}) → id {conservar}: "
                f"{comunicaciones} comunicaciones, {asignaciones} asignaciones "
                f"({duplicadas} repetidas desactivadas), {reglas} reglas."
            )
            if simular:
                transaction.set_rollback(True)
                self.stdout.write("Simulación: no se guardó ningún cambio.")
            else:
                self.stdout.write(self.style.SUCCESS("Responsables unificados."))
