"""Completa adjuntos y paquetes .zip de radicados que ya existían.

Antes, la sincronización solo marcaba "tiene adjuntos" sin descargarlos. Este
comando baja de Gmail los adjuntos de esas entradas y arma su paquete .zip
(radicado + adjuntos), igual que se hace ahora al radicar.

    python manage.py descargar_adjuntos                # cuenta de Gmail actual
    python manage.py descargar_adjuntos --desde 2026-11-01
    python manage.py descargar_adjuntos --simular      # solo muestra qué haría
"""

from datetime import datetime

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone
from applications.comunicaciones.pdf_service import generar_pdf
from applications.comunicaciones.services import _servicio_gmail, descargar_adjuntos
from applications.home.services import comunicaciones_cuenta_actual


class Command(BaseCommand):
    help = "Descarga los adjuntos de radicados existentes y arma su paquete .zip."

    def add_arguments(self, parser):
        parser.add_argument("--desde", help="Solo entradas recibidas desde esta fecha (AAAA-MM-DD).")
        parser.add_argument("--simular", action="store_true", help="No descarga nada; solo lista.")

    def handle(self, *args, desde=None, simular=False, **opciones):
        entradas = (
            comunicaciones_cuenta_actual()
            .filter(tipo="ENTRADA", tiene_adjuntos=True)
            .exclude(gmail_id="")
            .exclude(radicado__isnull=True)
            .filter(Q(paquete_zip="") | Q(paquete_zip__isnull=True))
            .order_by("fecha")
        )
        if desde:
            entradas = entradas.filter(
                fecha__gte=timezone.make_aware(datetime.fromisoformat(desde))
            )

        total = entradas.count()
        self.stdout.write(f"Radicados con adjuntos sin paquete: {total}")
        if simular or not total:
            for c in entradas:
                self.stdout.write(f"  {c.radicado} · {c.asunto[:70]}")
            return

        servicio = _servicio_gmail()
        con_paquete = errores = 0
        for c in entradas:
            try:
                descargar_adjuntos(servicio, c)
                c.refresh_from_db()
                if c.adjuntos.exists():
                    # Regenera el PDF del radicado (Drive no lo duplica) y
                    # arma el .zip con los adjuntos.
                    generar_pdf(c)
                    c.refresh_from_db()
                if c.paquete_zip:
                    con_paquete += 1
                    self.stdout.write(self.style.SUCCESS(f"  {c.radicado}: paquete listo"))
                else:
                    self.stdout.write(f"  {c.radicado}: sin adjuntos reales (solo imágenes del cuerpo)")
            except Exception as error:
                errores += 1
                self.stdout.write(self.style.WARNING(f"  {c.radicado}: {error}"))

        self.stdout.write(f"Paquetes creados: {con_paquete} · Con error: {errores}")
