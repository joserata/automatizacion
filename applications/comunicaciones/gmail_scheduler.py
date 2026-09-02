"""Sincronización periódica de Gmail durante el servidor de desarrollo."""

import logging
import os
import sys
from threading import Event, Lock, Thread

from django.conf import settings
from django.db import close_old_connections

from .services import GmailSyncError, sincronizar_gmail


logger = logging.getLogger(__name__)
_scheduler_lock = Lock()
_scheduler_started = False


def _ejecutar_sincronizacion(stop_event):
    """Sincroniza de inmediato y luego repite según el intervalo configurado."""
    intervalo = max(60, int(settings.GMAIL_AUTO_SYNC_INTERVAL))

    while not stop_event.is_set():
        close_old_connections()
        try:
            creados, actualizados = sincronizar_gmail()
            logger.info(
                "Sincronizacion automatica de Gmail terminada: %s nuevos, %s actualizados.",
                creados,
                actualizados,
            )
        except GmailSyncError as error:
            logger.warning("No fue posible sincronizar Gmail automaticamente: %s", error)
        except Exception:
            logger.exception("Error inesperado durante la sincronizacion automatica de Gmail.")
        finally:
            close_old_connections()

        stop_event.wait(intervalo)


def iniciar_sincronizacion_automatica():
    """Inicia un único hilo al ejecutar ``manage.py runserver``.

    El autorecargador de Django levanta un proceso padre y uno hijo; RUN_MAIN
    evita iniciar el sincronizador dos veces. En producción la programación
    debe hacerla el servicio o scheduler de despliegue correspondiente.
    """
    global _scheduler_started

    if not settings.GMAIL_AUTO_SYNC_ENABLED or "runserver" not in sys.argv:
        return

    if settings.DEBUG and os.environ.get("RUN_MAIN") != "true":
        return

    with _scheduler_lock:
        if _scheduler_started:
            return

        _scheduler_started = True
        stop_event = Event()
        Thread(
            target=_ejecutar_sincronizacion,
            args=(stop_event,),
            name="gmail-auto-sync",
            daemon=True,
        ).start()
