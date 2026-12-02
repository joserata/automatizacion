"""Sincroniza la bandeja de entrada de Gmail.

Uso:
    python manage.py sincronizar_gmail              # una sola pasada
    python manage.py sincronizar_gmail --continuo   # proceso permanente (producción)

En desarrollo, ``runserver`` ya sincroniza solo (gmail_scheduler). En
producción (waitress, gunicorn, IIS…) ese hilo no existe: se ejecuta este
comando con ``--continuo`` como servicio, o una pasada por minuto desde el
Programador de tareas / cron. El bloqueo en MySQL garantiza que dos
ejecuciones simultáneas no procesen el mismo correo.
"""

import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.utils import timezone

from applications.comunicaciones.services import GmailSyncError, sincronizar_gmail


class Command(BaseCommand):
    help = "Importa los correos entrantes de Gmail (radicado, PDF, Drive y delegación)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--continuo",
            action="store_true",
            help="Queda corriendo y sincroniza cada GMAIL_AUTO_SYNC_INTERVAL segundos.",
        )
        parser.add_argument(
            "--intervalo",
            type=int,
            default=None,
            help="Segundos entre sincronizaciones en modo continuo (mínimo 60).",
        )

    def _una_pasada(self):
        close_old_connections()
        try:
            creados, actualizados = sincronizar_gmail()
        finally:
            close_old_connections()
        hora = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")
        self.stdout.write(
            self.style.SUCCESS(f"[{hora}] Gmail sincronizado: {creados} nuevos, {actualizados} actualizados.")
        )

    def handle(self, *args, **options):
        if not options["continuo"]:
            try:
                self._una_pasada()
            except GmailSyncError as error:
                raise CommandError(str(error)) from error
            return

        intervalo = max(60, options["intervalo"] or int(settings.GMAIL_AUTO_SYNC_INTERVAL))
        self.stdout.write(f"Sincronización continua de Gmail cada {intervalo} segundos. Ctrl+C para detener.")
        try:
            while True:
                try:
                    self._una_pasada()
                except GmailSyncError as error:
                    # Token vencido, sin red, etc.: se informa y se reintenta.
                    self.stderr.write(self.style.ERROR(f"No fue posible sincronizar: {error}"))
                except Exception as error:  # el servicio no debe caerse por un correo raro
                    self.stderr.write(self.style.ERROR(f"Error inesperado al sincronizar: {error!r}"))
                time.sleep(intervalo)
        except KeyboardInterrupt:
            self.stdout.write("Sincronización continua detenida.")
