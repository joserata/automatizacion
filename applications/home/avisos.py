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
from django.utils import timezone
from datetime import timedelta

from applications.comunicaciones.models import Alerta

from .services import (
    comunicaciones_cuenta_actual,
    consecutivos_cuenta_actual,
    entradas_delegadas_a,
    sin_delegar,
)

logger = logging.getLogger(__name__)

GRUPOS_FIRMANTES = ("Consultor", "Administrador")


def _es_firmante(user):
    return user.is_superuser or user.groups.filter(name__in=GRUPOS_FIRMANTES).exists()


# ==========================================================
# AVISOS EN LA APLICACIÓN (campana y notificaciones de escritorio)
# ==========================================================
#
# Cada rol tiene sus "pendientes". La campana muestra cuántos hay; las
# notificaciones de escritorio avisan de cada elemento NUEVO, identificado por
# una clave estable (el navegador recuerda cuáles ya mostró).

LIMITE_EVENTOS = 25
DIAS_RADICADOS_NUEVOS = 3


def _grupos(user):
    return set(user.groups.values_list("name", flat=True))


def _sin_respuesta(qs):
    return qs.filter(Q(consecutivo__isnull=True) | Q(consecutivo=""))


def _mis_delegados(user):
    """Entradas delegadas al usuario (la misma regla que su bandeja)."""
    return entradas_delegadas_a(user)


def _alertas_urgentes(comunicaciones):
    """Alertas activas vencidas o en amarillo (el color se calcula al vuelo)."""
    alertas = (
        Alerta.objects.filter(estado="ACTIVA", comunicacion__in=comunicaciones)
        .select_related("comunicacion", "regla")
        .order_by("fecha_vencimiento")
    )
    return [a for a in alertas if a.color_semaforo in ("ROJO", "AMARILLO")]


def _plural(n, singular, plural=None):
    return singular if n == 1 else (plural or singular + "s")


def _bandeja(comunicacion_id, todas=True):
    url = reverse("home:bandeja_respuesta")
    return f"{url}?{'filtro=todas&' if todas else ''}entrada_id={comunicacion_id}"


def _texto_radicado(c):
    return f"{c.radicado or 'Sin radicado'} · {c.asunto or '(Sin asunto)'}"[:160]


