"""Avisos entre usuarios del flujo de consecutivos.

Dos canales:

* En la aplicación (campana del encabezado): se calcula al vuelo a partir del
  estado real de los trámites, así nunca queda un aviso "viejo" de algo que ya
  se resolvió.
* Por correo: se envía en el momento de cada evento (borrador creado,
  observaciones, corrección, firma). Está apagado por defecto
  (settings.AVISOS_POR_CORREO) hasta que los usuarios tengan su correo real.
"""

import base64
import logging
from email.message import EmailMessage

from django.conf import settings
from django.contrib.auth.models import User
from django.db.models import Q
from django.urls import reverse


from .services import comunicaciones_cuenta_actual, consecutivos_cuenta_actual

logger = logging.getLogger(__name__)

GRUPOS_FIRMANTES = ("Consultor", "Administrador")


def _es_firmante(user):
    return user.is_superuser or user.groups.filter(name__in=GRUPOS_FIRMANTES).exists()


# ==========================================================
# AVISOS EN LA APLICACIÓN
# ==========================================================

def avisos_de(user):
    """Lista de avisos pendientes del usuario: [{icono, texto, url, cantidad}]."""
    if not user.is_authenticated:
        return []

    avisos = []
    mis_consecutivos = reverse("home:consulta_consecutivos")

    # Consultor / Administrador: borradores esperando revisión y firma.
    if _es_firmante(user):
        por_firmar = consecutivos_cuenta_actual().filter(estado_flujo="BORRADOR").count()
        if por_firmar:
            avisos.append({
                "icono": "draw",
                "texto": f"{por_firmar} consecutivo{'s' if por_firmar != 1 else ''} por revisar y firmar",
                "url": mis_consecutivos,
                "cantidad": por_firmar,
            })

    # Quien elaboró: consecutivos con observaciones por corregir.
    por_corregir = consecutivos_cuenta_actual().filter(
        usuario=user, estado_flujo="EN_TRAMITE"
    ).count()
    if por_corregir:
        avisos.append({
            "icono": "rate_review",
            "texto": f"{por_corregir} consecutivo{'s' if por_corregir != 1 else ''} con observaciones por corregir",
            "url": mis_consecutivos,
            "cantidad": por_corregir,
        })

    # Operador: radicados que le delegaron y aún no tienen respuesta.
    if user.groups.filter(name="Operador").exists():
        delegacion = Q(responsable__usuario=user) | Q(
            asignaciones__responsable__usuario=user, asignaciones__activa=True
        )
        if user.email:
            delegacion |= Q(responsable__correo__iexact=user.email) | Q(
                asignaciones__responsable__correo__iexact=user.email,
                asignaciones__activa=True,
            )
        por_responder = (
            comunicaciones_cuenta_actual()
            .filter(tipo="ENTRADA", estado="DELEGADO")
            .filter(Q(consecutivo__isnull=True) | Q(consecutivo=""))
            .filter(delegacion)
            .distinct()
            .count()
        )
        if por_responder:
            avisos.append({
                "icono": "forward_to_inbox",
                "texto": f"{por_responder} radicado{'s' if por_responder != 1 else ''} asignado{'s' if por_responder != 1 else ''} por responder",
                "url": reverse("home:bandeja_respuesta"),
                "cantidad": por_responder,
            })

    return avisos


# ==========================================================
# AVISOS POR CORREO
# ==========================================================

def _enviar(destinatarios, asunto, cuerpo):
    """Envía un aviso por Gmail. Nunca interrumpe el trámite si falla."""
    correos = sorted({(u.email or "").strip().lower() for u in destinatarios} - {""})
    if not correos or not getattr(settings, "AVISOS_POR_CORREO", False):
        return False

    mensaje = EmailMessage()
    mensaje["To"] = ", ".join(correos)
    mensaje["Subject"] = f"[SGES] {asunto}"[:500]
    mensaje.set_content(
        cuerpo
        + "\n\nIngrese al sistema para continuar el trámite."
        + "\n\nEste aviso fue enviado automáticamente por el Sistema de Gestión de Entradas y Salidas."
    )
    try:
        from applications.comunicaciones.services import _servicio_gmail

        raw = base64.urlsafe_b64encode(mensaje.as_bytes()).decode("utf-8")
        _servicio_gmail().users().messages().send(userId="me", body={"raw": raw}).execute()
        return True
    except Exception:
        logger.exception("No fue posible enviar el aviso por correo: %s", asunto)
        return False


def _firmantes(excepto=None):
    usuarios = User.objects.filter(is_active=True).filter(
        Q(is_superuser=True) | Q(groups__name__in=GRUPOS_FIRMANTES)
    ).distinct()
    if excepto is not None:
        usuarios = usuarios.exclude(pk=excepto.pk)
    return usuarios


def _nombre(user):
    if not user:
        return "Un usuario"
    return user.get_full_name().strip() or user.username


def _referencia(consecutivo):
    texto = f"{consecutivo.consecutivo} - {consecutivo.asunto}"
    if consecutivo.comunicacion and consecutivo.comunicacion.radicado:
        texto += f" (respuesta a {consecutivo.comunicacion.radicado})"
    return texto


def avisar_borrador_creado(consecutivo, autor):
    """Un borrador queda esperando revisión y firma."""
    return _enviar(
        _firmantes(excepto=autor),
        f"Consecutivo por revisar y firmar: {consecutivo.consecutivo}",
        f"{_nombre(autor)} elaboró el consecutivo {_referencia(consecutivo)} "
        "y está esperando su revisión y firma.",
    )


def avisar_observaciones(consecutivo, revisor, textos):
    """El Consultor/Administrador dejó observaciones al elaborador."""
    if not consecutivo.usuario or consecutivo.usuario == revisor:
        return False
    detalle = "\n".join(f"- {t}" for t in textos if t)
    return _enviar(
        [consecutivo.usuario],
        f"Observaciones en el consecutivo {consecutivo.consecutivo}",
        f"{_nombre(revisor)} registró observaciones en {_referencia(consecutivo)}:\n\n{detalle}\n\n"
        "Corríjalo desde Mis Consecutivos (botón Editar).",
    )


def avisar_corregido(consecutivo, autor):
    """El elaborador corrigió el consecutivo: vuelve a quedar para firma."""
    return _enviar(
        _firmantes(excepto=autor),
        f"Consecutivo corregido, listo para firma: {consecutivo.consecutivo}",
        f"{_nombre(autor)} corrigió {_referencia(consecutivo)} según las observaciones. "
        "Está listo para su revisión y firma.",
    )


def avisar_firmado(consecutivo, firmante, envio=None):
    """Se firmó el consecutivo: se informa a quien lo elaboró."""
    if not consecutivo.usuario or consecutivo.usuario == firmante:
        return False
    texto = f"{_nombre(firmante)} firmó y autorizó {_referencia(consecutivo)}."
    if envio and envio[0]:
        texto += f" El documento fue enviado por correo a {envio[1]}."
    elif consecutivo.enviar_correo:
        texto += " No fue posible enviarlo por correo; revise la columna Envío en Salidas."
    return _enviar([consecutivo.usuario], f"Consecutivo firmado: {consecutivo.consecutivo}", texto)