def pendientes_de(user):
    """Calcula, en una sola pasada, la campana y los eventos del usuario.

    Devuelve (avisos, eventos):
      avisos  -> [{icono, texto, url, cantidad}] para la campana.
      eventos -> [{clave, titulo, cuerpo, url}] para el escritorio.
    """
    if not user.is_authenticated:
        return [], []

    grupos = _grupos(user)
    es_admin = user.is_superuser or "Administrador" in grupos
    es_firmante = es_admin or "Consultor" in grupos
    avisos, eventos = [], []
    mis_consecutivos = reverse("home:consulta_consecutivos")
    entradas = comunicaciones_cuenta_actual().filter(tipo="ENTRADA")
    consecutivos = consecutivos_cuenta_actual()

    def aviso(cantidad, icono, texto, url):
        if cantidad:
            avisos.append({"icono": icono, "texto": texto, "url": url, "cantidad": cantidad})

    # ---------- Operador: radicados que le delegaron ----------
    if "Operador" in grupos:
        por_responder = list(
            _sin_respuesta(_mis_delegados(user))
            .select_related("responsable", "area")
            .prefetch_related("asignaciones__responsable", "asignaciones__area")
            .order_by("-fecha")
        )
        aviso(len(por_responder), "forward_to_inbox",
              f"{len(por_responder)} {_plural(len(por_responder), 'radicado asignado', 'radicados asignados')} por responder",
              reverse("home:bandeja_respuesta"))
        for c in por_responder[:LIMITE_EVENTOS]:
            eventos.append({
                # Incluye el responsable y el área: una reasignación vuelve a avisar.
                "clave": f"asignado:{c.id}:{c.responsable_id}" + (f":a{c.area_id}" if c.area_id else ""),
                "titulo": "Nuevo radicado asignado",
                "cuerpo": _texto_radicado(c) + f" · A cargo de {c.delegado_a_texto()}",
                "url": _bandeja(c.id, todas=False),
            })
        urgentes = _alertas_urgentes([c.id for c in por_responder])
        aviso(len(urgentes), "alarm",
              f"{len(urgentes)} {_plural(len(urgentes), 'plazo')} vencido{'' if len(urgentes) == 1 else 's'} o por vencer",
              reverse("home:bandeja_respuesta"))

    # ---------- Consultor: correos que llegan ----------
    if "Consultor" in grupos:
        desde = timezone.now() - timedelta(days=DIAS_RADICADOS_NUEVOS)
        for c in (entradas.exclude(radicado__isnull=True).filter(fecha_creacion__gte=desde)
                  .exclude(seguridad_estado__in=("CUARENTENA", "AMENAZA"))
                  .select_related("responsable", "area")
                  .prefetch_related("asignaciones__responsable", "asignaciones__area")
                  .order_by("-fecha_creacion")[:LIMITE_EVENTOS]):
            eventos.append({
                "clave": f"radicado:{c.id}",
                "titulo": "Nuevo correo radicado",
                "cuerpo": _texto_radicado(c) + (
                    f" · Delegado a {c.delegado_a_texto()}" if c.tiene_delegacion else " · Sin asignar"
                ),
                "url": _bandeja(c.id),
            })
        urgentes = _alertas_urgentes(_sin_respuesta(entradas))
        aviso(len(urgentes), "alarm",
              f"{len(urgentes)} {_plural(len(urgentes), 'plazo')} vencido{'' if len(urgentes) == 1 else 's'} o por vencer",
              reverse("home:entrada"))
        for a in urgentes[:LIMITE_EVENTOS]:
            if a.color_semaforo == "ROJO":
                eventos.append({
                    "clave": f"plazo:{a.id}:rojo",
                    "titulo": "Plazo vencido o vence hoy",
                    "cuerpo": f"{_texto_radicado(a.comunicacion)} · {a.regla.nombre}",
                    "url": _bandeja(a.comunicacion_id),
                })

    # ---------- Administrador: correos en cuarentena o sospechosos ----------
    if es_admin:
        url_seguridad = reverse("home:seguridad")
        en_cuarentena = list(entradas.filter(seguridad_estado="CUARENTENA").order_by("-fecha"))
        aviso(len(en_cuarentena), "gpp_bad",
              f"{len(en_cuarentena)} {_plural(len(en_cuarentena), 'correo')} en cuarentena por seguridad",
              url_seguridad)
        for c in en_cuarentena[:LIMITE_EVENTOS]:
            eventos.append({
                "clave": f"cuarentena:{c.id}",
                "titulo": "Correo en cuarentena por seguridad",
                "cuerpo": f"{_texto_radicado(c)} · Riesgo {c.seguridad_puntaje}/100",
                "url": f"{url_seguridad}?filtro=cuarentena&id={c.id}",
            })
        sospechosos = entradas.filter(seguridad_nivel="SOSPECHOSO", seguridad_estado="").count()
        aviso(sospechosos, "gpp_maybe",
              f"{sospechosos} {_plural(sospechosos, 'correo sospechoso', 'correos sospechosos')} por revisar",
              f"{url_seguridad}?filtro=sospechosos")

    # ---------- Administrador: radicados sin asignar ----------
    if es_admin:
        sin_asignar = list(sin_delegar(entradas).exclude(radicado__isnull=True).order_by("-fecha"))
        aviso(len(sin_asignar), "person_add",
              f"{len(sin_asignar)} {_plural(len(sin_asignar), 'radicado')} sin asignar",
              f"{reverse('home:bandeja_respuesta')}?filtro=todas")
        for c in sin_asignar[:LIMITE_EVENTOS]:
            eventos.append({
                "clave": f"sin_asignar:{c.id}",
                "titulo": "Radicado sin asignar",
                "cuerpo": _texto_radicado(c),
                "url": _bandeja(c.id),
            })

    # ---------- Transacción: remitidos pendientes de responsable ----------
    if "Transaccion" in grupos and not es_admin:
        remitidos = list(sin_delegar(entradas.filter(remitido_transaccion=True)).order_by("-fecha"))
        aviso(len(remitidos), "move_to_inbox",
              f"{len(remitidos)} {_plural(len(remitidos), 'radicado remitido', 'radicados remitidos')} sin responsable",
              reverse("home:entrada_tran"))
        for c in remitidos[:LIMITE_EVENTOS]:
            eventos.append({
                "clave": f"remitido:{c.id}",
                "titulo": "Radicado remitido a Transacción",
                "cuerpo": _texto_radicado(c),
                "url": reverse("home:entrada_tran"),
            })

    # ---------- Consultor / Administrador: por firmar ----------
    if es_firmante:
        por_firmar = list(consecutivos.filter(estado_flujo="BORRADOR").exclude(usuario=user)
                          .select_related("usuario").order_by("-fecha_actualizacion"))
        aviso(len(por_firmar), "draw",
              f"{len(por_firmar)} {_plural(len(por_firmar), 'consecutivo')} por revisar y firmar",
              mis_consecutivos)
        for c in por_firmar[:LIMITE_EVENTOS]:
            eventos.append({
                # La fecha de actualización hace que una corrección vuelva a avisar.
                "clave": f"firmar:{c.id}:{int(c.fecha_actualizacion.timestamp())}",
                "titulo": "Consecutivo por revisar y firmar",
                "cuerpo": f"{c.consecutivo} · {c.asunto}"[:160],
                "url": mis_consecutivos,
            })

    # ---------- Quien elaboró: observaciones y firmas ----------
    por_corregir = list(consecutivos.filter(usuario=user, estado_flujo="EN_TRAMITE").order_by("-fecha_actualizacion"))
    aviso(len(por_corregir), "rate_review",
          f"{len(por_corregir)} {_plural(len(por_corregir), 'consecutivo')} con observaciones por corregir",
          mis_consecutivos)
    for c in por_corregir[:LIMITE_EVENTOS]:
        eventos.append({
            "clave": f"observaciones:{c.id}:{int(c.fecha_actualizacion.timestamp())}",
            "titulo": "Le dejaron observaciones",
            "cuerpo": f"{c.consecutivo} · {c.asunto}"[:160],
            "url": reverse("home:editar_consecutivo", args=[c.id]),
        })
    firmados = (consecutivos.filter(usuario=user, estado_flujo="AUTORIZADO",
                                    fecha_firma__gte=timezone.now() - timedelta(days=DIAS_RADICADOS_NUEVOS))
                .exclude(firmado_por=user).order_by("-fecha_firma")[:LIMITE_EVENTOS])
    for c in firmados:
        eventos.append({
            "clave": f"firmado:{c.id}",
            "titulo": "Su consecutivo fue firmado",
            "cuerpo": f"{c.consecutivo} · {c.asunto}" + (
                f" · enviado a {c.correo_destinatario}" if c.fecha_envio else ""
            ),
            "url": reverse("home:salida"),
        })

    return avisos, eventos


def avisos_de(user):
    """Avisos para la campana (compatibilidad con el procesador de contexto)."""
    return pendientes_de(user)[0]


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
