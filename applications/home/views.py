import base64
import json
from datetime import datetime, timedelta
import logging
import re
from email.message import EmailMessage

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Max, Prefetch, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from google.auth.exceptions import RefreshError
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from applications.comunicaciones.forms import (
    FiltroDelegacionForm,
    ReglaForm,
    ResponsableForm,
)
from applications.comunicaciones.forms_consecutivo import ConsecutivoForm
from applications.comunicaciones.models import (
    Adjunto,
    Alerta,
    Asignacion,
    Comunicacion,
    ComunicacionObservacion,
    Consecutivo,
    FiltroDelegacion,
    Historial,
    Regla,
    Responsable,
)
from applications.comunicaciones.numeracion import (
    siguiente_consecutivo as siguiente_consecutivo_global,
)
from applications.comunicaciones.pdf_consecutivo import generar_pdf_consecutivo
from applications.comunicaciones.services import (
    ACCIONES_DELEGACION_MANUAL,
    GmailSyncError,
    _enviar_delegacion_gmail,
    _servicio_gmail,
    sincronizar_gmail,
)
from applications.usuarios.decorators import grupo_requerido
from applications.usuarios.models import ruta_firma_de

from . import avisos
from .dashboard import Dashboard
from .services import comunicaciones_cuenta_actual, consecutivos_cuenta_actual

logger = logging.getLogger(__name__)

# ==========================================================
# DASHBOARD
# ==========================================================

@grupo_requerido(
    "Administrador",
    "Transaccion",
    "Operador",
    "Consultor",
)
def dashboard(request):
    user = request.user
    grupos = set(user.groups.values_list("name", flat=True))
    es_admin = user.is_superuser or "Administrador" in grupos

    # Administrador y Transacción: indicadores globales.
    if es_admin or not grupos & {"Consultor", "Operador"}:
        return render(request, "home/dashboard.html", Dashboard.datos())

    contexto = {
        "es_consultor_panel": "Consultor" in grupos,
        "es_operador_panel": "Operador" in grupos,
        "firma_novedades": _firma_novedades(user),
    }
    if contexto["es_consultor_panel"]:
        contexto.update(_panel_consultor())
    if contexto["es_operador_panel"]:
        contexto.update(_panel_operador(user))
    return render(request, "home/dashboard_rol.html", contexto)


def _alertas_por_vencer(comunicaciones):
    """Alertas activas vencidas o en amarillo de las comunicaciones dadas."""
    alertas = (
        Alerta.objects.filter(estado="ACTIVA", comunicacion__in=comunicaciones)
        .select_related("regla", "comunicacion")
        .order_by("fecha_vencimiento")
    )
    return [a for a in alertas if a.color_semaforo in ("ROJO", "AMARILLO")]


def _rango_local(dias=1, desde=None):
    """(inicio, fin) en hora de Colombia, como datetimes con zona horaria.

    Se filtra por rango porque el MySQL del proyecto no tiene cargadas las
    tablas de zonas horarias: los filtros __date / __year / __month sobre
    campos fecha-hora devuelven siempre 0.
    """
    desde = desde or timezone.localdate()
    inicio = timezone.make_aware(datetime.combine(desde, datetime.min.time()))
    return inicio, inicio + timedelta(days=dias)


def _rango_mes_actual():
    hoy = timezone.localdate()
    primero = hoy.replace(day=1)
    siguiente = (primero + timedelta(days=32)).replace(day=1)
    return _rango_local(dias=(siguiente - primero).days, desde=primero)


def _panel_consultor():
    consecutivos = consecutivos_cuenta_actual()
    entradas = comunicaciones_cuenta_actual().filter(tipo="ENTRADA")
    por_vencer = _alertas_por_vencer(entradas.filter(Q(consecutivo__isnull=True) | Q(consecutivo="")))
    return {
        "c_por_firmar": consecutivos.filter(estado_flujo="BORRADOR").count(),
        "c_en_tramite": consecutivos.filter(estado_flujo="EN_TRAMITE").count(),
        "c_firmados_mes": consecutivos.filter(
            estado_flujo="AUTORIZADO",
            fecha_firma__range=_rango_mes_actual(),
        ).count(),
        "c_radicados_hoy": entradas.filter(
            fecha_creacion__gte=_rango_local()[0],
            fecha_creacion__lt=_rango_local()[1],
        ).count(),
        "c_sin_asignar": entradas.filter(responsable__isnull=True).count(),
        "c_alertas": por_vencer[:6],
        "c_alertas_total": len(por_vencer),
        "c_lista_por_firmar": (
            consecutivos.filter(estado_flujo="BORRADOR")
            .select_related("usuario", "comunicacion")
            .order_by("fecha_creacion")[:8]
        ),
        "c_ultimos_radicados": (
            entradas.exclude(radicado__isnull=True)
            .select_related("responsable")
            .order_by("-fecha")[:6]
        ),
    }


def _panel_operador(user):
    hoy = timezone.localdate()
    asignadas = _entradas_visibles(user)
    por_responder = _con_alertas(
        asignadas.filter(Q(consecutivo__isnull=True) | Q(consecutivo=""))
    ).order_by("fecha")
    mios = consecutivos_cuenta_actual().filter(usuario=user)
    return {
        "o_por_responder": por_responder.count(),
        "o_en_borrador": mios.filter(estado_flujo="BORRADOR").count(),
        "o_por_corregir": mios.filter(estado_flujo="EN_TRAMITE").count(),
        "o_enviados_mes": mios.filter(
            fecha_envio__year=hoy.year, fecha_envio__month=hoy.month
        ).count(),
        "o_lista_por_responder": por_responder[:8],
        "o_mis_respuestas": (
            mios.exclude(estado_flujo="AUTORIZADO")
            .select_related("comunicacion")
            .order_by("-fecha_creacion")[:8]
        ),
    }
def es_administrador(user):
    return user.is_authenticated and user.is_superuser

# ==========================================================
# ENTRADAS
# ==========================================================

def _con_alertas(comunicaciones):
    """Carga la alerta más próxima de cada comunicación para la bandeja."""
    return comunicaciones.prefetch_related(
        Prefetch(
            "alertas",
            queryset=Alerta.objects.select_related("regla").order_by(
                "fecha_vencimiento", "regla__prioridad"
            ),
            to_attr="alertas_bandeja",
        )
    )

@login_required
def entrada(request):

    comunicaciones = (
        comunicaciones_cuenta_actual()
        .filter(tipo="ENTRADA")
        .select_related("responsable", "usuario")
        .order_by("-fecha")
    )

    # ======================================================
    # ADMINISTRADOR
    # ======================================================
    # Ve absolutamente todas las entradas.
    if request.user.is_superuser or request.user.groups.filter(
        name="Administrador"
    ).exists():

        pass

    # ======================================================
    # TRANSACCION
    # ======================================================
    elif request.user.groups.filter(name="Transaccion").exists():

        comunicaciones = comunicaciones.filter(
            remitido_transaccion=True
        )

    # ======================================================
    # OPERADOR
    # ======================================================
    elif request.user.groups.filter(name="Operador").exists():
        delegacion_operador = Q(
            responsable__usuario=request.user,
            responsable__activo=True,
        ) | Q(
            asignaciones__responsable__usuario=request.user,
            asignaciones__responsable__activo=True,
            asignaciones__activa=True,
        )

        if request.user.email:
            delegacion_operador |= Q(
                responsable__correo__iexact=request.user.email,
                responsable__activo=True,
            ) | Q(
                asignaciones__responsable__correo__iexact=request.user.email,
                asignaciones__responsable__activo=True,
                asignaciones__activa=True,
            )

        comunicaciones = comunicaciones.filter(
            estado="DELEGADO",
        ).filter(delegacion_operador).distinct()

    # ======================================================
    # CONSULTOR
    # ======================================================
    elif request.user.groups.filter(name="Consultor").exists():

        # El consultor puede consultar las entradas.
        pass

    # ======================================================
    # CUALQUIER OTRO USUARIO
    # ======================================================
    else:

        comunicaciones = comunicaciones.none()

    comunicaciones = _con_alertas(comunicaciones)

    responsables = (
        Responsable.objects
        .filter(activo=True)
        .order_by("nombre")
    )

    return render(
        request,
        "home/entrada.html",
        {
            "comunicaciones": comunicaciones,
            "responsables": responsables,
            "firma_novedades": _firma_novedades(request.user),
        },
    )

# ==========================================================
# SALIDAS
# ==========================================================

@login_required
def salida(request):
    """Salidas oficiales: consecutivos generados desde cero o como respuesta.

    Los correos de "Enviados" de Gmail (avisos de delegación, pruebas, etc.)
    no son salidas oficiales y ya no se muestran aquí.
    """
    es_autorizador = es_usuario_autorizador(request.user)
    consecutivos = consecutivos_cuenta_actual()
    if not es_autorizador:
        # Cada usuario solamente ve los consecutivos que elaboró.
        consecutivos = consecutivos.filter(usuario=request.user)

    consecutivos = (
        consecutivos
        .select_related("usuario", "comunicacion", "firmado_por")
        .order_by("-fecha_creacion", "-id")
    )

    return render(
        request,
        "home/salida.html",
        {
            "consecutivos": consecutivos,
            "es_autorizador": es_autorizador,
        },
    )


# ==========================================================
# SINCRONIZAR GMAIL
# ==========================================================

@login_required
def sincronizar_correo(request):

    if request.method != "POST":
        return redirect("home:dashboard")

    try:
        creados, actualizados = sincronizar_gmail()

    except GmailSyncError as error:

        messages.error(
            request,
            str(error),
        )

    except RefreshError:

        # Safety net for refresh failures raised by the Google client outside
        # the Gmail service wrapper.
        messages.error(
            request,
            (
                "La autorizacion de Gmail vencio o fue revocada. "
                "Ejecute `python manage.py autorizar_gmail` y vuelva "
                "a intentar la sincronizacion."
            ),
        )

    else:

        messages.success(
            request,
            (
                f"Sincronización terminada: "
                f"{creados} nuevos y "
                f"{actualizados} actualizados."
            ),
        )

    return redirect(
        request.POST.get("next") or "home:dashboard"
    )


# ==========================================================
# REMITIR A TRANSACCIÓN
# ==========================================================

def _remitir_a_transaccion(ids, usuario):
    """Marca entradas como remitidas a Transacción y deja registro en el historial."""
    ids = [int(i) for i in ids if str(i).isdigit()]
    comunicaciones = list(
        Comunicacion.objects.filter(id__in=ids, tipo="ENTRADA", remitido_transaccion=False)
    )
    ahora = timezone.now()
    with transaction.atomic():
        for comunicacion in comunicaciones:
            comunicacion.remitido_transaccion = True
            comunicacion.fecha_remision = ahora
            comunicacion.save(update_fields=["remitido_transaccion", "fecha_remision", "fecha_actualizacion"])
            Historial.objects.create(
                comunicacion=comunicacion,
                usuario=usuario,
                accion="Remitido a Transaccion",
                descripcion=f"Remitido por {usuario.get_full_name().strip() or usuario.username}",
            )
    return len(comunicaciones)


@require_POST
@grupo_requerido("Administrador")
def remitir_a_transaccion(request):
    cantidad = _remitir_a_transaccion(request.POST.getlist("remitidos"), request.user)
    return JsonResponse(
        {
            "ok": True,
            "mensaje": f"Se remitieron {cantidad} comunicaciones a Transacción.",
        }
    )


# ==========================================================
# ASIGNAR RESPONSABLES
# ==========================================================

@login_required
@grupo_requerido("Transaccion")
def asignar_responsables(request):

    if request.method != "POST":
        return JsonResponse(
            {
                "ok": False,
                "mensaje": "Método no permitido.",
            },
            status=405,
        )

    asignaciones = request.POST.getlist("asignaciones")

    procesados = []
    asignaciones_creadas = 0
    asignaciones_existentes = 0

    for valor in asignaciones:
        if ":" not in valor:
            continue

        comunicacion_id_raw, responsable_id_raw = (
            valor.split(":", 1)
        )
        try:
            comunicacion_id = int(comunicacion_id_raw)
            responsable_id = int(responsable_id_raw)

        except (TypeError, ValueError):
            continue

        comunicacion = get_object_or_404(
            Comunicacion,
            pk=comunicacion_id,
        )

        responsable = get_object_or_404(
            Responsable,
            pk=responsable_id,
        )

        # ==================================================
        # CREAR ASIGNACIÓN
        # ==================================================

        asignacion, creada = Asignacion.objects.get_or_create(
            comunicacion=comunicacion,
            responsable=responsable,
            activa=True,
            defaults={
                "usuario_asignador": request.user,
            },
        )

        if creada:
            asignaciones_creadas += 1
        else:
            asignaciones_existentes += 1

        # ==================================================
        # RESPONSABLE PRINCIPAL
        # ==================================================

        if not comunicacion.responsable_id:
            comunicacion.responsable = responsable

        comunicacion.estado = "DELEGADO"

        comunicacion.save(
            update_fields=[
                "responsable",
                "estado",
            ]
        )

        # ==================================================
        # ENVIAR CORREO DE DELEGACIÓN
        # ==================================================

        if creada:
            try:
                servicio_gmail = _servicio_gmail()

                enviado = _enviar_delegacion_gmail(
                    servicio_gmail,
                    comunicacion,
                    responsable,
                )

                if not enviado:
                    logger.info("Correo de delegación no enviado (ya notificado o sin correo): %s", responsable.correo)

            except Exception:
                logger.exception("Error enviando correo de delegación a %s", responsable.correo)
        # ==================================================
        # HISTORIAL
        # ==================================================

        Historial.objects.create(
            comunicacion=comunicacion,
            usuario=request.user,
            accion="Delegado a responsable",
            descripcion=(
                f"Delegado a {responsable.nombre}"
            ),
        )

        procesados.append(comunicacion.id)

    return JsonResponse(
        {
            "ok": True,
            "mensaje": (
                f"Se procesaron "
                f"{len(procesados)} asignaciones."
            ),
            "asignaciones_creadas": asignaciones_creadas,
            "asignaciones_existentes": asignaciones_existentes,
        }
    )

# ==========================================================
# REPORTES
# ==========================================================

@login_required
def reportes(request):

    return render(
        request,
        "home/reportes.html",
    )


# ==========================================================
# REGLAS
# ==========================================================

@grupo_requerido("Administrador")
def reglas(request):

    reglas = (
        Regla.objects
        .select_related("responsable")
        .order_by("palabra")
    )

    return render(
        request,
        "home/reglas.html",
        {
            "reglas": reglas,
        },
    )


@grupo_requerido("Administrador")
def filtros_delegacion(request):
    form = FiltroDelegacionForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Filtro guardado correctamente.")
        return redirect("home:filtros_delegacion")

    filtros = FiltroDelegacion.objects.order_by("palabra")
    return render(
        request,
        "home/filtros_delegacion.html",
        {"form": form, "filtros": filtros},
    )


@grupo_requerido("Administrador")
@require_POST
def cambiar_estado_filtro_delegacion(request, filtro_id):
    filtro = get_object_or_404(FiltroDelegacion, pk=filtro_id)
    filtro.activo = not filtro.activo
    filtro.save(update_fields=["activo"])
    return redirect("home:filtros_delegacion")


@grupo_requerido("Administrador")
@require_POST
def eliminar_filtro_delegacion(request, filtro_id):
    filtro = get_object_or_404(FiltroDelegacion, pk=filtro_id)
    filtro.delete()
    messages.success(request, "Filtro eliminado.")
    return redirect("home:filtros_delegacion")


# ==========================================================
# EDITAR / CREAR REGLA
# ==========================================================

@grupo_requerido("Administrador")
def editar_regla(request, regla_id=None):

    regla = (
        get_object_or_404(Regla, pk=regla_id)
        if regla_id
        else None
    )

    form = ReglaForm(
        request.POST or None,
        instance=regla
    )

    if request.method == "POST" and form.is_valid():

        regla_guardada = form.save()

        messages.success(
            request,
            "Regla guardada correctamente."
        )

        return redirect("home:reglas")

    return render(
        request,
        "home/formulario.html",
        {
            "form": form,
            "titulo": "Regla de delegación",
        }
    )
# ==========================================================
# EDITAR / CREAR RESPONSABLE
# ==========================================================

@grupo_requerido("Administrador")
def editar_responsable(
    request,
    responsable_id=None,
):

    responsable = (
        get_object_or_404(
            Responsable,
            pk=responsable_id,
        )
        if responsable_id
        else None
    )

    form = ResponsableForm(
        request.POST or None,
        instance=responsable,
    )

    if request.method == "POST" and form.is_valid():

        responsable_guardado = form.save()

        messages.success(
            request,
            (
                f"Responsable "
                f"{responsable_guardado.nombre} "
                "guardado correctamente."
            ),
        )

        return redirect(
            "home:reglas"
        )

    return render(
        request,
        "home/formulario.html",
        {
            "form": form,
            "titulo": "Responsable",
        },
    )


# ==========================================================
# REMITIR COMUNICACIONES A TRANSACCIÓN
# ==========================================================

@require_POST
@grupo_requerido("Administrador")
def remitir_transaccion(request):
    """Botón "Remitir a Transacción" de Entradas."""
    cantidad = _remitir_a_transaccion(request.POST.getlist("ids[]"), request.user)
    return JsonResponse(
        {
            "ok": True,
            "cantidad": cantidad,
        }
    )


# ==========================================================
# ENTRADA DE TRANSACCIÓN
# ==========================================================

@login_required
@grupo_requerido("Transaccion")
def entrada_tran(request):

    comunicaciones = (
        comunicaciones_cuenta_actual()
        .filter(
            tipo="ENTRADA",
            remitido_transaccion=True,
        )
        .select_related("responsable")
        .prefetch_related(
            "asignaciones__responsable"
        )
        .order_by("-fecha")
    )
    comunicaciones = _con_alertas(comunicaciones)

    responsables = (
        Responsable.objects
        .filter(activo=True)
        .order_by("nombre")
    )

    return render(
        request,
        "home/entrada_tran.html",
        {
            "comunicaciones": comunicaciones,
            "responsables": responsables,
        },
    )


# ==========================================================
# NUEVO CONSECUTIVO
# ==========================================================

# ==========================================================
# PERMISOS DE FIRMA
# ==========================================================

def es_usuario_autorizador(user):
    """Determina si un usuario tiene permisos de Consultor o Administrador para autorizar y firmar."""
    if not user or not user.is_authenticated:
        return False
    return (
        user.is_superuser
        or user.groups.filter(name__in=["Consultor", "Administrador"]).exists()
    )


def extraer_datos_consecutivo(consecutivo):
    """Extrae metadatos estructurados y contenido almacenados en el campo observaciones de Consecutivo."""
    texto = consecutivo.observaciones or ""
    datos = {
        "cargo_destinatario": "",
        "entidad_destinatario": "",
        "referencia": consecutivo.caso_aranda or "",
        "copia": "",
        "prioridad": "NORMAL",
        "lugar_fecha": "Bogotá, D. C.",
        "nombre_firmante": "",
        "cargo_firmante": "",
        "entidad_firmante": "",
        "mensaje": "",
    }

    if "Mensaje:\n" in texto:
        encabezado, _, cuerpo = texto.partition("Mensaje:\n")
        datos["mensaje"] = cuerpo.strip()
    elif "Mensaje:" in texto:
        encabezado, _, cuerpo = texto.partition("Mensaje:")
        datos["mensaje"] = cuerpo.strip()
    else:
        encabezado = texto
        datos["mensaje"] = texto.strip() or consecutivo.asunto

    for linea in encabezado.splitlines():
        linea = linea.strip()
        if linea.startswith("Cargo destinatario:"):
            datos["cargo_destinatario"] = linea.partition(":")[2].strip()
        elif linea.startswith("Entidad destinatario:"):
            datos["entidad_destinatario"] = linea.partition(":")[2].strip()
        elif linea.startswith("Referencia:"):
            datos["referencia"] = linea.partition(":")[2].strip()
        elif linea.startswith("Copia:"):
            datos["copia"] = linea.partition(":")[2].strip()
        elif linea.startswith("Prioridad:"):
            datos["prioridad"] = linea.partition(":")[2].strip()
        elif linea.startswith("Lugar de expedición:"):
            datos["lugar_fecha"] = linea.partition(":")[2].strip()
        elif linea.startswith("Firmante:"):
            datos["nombre_firmante"] = linea.partition(":")[2].strip()
        elif linea.startswith("Cargo firmante:"):
            datos["cargo_firmante"] = linea.partition(":")[2].strip()
        elif linea.startswith("Entidad o correo firmante:"):
            datos["entidad_firmante"] = linea.partition(":")[2].strip()

    return datos


def subir_consecutivo_a_drive(consecutivo):
    """Sube el PDF ya generado del consecutivo a la carpeta de Drive."""
    drive_url = None
    drive_id = None
    try:
        from applications.comunicaciones.drive_service import subir_pdf_a_drive
        if consecutivo.documento and hasattr(consecutivo.documento, "path"):
            resultado_drive = subir_pdf_a_drive(
                consecutivo.documento.path,
                tipo="SALIDA",
            )
            if resultado_drive:
                drive_url = resultado_drive.get("webViewLink")
                drive_id = resultado_drive.get("id")
                if drive_url:
                    consecutivo.ubicacion = drive_url[:300]
                    consecutivo.save(update_fields=["ubicacion"])
                if consecutivo.comunicacion and drive_url and drive_id:
                    consecutivo.comunicacion.drive_url = drive_url
                    consecutivo.comunicacion.drive_file_id = drive_id
                    consecutivo.comunicacion.drive_fecha_subida = timezone.now()
                    consecutivo.comunicacion.save(
                        update_fields=["drive_url", "drive_file_id", "drive_fecha_subida"]
                    )
    except Exception as drive_err:
        logger.warning("No fue posible subir el consecutivo %s a Drive: %s", consecutivo.consecutivo, drive_err)

    return drive_url


def guardar_pdf_y_subir_drive(consecutivo, datos_documento, usuario_firmante=None):
    """Genera el PDF oficial firmado del consecutivo y lo sube a Google Drive."""
    generar_pdf_consecutivo(consecutivo, datos_documento)
    return subir_consecutivo_a_drive(consecutivo)

# ==========================================================
# CONSULTA DE CONSECUTIVOS DEL USUARIO
# ==========================================================

@login_required
def consulta_consecutivos(request):
    es_consultor = request.user.groups.filter(name="Consultor").exists()
    es_administrador = request.user.is_superuser or request.user.groups.filter(name="Administrador").exists()
    es_autorizador = es_usuario_autorizador(request.user)

    consecutivos = (
        consecutivos_cuenta_actual()
        if es_autorizador
        else consecutivos_cuenta_actual().filter(usuario=request.user)
    )
    consecutivos = (
        consecutivos
        .select_related("usuario", "comunicacion")
        .prefetch_related(
            Prefetch(
                "observaciones_registro",
                queryset=ComunicacionObservacion.objects.select_related("usuario"),
                to_attr="observaciones_asociadas",
            )
        )
        .order_by("-fecha_creacion", "-id")
    )

    return render(
        request,
        "home/consulta_consecutivos.html",
        {
            "consecutivos": consecutivos,
            "usuario_actual": request.user,
            "es_consultor": es_consultor,
            "es_administrador": es_administrador,
            "es_autorizador": es_autorizador,
        },
    )





@login_required
def editar_consecutivo(request, consecutivo_id):
    """Permite al Operador (o Consultor/Admin) modificar un consecutivo según las observaciones."""
    consecutivo = get_object_or_404(
        Consecutivo.objects.select_related("usuario", "comunicacion"),
        pk=consecutivo_id,
    )

    es_autorizador = es_usuario_autorizador(request.user)

    # Permiso: creador del consecutivo (Operador) o Consultor/Administrador
    if consecutivo.usuario != request.user and not es_autorizador:
        raise PermissionDenied("No tiene permisos para modificar este consecutivo.")

    # Si ya fue autorizado y firmado, no admite modificaciones
    if consecutivo.estado_flujo == "AUTORIZADO":
        messages.warning(
            request,
            f"El consecutivo {consecutivo.consecutivo} ya fue autorizado y firmado; no admite modificaciones.",
        )
        return redirect("home:consulta_consecutivos")

    observaciones_lista = (
        consecutivo.observaciones_registro
        .select_related("usuario")
        .order_by("-fecha_creacion")
    )

    if request.method == "GET":
        datos = extraer_datos_consecutivo(consecutivo)
        return render(
            request,
            "home/consecutivo_editar.html",
            {
                "consecutivo": consecutivo,
                "datos": datos,
                "observaciones_lista": observaciones_lista,
                "es_autorizador": es_autorizador,
                "elaboro": (
                    consecutivo.funcionario_responsable
                    or (consecutivo.usuario.get_full_name().strip() if consecutivo.usuario else "")
                    or (consecutivo.usuario.username if consecutivo.usuario else "")
                ),
            },
        )

    # POST: Procesar modificaciones
    dirigido_a = request.POST.get("dirigido_a", "").strip()
    asunto = request.POST.get("asunto", "").strip()
    mensaje = request.POST.get("mensaje", "").strip()
    cargo_destinatario = request.POST.get("cargo_destinatario", "").strip()
    entidad_destinatario = request.POST.get("entidad_destinatario", "").strip()
    referencia = request.POST.get("referencia", "").strip()
    copia = request.POST.get("copia", "").strip()
    prioridad = request.POST.get("prioridad", "NORMAL").strip()
    lugar_fecha = request.POST.get("lugar_fecha", "").strip() or "Bogotá, D. C."
    nombre_firmante = request.POST.get("nombre_firmante", "").strip()
    cargo_firmante = request.POST.get("cargo_firmante", "").strip()
    entidad_firmante = request.POST.get("entidad_firmante", "").strip()
    comentario_ajuste = request.POST.get("comentario_ajuste", "").strip()
    correo_destinatario = request.POST.get("correo_destinatario", "").strip()
    enviar_correo = request.POST.get("enviar_correo") == "SI"
    if correo_destinatario:
        try:
            validate_email(correo_destinatario)
        except ValidationError:
            messages.error(request, f"El correo del destinatario no es válido: {correo_destinatario}")
            return redirect("home:editar_consecutivo", consecutivo_id=consecutivo.id)
    if enviar_correo and not correo_destinatario:
        messages.error(request, "Para enviar por correo indique el correo del destinatario.")
        return redirect("home:editar_consecutivo", consecutivo_id=consecutivo.id)

    if not dirigido_a or not asunto or not mensaje:
        messages.error(request, "Dirigido a, asunto y contenido son obligatorios.")
        datos = {
            "dirigido_a": dirigido_a,
            "cargo_destinatario": cargo_destinatario,
            "entidad_destinatario": entidad_destinatario,
            "asunto": asunto,
            "referencia": referencia,
            "copia": copia,
            "prioridad": prioridad,
            "lugar_fecha": lugar_fecha,
            "nombre_firmante": nombre_firmante,
            "cargo_firmante": cargo_firmante,
            "entidad_firmante": entidad_firmante,
            "mensaje": mensaje,
        }
        return render(
            request,
            "home/consecutivo_editar.html",
            {
                "consecutivo": consecutivo,
                "datos": datos,
                "observaciones_lista": observaciones_lista,
                "es_autorizador": es_autorizador,
                "elaboro": consecutivo.funcionario_responsable,
            },
        )

    try:
        firma_x = min(1, max(0, float(request.POST.get("firma_x", consecutivo.firma_x or 0.5))))
        firma_y = min(1, max(0, float(request.POST.get("firma_y", consecutivo.firma_y or 0.5))))
    except (TypeError, ValueError):
        firma_x = consecutivo.firma_x or 0.5
        firma_y = consecutivo.firma_y or 0.5

    nuevas_observaciones = "\n".join(
        parte
        for parte in (
            f"Cargo destinatario: {cargo_destinatario}",
            f"Entidad destinatario: {entidad_destinatario}",
            f"Referencia: {referencia}",
            f"Copia: {copia}",
            f"Prioridad: {prioridad}",
            f"Lugar de expedición: {lugar_fecha}",
            f"Firmante: {nombre_firmante}",
            f"Cargo firmante: {cargo_firmante}",
            f"Entidad o correo firmante: {entidad_firmante}",
            "",
            "Mensaje:",
            mensaje,
        )
        if parte is not None
    )

    with transaction.atomic():
        consecutivo.dirigido_a = dirigido_a
        consecutivo.asunto = asunto
        consecutivo.caso_aranda = referencia
        consecutivo.observaciones = nuevas_observaciones
        consecutivo.firma_x = firma_x
        consecutivo.firma_y = firma_y
        consecutivo.correo_destinatario = correo_destinatario
        consecutivo.enviar_correo = enviar_correo
        venia_con_observaciones = consecutivo.estado_flujo == "EN_TRAMITE"
        consecutivo.estado_flujo = "BORRADOR"
        consecutivo.save(update_fields=[
            "dirigido_a", "asunto", "caso_aranda", "observaciones",
            "firma_x", "firma_y", "estado_flujo", "correo_destinatario",
            "enviar_correo", "fecha_actualizacion",
        ])

        if comentario_ajuste:
            ComunicacionObservacion.objects.create(
                comunicacion=consecutivo.comunicacion,
                consecutivo=consecutivo,
                usuario=request.user,
                texto=f"[Ajustes realizados por Operador]: {comentario_ajuste}",
            )

        if consecutivo.comunicacion:
            Historial.objects.create(
                comunicacion=consecutivo.comunicacion,
                usuario=request.user,
                accion="Consecutivo modificado según observaciones",
                descripcion=(
                    f"El usuario {request.user.get_full_name() or request.user.username} "
                    f"modificó el consecutivo {consecutivo.consecutivo} atendiendo las observaciones recibidas."
                ),
            )

    if venia_con_observaciones:
        avisos.avisar_corregido(consecutivo, request.user)

    messages.success(
        request,
        f"Consecutivo {consecutivo.consecutivo} modificado correctamente según observaciones. "
        "Ha quedado en estado Borrador listo para revisión y firma del Consultor o Administrador.",
    )
    return redirect("home:consulta_consecutivos")


@login_required
@require_POST
def crear_observaciones_consecutivo(request, consecutivo_id):
    """Crea una o varias observaciones desde la consulta del consecutivo."""
    if not es_usuario_autorizador(request.user):
        raise PermissionDenied("Solo el Consultor o el Administrador pueden registrar observaciones.")
    filtro = {"pk": consecutivo_id}
    consecutivo = get_object_or_404(Consecutivo, **filtro)

    if consecutivo.estado_flujo == "AUTORIZADO":
        messages.error(request, "El consecutivo ya fue firmado; no admite nuevas observaciones.")
        return redirect("home:consulta_consecutivos")

    textos = [
        texto.strip()
        for texto in request.POST.getlist("observaciones")
        if texto.strip()
    ]
    if not textos:
        messages.error(request, "Debe registrar al menos una observación.")
        return redirect("home:consulta_consecutivos")

    with transaction.atomic():
        ComunicacionObservacion.objects.bulk_create([
            ComunicacionObservacion(
                comunicacion=consecutivo.comunicacion,
                consecutivo=consecutivo,
                usuario=request.user,
                texto=texto,
            )
            for texto in textos
        ])
        consecutivo.estado_flujo = "EN_TRAMITE"
        consecutivo.save(update_fields=["estado_flujo", "fecha_actualizacion"])

    avisos.avisar_observaciones(consecutivo, request.user, textos)

    cantidad = len(textos)
    messages.success(
        request,
        f"Se asociaron {cantidad} observación(es) al consecutivo {consecutivo.consecutivo}.",
    )
    return redirect("home:consulta_consecutivos")


@login_required
@require_POST
def cerrar_observaciones_consecutivo(request, consecutivo_id):
    if not es_usuario_autorizador(request.user):
        raise PermissionDenied("Solo el Consultor o el Administrador pueden cerrar observaciones.")
    consecutivo = get_object_or_404(Consecutivo, pk=consecutivo_id)
    cerradas = consecutivo.observaciones_registro.filter(estado="ABIERTA").update(
        estado="CERRADA", cerrada_por=request.user, fecha_cierre=timezone.now(),
    )
    if cerradas:
        consecutivo.estado_flujo = "BORRADOR"
        consecutivo.save(update_fields=["estado_flujo", "fecha_actualizacion"])
        messages.success(request, "Observaciones cerradas. El borrador está listo para firma y autorización.")
    return redirect("home:consulta_consecutivos")


@login_required
@require_POST
def firmar_consecutivo(request, consecutivo_id):
    if not es_usuario_autorizador(request.user):
        raise PermissionDenied("Solo el Consultor o el Administrador pueden firmar y autorizar consecutivos.")

    if not ruta_firma_de(request.user):
        messages.error(
            request,
            "Antes de firmar debe cargar la imagen de su firma en \"Mi firma\".",
        )
        return redirect(f"{reverse('mi_firma')}?next={reverse('home:consulta_consecutivos')}")

    with transaction.atomic():
        consecutivo = get_object_or_404(
            Consecutivo.objects.select_for_update(), pk=consecutivo_id,
        )
        if consecutivo.estado_flujo == "AUTORIZADO":
            messages.info(request, "El consecutivo ya fue autorizado.")
            return redirect("home:consulta_consecutivos")

        # Cierra las observaciones abiertas al autorizar
        consecutivo.observaciones_registro.filter(estado="ABIERTA").update(
            estado="CERRADA",
            cerrada_por=request.user,
            fecha_cierre=timezone.now(),
        )

        consecutivo.estado_flujo = "AUTORIZADO"
        consecutivo.firmado_por = request.user
        consecutivo.fecha_firma = timezone.now()
        consecutivo.save(update_fields=["estado_flujo", "firmado_por", "fecha_firma", "fecha_actualizacion"])

        datos = extraer_datos_consecutivo(consecutivo)
        es_admin_grupo = request.user.is_superuser or request.user.groups.filter(name="Administrador").exists()
        rol_nombre = "Administrador" if es_admin_grupo else "Consultor"

        nombre_firmante = (
            datos.get("nombre_firmante")
            or request.user.get_full_name().strip()
            or request.user.username
        )
        cargo_firmante = datos.get("cargo_firmante") or rol_nombre

        datos_documento = {
            "fecha": (consecutivo.fecha or timezone.localdate()).strftime("%d de %B de %Y"),
            "lugar_fecha": datos.get("lugar_fecha") or "Bogotá, D. C.",
            "dirigido_a": consecutivo.dirigido_a,
            "cargo_destinatario": datos.get("cargo_destinatario", ""),
            "entidad_destinatario": datos.get("entidad_destinatario", ""),
            "asunto": consecutivo.asunto,
            "mensaje": datos.get("mensaje") or consecutivo.asunto,
            "nombre_firmante": nombre_firmante,
            "cargo_firmante": cargo_firmante,
            "entidad_firmante": datos.get("entidad_firmante", ""),
        }

        # Genera el PDF oficial y lo sube a Google Drive
        drive_url = guardar_pdf_y_subir_drive(consecutivo, datos_documento, request.user)

        if consecutivo.comunicacion:
            Historial.objects.create(
                comunicacion=consecutivo.comunicacion,
                usuario=request.user,
                accion="Consecutivo autorizado y firmado",
                descripcion=(
                    f"El {rol_nombre} {request.user.get_full_name() or request.user.username} "
                    f"firmó y autorizó el consecutivo {consecutivo.consecutivo}."
                    + (f" Documento guardado en Google Drive." if drive_url else "")
                ),
            )

    es_admin_grupo = request.user.is_superuser or request.user.groups.filter(name="Administrador").exists()
    rol_nombre = "Administrador" if es_admin_grupo else "Consultor"
    if drive_url:
        messages.success(
            request,
            f"El {rol_nombre} firmó y autorizó {consecutivo.consecutivo}. Documento PDF generado y guardado en Google Drive exitosamente.",
        )
    else:
        messages.success(
            request,
            f"El {rol_nombre} firmó y autorizó {consecutivo.consecutivo}. Documento PDF generado correctamente.",
        )
    envio = None
    if consecutivo.enviar_correo and not consecutivo.fecha_envio:
        consecutivo.refresh_from_db()
        envio = enviar_consecutivo_por_correo(consecutivo, request.user)
        _informar_envio(request, consecutivo, envio)
    avisos.avisar_firmado(consecutivo, request.user, envio)
    return redirect("home:consulta_consecutivos")


@login_required
def ver_documento_consecutivo(request, consecutivo_id):
    filtro = {"pk": consecutivo_id}
    if not es_usuario_autorizador(request.user):
        filtro["usuario"] = request.user
    consecutivo = get_object_or_404(Consecutivo, **filtro)
    if not consecutivo.documento:
        raise Http404("Este consecutivo aún no tiene un documento generado.")
    return FileResponse(
        consecutivo.documento.open("rb"),
        content_type="application/pdf",
        as_attachment=False,
        filename=f"{consecutivo.consecutivo}.pdf",
    )


# ==========================================================
# CONSULTA DE CONSECUTIVOS - ADMINISTRADOR
# ==========================================================

@login_required
def consecutivos_admin(request):

    es_administrador = (
        request.user.is_superuser
        or request.user.groups.filter(
            name="Administrador"
        ).exists()
    )

    if not es_administrador:
        raise PermissionDenied(
            "No tiene permisos para consultar todos los consecutivos."
        )

    consecutivos = (
        consecutivos_cuenta_actual()
        .select_related("usuario")
        .order_by("-fecha_creacion", "-id")
    )

    return render(
        request,
        "home/consecutivos_admin.html",
        {
            "consecutivos": consecutivos,
            "usuario_actual": request.user,
        },
    )

# ==========================================================
# CONSOLIDADO DE RADICADOS
# ==========================================================

@login_required
def consolidado_radicados(request):

    radicados = (
        comunicaciones_cuenta_actual()
        .filter(
            tipo="ENTRADA",
            radicado__isnull=False
        )
        .select_related("responsable")
        .order_by("-fecha")
    )

    total_radicados = radicados.count()

    total_delegados = radicados.filter(
        estado="DELEGADO"
    ).count()

    total_nuevos = radicados.filter(
        estado="NUEVO"
    ).count()

    total_en_proceso = radicados.filter(
        estado="EN_PROCESO"
    ).count()

    return render(
        request,
        "home/consolidado_radicados.html",
        {
            "radicados": radicados,
            "total_radicados": total_radicados,
            "total_delegados": total_delegados,
            "total_nuevos": total_nuevos,
            "total_en_proceso": total_en_proceso,
        }
    )    

# ==========================================================
# EXPORTAR RADICADOS A EXCEL
# ==========================================================

@login_required
def exportar_radicados_excel(request):

    radicados = (
        comunicaciones_cuenta_actual()
        .filter(
            tipo="ENTRADA",
            radicado__isnull=False
        )
        .select_related("responsable")
        .order_by("-fecha")
    )

    wb = Workbook()

    ws = wb.active

    ws.title = "Radicados"

    encabezados = [
        "Radicado",
        "Fecha",
        "Remitente",
        "Destinatarios",
        "Asunto",
        "Referencia",
        "Responsable",
        "Estado",
        "Prioridad",
        "Remitido Transacción",
        "Fecha Remisión",
    ]

    ws.append(encabezados)

    for celda in ws[1]:

        celda.font = Font(
            bold=True,
            color="FFFFFF"
        )

        celda.fill = PatternFill(
            "solid",
            fgColor="1F4E78"
        )

        celda.alignment = Alignment(
            horizontal="center",
            vertical="center"
        )

    for c in radicados:

        ws.append([
            c.radicado or "",
            c.fecha.strftime("%d/%m/%Y %H:%M")
            if c.fecha else "",
            c.remitente or "",
            c.destinatarios or "",
            c.asunto or "",
            c.referencia or "",
            c.responsable.nombre
            if c.responsable else "Sin asignar",
            c.get_estado_display(),
            c.get_prioridad_display(),
            "SI" if c.remitido_transaccion else "NO",
            c.fecha_remision.strftime("%d/%m/%Y %H:%M")
            if c.fecha_remision else "",
        ])

    # Ajustar columnas

    anchos = [
        22,
        20,
        35,
        35,
        55,
        25,
        30,
        20,
        15,
        22,
        22,
    ]

    for numero, ancho in enumerate(
        anchos,
        start=1
    ):

        ws.column_dimensions[
            get_column_letter(numero)
        ].width = ancho

    ws.freeze_panes = "A2"

    response = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )

    response["Content-Disposition"] = (
        'attachment; filename="radicados.xlsx"'
    )

    wb.save(response)

    return response    

# ==========================================================
# EXPORTAR CONSECUTIVOS A EXCEL
# ==========================================================

@login_required
def exportar_consecutivos_excel(request):

    consecutivos = (
        consecutivos_cuenta_actual()
        .select_related("usuario")
        .order_by("id")
    )

    wb = Workbook()

    ws = wb.active

    ws.title = "Consecutivos"

    encabezados = [
        "Consecutivo",
        "Fecha",
        "Dirigido a",
        "Asunto",
        "Funcionario Responsable",
        "Caso Aranda",
        "Observaciones",
        "Fecha Envío",
        "Tipo Archivo / TRD",
        "Ubicación",
        "Archivado",
        "Usuario",
        "Fecha Creación",
    ]

    ws.append(encabezados)

    for celda in ws[1]:

        celda.font = Font(
            bold=True,
            color="FFFFFF"
        )

        celda.fill = PatternFill(
            "solid",
            fgColor="548235"
        )

        celda.alignment = Alignment(
            horizontal="center",
            vertical="center"
        )

    for c in consecutivos:

        ws.append([
            c.consecutivo,
            c.fecha.strftime("%d/%m/%Y")
            if c.fecha else "",
            c.dirigido_a or "",
            c.asunto or "",
            c.funcionario_responsable or "",
            c.caso_aranda or "",
            c.observaciones or "",
            c.fecha_envio.strftime("%d/%m/%Y")
            if c.fecha_envio else "",
            c.tipo_archivo or "",
            c.ubicacion or "",
            c.archivado or "",
            c.usuario.username
            if c.usuario else "Sin usuario",
            c.fecha_creacion.strftime(
                "%d/%m/%Y %H:%M"
            )
            if c.fecha_creacion else "",
        ])

    anchos = [
        22,
        15,
        35,
        55,
        30,
        25,
        45,
        18,
        25,
        40,
        12,
        20,
        22,
    ]

    for numero, ancho in enumerate(
        anchos,
        start=1
    ):

        ws.column_dimensions[
            get_column_letter(numero)
        ].width = ancho

    ws.freeze_panes = "A2"

    response = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )

    response["Content-Disposition"] = (
        'attachment; filename="consecutivos.xlsx"'
    )

    wb.save(response)

    return response


# ==========================================================
# TABLERO DE CONTROL - CONSULTOR---13-08-2026
# ==========================================================

@login_required
@grupo_requerido("Consultor")
def tablero_control(request):



    # ------------------------------------------------------
    # COMUNICACIONES
    # ------------------------------------------------------

    total_comunicaciones = comunicaciones_cuenta_actual().filter(tipo="ENTRADA").count()

    total_radicados = comunicaciones_cuenta_actual().filter(tipo="ENTRADA").exclude(
        radicado__isnull=True
    ).exclude(
        radicado=""
    ).count()

    total_sin_radicado = (
        total_comunicaciones - total_radicados
    )

    # ------------------------------------------------------
    # DELEGACIONES
    # ------------------------------------------------------

    total_delegadas = comunicaciones_cuenta_actual().filter(tipo="ENTRADA").filter(
        estado="DELEGADO"
    ).count()

    asignaciones_activas = Asignacion.objects.filter(
        activa=True,
        comunicacion__in=comunicaciones_cuenta_actual().filter(tipo="ENTRADA"),
    ).count()

    responsables_activos = Responsable.objects.count()

    # ------------------------------------------------------
    # PENDIENTES
    # ------------------------------------------------------

    total_pendientes = comunicaciones_cuenta_actual().filter(tipo="ENTRADA").filter(
        estado__in=["NUEVO", "PENDIENTE"]
    ).count()

    # ------------------------------------------------------
    # CONSECUTIVOS
    # ------------------------------------------------------

    # Consecutivos = salidas oficiales (respuestas y generados desde cero).
    total_consecutivos = consecutivos_cuenta_actual().count()

    total_archivados = consecutivos_cuenta_actual().filter(
        archivado="SI"
    ).count()

    total_pendientes_archivo = (
        total_consecutivos - total_archivados
    )

    # ------------------------------------------------------
    # PORCENTAJE DE RADICACIÓN
    # ------------------------------------------------------

    if total_comunicaciones:
        porcentaje_radicacion = round(
            (total_radicados / total_comunicaciones) * 100,
            1
        )
    else:
        porcentaje_radicacion = 0

    # ------------------------------------------------------
    # ESTADOS
    # ------------------------------------------------------

    estados_query = (
        comunicaciones_cuenta_actual()
        .values("estado")
        .annotate(cantidad=Count("id"))
        .order_by("-cantidad")
    )

    estado_comunicaciones = [
        {
            "estado": item["estado"] or "Sin estado",
            "cantidad": item["cantidad"],
        }
        for item in estados_query
    ]

    # ------------------------------------------------------
    # CONTEXTO
    # ------------------------------------------------------

    contexto = {
        "total_comunicaciones": total_comunicaciones,
        "total_radicados": total_radicados,
        "total_sin_radicado": total_sin_radicado,
        "total_delegadas": total_delegadas,
        "total_pendientes": total_pendientes,

        "asignaciones_activas": asignaciones_activas,
        "responsables_activos": responsables_activos,

        "total_consecutivos": total_consecutivos,
        "total_archivados": total_archivados,
        "total_pendientes_archivo": total_pendientes_archivo,

        "porcentaje_radicacion": porcentaje_radicacion,

        

        "estado_comunicaciones": json.dumps(
            estado_comunicaciones,
            ensure_ascii=False
        ),
    }

    return render(
        request,
        "home/tablero_control.html",
        {
            "total_comunicaciones": total_comunicaciones,
            "total_radicados": total_radicados,
            "total_delegadas": total_delegadas,
            "total_pendientes": total_pendientes,
            "total_sin_radicado": total_sin_radicado,
            "porcentaje_radicacion": porcentaje_radicacion,
            "asignaciones_activas": asignaciones_activas,
            "responsables_activos": responsables_activos,
            "total_consecutivos": total_consecutivos,
            "total_archivados": total_archivados,
            "total_pendientes_archivo": total_pendientes_archivo,
            
            "estado_comunicaciones": estado_comunicaciones,
        },
    )

# ---------------------------------------------------------
# AVANCE DE PROYECTO-RPA JEAC  
# --------------------------------------------------------

def _volver_al_formulario(request, entrada=None):
    """Tras un error, regresa a la pantalla desde la que se envió el formulario."""
    siguiente = request.POST.get("next", "")
    if siguiente and url_has_allowed_host_and_scheme(
        siguiente, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(siguiente)
    url = reverse("home:consecutivo_consultor")
    return redirect(f"{url}?entrada_id={entrada.id}" if entrada else url)


_PATRON_CORREO = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _correo_de(texto):
    """Extrae la dirección de 'Nombre <correo@dominio>' o de un texto libre."""
    coincidencia = _PATRON_CORREO.search(texto or "")
    return coincidencia.group(0) if coincidencia else ""


def enviar_consecutivo_por_correo(consecutivo, usuario=None):
    """Envía el PDF firmado al destinatario del consecutivo.

    Devuelve (enviado: bool, detalle: str). Un fallo de Gmail no revierte la
    firma: el documento queda firmado y se puede reenviar.
    """
    destinatario = (consecutivo.correo_destinatario or "").strip()
    if not destinatario:
        return False, "el consecutivo no tiene correo de destinatario"
    if consecutivo.estado_flujo != "AUTORIZADO" or not consecutivo.documento:
        return False, "el documento aún no está firmado"

    datos = extraer_datos_consecutivo(consecutivo)
    copias = [c for c in _PATRON_CORREO.findall(datos.get("copia", "")) if c.lower() != destinatario.lower()]
    entrada = consecutivo.comunicacion

    asunto = f"{consecutivo.consecutivo} - {consecutivo.asunto}"
    if entrada and entrada.radicado:
        asunto = f"{consecutivo.consecutivo} - Respuesta a {entrada.radicado} - {consecutivo.asunto}"

    lineas = ["Cordial saludo,", ""]
    if entrada:
        lineas.append(
            "En respuesta a su comunicación"
            + (f" radicada con el número {entrada.radicado}" if entrada.radicado else "")
            + f" del {timezone.localtime(entrada.fecha).strftime('%d/%m/%Y')}"
            + (f" (\"{entrada.asunto}\")" if entrada.asunto else "")
            + f", adjuntamos la comunicación oficial {consecutivo.consecutivo}."
        )
    else:
        lineas.append(f"Adjuntamos la comunicación oficial {consecutivo.consecutivo}: {consecutivo.asunto}.")
    lineas += [
        "",
        "Atentamente,",
        "",
        datos.get("nombre_firmante")
        or (consecutivo.firmado_por.get_full_name() if consecutivo.firmado_por else "")
        or "",
        datos.get("cargo_firmante", ""),
        "",
        "Este mensaje fue enviado por el Sistema de Gestión de Entradas y Salidas.",
    ]

    mensaje = EmailMessage()
    mensaje["To"] = destinatario
    if copias:
        mensaje["Cc"] = ", ".join(copias)
    mensaje["Subject"] = asunto[:500]
    mensaje.set_content("\n".join(lineas))
    with consecutivo.documento.open("rb") as pdf:
        mensaje.add_attachment(
            pdf.read(), maintype="application", subtype="pdf",
            filename=f"{consecutivo.consecutivo}.pdf",
        )

    try:
        raw = base64.urlsafe_b64encode(mensaje.as_bytes()).decode("utf-8")
        resultado = _servicio_gmail().users().messages().send(
            userId="me", body={"raw": raw}
        ).execute()
    except Exception as error:
        if entrada:
            Historial.objects.create(
                comunicacion=entrada, usuario=usuario,
                accion="Error envio respuesta",
                descripcion=f"{consecutivo.consecutivo} a {destinatario}: {error}",
            )
        return False, str(error)

    consecutivo.fecha_envio = timezone.localdate()
    consecutivo.save(update_fields=["fecha_envio", "fecha_actualizacion"])
    if entrada:
        Historial.objects.create(
            comunicacion=entrada, usuario=usuario,
            accion="Respuesta enviada",
            descripcion=(
                f"{consecutivo.consecutivo} enviado a {destinatario}"
                + (f" (CC: {', '.join(copias)})" if copias else "")
                + f" | Gmail ID: {resultado.get('id', 'N/A')}"
            ),
        )
    return True, destinatario + (f" (CC: {', '.join(copias)})" if copias else "")


def _informar_envio(request, consecutivo, resultado):
    enviado, detalle = resultado
    if enviado:
        messages.success(request, f"{consecutivo.consecutivo} enviado por correo a {detalle}.")
    else:
        messages.warning(
            request,
            f"{consecutivo.consecutivo} quedó firmado, pero no se pudo enviar por correo ({detalle}).",
        )


def _contexto_formulario_consecutivo(request, entrada=None):
    """Datos que necesita el parcial home/partials/form_consecutivo.html."""
    return {
        "siguiente_consecutivo": siguiente_consecutivo_global(),
        "elaboro": (
            request.user.get_full_name().strip()
            or request.user.username
        ),
        "entrada": entrada,
        "entrada_id": entrada.id if entrada else "",
        "es_consultor": request.user.groups.filter(name="Consultor").exists(),
        "es_administrador": (
            request.user.is_superuser
            or request.user.groups.filter(name="Administrador").exists()
        ),
        "es_autorizador": es_usuario_autorizador(request.user),
        "tiene_firma": bool(ruta_firma_de(request.user)),
        "correo_sugerido": _correo_de(entrada.remitente) if entrada else "",
        # Solo se ofrecen observaciones de la entrada que todavía no
        # están vinculadas a otro consecutivo.
        "observaciones_disponibles": (
            entrada.observaciones_registro.filter(consecutivo__isnull=True)
            .select_related("usuario")
            if entrada else []
        ),
    }


@login_required
def consecutivo_consultor(request):
    es_consultor = request.user.groups.filter(name="Consultor").exists()
    es_administrador = request.user.is_superuser or request.user.groups.filter(name="Administrador").exists()
    es_autorizador = es_usuario_autorizador(request.user)
    entrada_id = request.GET.get("entrada_id") or request.POST.get("entrada_id")
    entrada = None
    if entrada_id:
        entrada = Comunicacion.objects.filter(pk=entrada_id, tipo="ENTRADA").first()

    if request.method == "GET":
        return render(
            request,
            "home/consecutivo_consultor.html",
            _contexto_formulario_consecutivo(request, entrada),
        )

    dirigido_a = request.POST.get("dirigido_a", "").strip()
    asunto = request.POST.get("asunto", "").strip()
    mensaje = request.POST.get("mensaje", "").strip()

    if not dirigido_a or not asunto or not mensaje:
        messages.error(
            request,
            "Dirigido a, asunto y contenido son obligatorios.",
        )
        return _volver_al_formulario(request, entrada)

    correo_destinatario = request.POST.get("correo_destinatario", "").strip()
    enviar_correo = request.POST.get("enviar_correo") == "SI"
    if correo_destinatario:
        try:
            validate_email(correo_destinatario)
        except ValidationError:
            messages.error(request, f"El correo del destinatario no es válido: {correo_destinatario}")
            return _volver_al_formulario(request, entrada)
    if enviar_correo and not correo_destinatario:
        messages.error(request, "Para enviar por correo indique el correo del destinatario.")
        return _volver_al_formulario(request, entrada)

    # Consultor / Administrador firman en el momento si ya cargaron su firma.
    firma_ahora = es_autorizador and bool(ruta_firma_de(request.user))
    responsable = request.user.get_full_name().strip() or request.user.username
    observacion_ids = request.POST.getlist("observacion_ids")
    observaciones = "\n".join(
        parte
        for parte in (
            f"Cargo destinatario: {request.POST.get('cargo_destinatario', '').strip()}",
            f"Entidad destinatario: {request.POST.get('entidad_destinatario', '').strip()}",
            f"Referencia: {request.POST.get('referencia', '').strip()}",
            f"Copia: {request.POST.get('copia', '').strip()}",
            f"Prioridad: {request.POST.get('prioridad', 'NORMAL')}",
            f"Lugar de expedición: {request.POST.get('lugar_fecha', '').strip()}",
            f"Firmante: {request.POST.get('nombre_firmante', '').strip()}",
            f"Cargo firmante: {request.POST.get('cargo_firmante', '').strip()}",
            f"Entidad o correo firmante: {request.POST.get('entidad_firmante', '').strip()}",
            "",
            "Mensaje:",
            mensaje,
        )
        if parte is not None
    )


    datos_documento = {
        "fecha": timezone.localdate().strftime("%d de %B de %Y"),
        "lugar_fecha": request.POST.get("lugar_fecha", "").strip() or "Bogotá, D. C.",
        "dirigido_a": dirigido_a,
        "cargo_destinatario": request.POST.get("cargo_destinatario", "").strip(),
        "entidad_destinatario": request.POST.get("entidad_destinatario", "").strip(),
        "asunto": asunto,
        "mensaje": mensaje,
        "nombre_firmante": (
            request.POST.get("nombre_firmante", "").strip()
            or request.user.get_full_name().strip()
            or request.user.username
        ),
        "cargo_firmante": request.POST.get("cargo_firmante", "").strip(),
        "entidad_firmante": request.POST.get("entidad_firmante", "").strip(),
    }
    datos_formulario = {
        "fecha": timezone.localdate().isoformat(),
        "dirigido_a": dirigido_a,
        "asunto": asunto,
        "funcionario_responsable": responsable,
        "caso_aranda": "",
        "observaciones": observaciones,
        "fecha_envio": "",
        "tipo_archivo": "Comunicacion oficial de salida",
        "ubicacion": "Pendiente de archivar",
        "archivado": "NO",
    }
    form = ConsecutivoForm(datos_formulario)

    if not form.is_valid():
        messages.error(request, "No fue posible validar los datos del consecutivo.")
        return _volver_al_formulario(request, entrada)

    try:
        firma_x = min(1, max(0, float(request.POST.get("firma_x", 0.5))))
        firma_y = min(1, max(0, float(request.POST.get("firma_y", 0.5))))
    except (TypeError, ValueError):
        firma_x = firma_y = 0.5

    try:
        with transaction.atomic():
            numero = siguiente_consecutivo_global(bloquear=True)
            consecutivo = form.save(commit=False)
            consecutivo.consecutivo = numero
            consecutivo.usuario = request.user
            consecutivo.firma_x = firma_x
            consecutivo.firma_y = firma_y
            consecutivo.comunicacion = entrada
            consecutivo.correo_destinatario = correo_destinatario
            consecutivo.enviar_correo = enviar_correo
            consecutivo.estado_flujo = "AUTORIZADO" if firma_ahora else "BORRADOR"
            if firma_ahora:
                consecutivo.firmado_por = request.user
                consecutivo.fecha_firma = timezone.now()
            consecutivo.save()

            if entrada:
                entrada.consecutivo = numero
                entrada.save(update_fields=["consecutivo"])

                # Asocia únicamente observaciones de esta entrada que aún no
                # pertenecen a otro consecutivo. Así se admite una o varias
                # sin que un usuario pueda enlazar registros ajenos.
                if observacion_ids:
                    ComunicacionObservacion.objects.filter(
                        pk__in=observacion_ids,
                        comunicacion=entrada,
                        consecutivo__isnull=True,
                    ).update(consecutivo=consecutivo)

            observacion_texto = (form.cleaned_data.get("observaciones") or "").strip()
            if observacion_texto:
                ComunicacionObservacion.objects.create(
                    comunicacion=entrada,
                    consecutivo=consecutivo,
                    usuario=request.user,
                    texto=observacion_texto,
                )

            if entrada:
                Historial.objects.create(
                    comunicacion=entrada,
                    usuario=request.user,
                    accion="Respuesta generada",
                    descripcion=(
                        f"Se respondió la entrada con el consecutivo {numero}."
                    ),
                )

            # El PDF con firma representa la autorización de Consultor o
            # Administrador. Los demás roles dejan un borrador ajustable.
            if firma_ahora:
                generar_pdf_consecutivo(consecutivo, datos_documento)

        drive_url = (
            subir_consecutivo_a_drive(consecutivo)
            if firma_ahora
            else None
        )

        if firma_ahora and drive_url:
            mensaje_exito = (
                f"Consecutivo {numero} autorizado y firmado; "
                "PDF guardado en Google Drive."
            )
        elif firma_ahora:
            mensaje_exito = (
                f"Consecutivo {numero} autorizado y firmado, pero no fue "
                "posible subir el PDF a Drive. Se conserva localmente."
            )
        elif es_autorizador:
            mensaje_exito = (
                f"Consecutivo {numero} guardado como borrador porque usted aún no "
                "ha cargado su firma. Cárguela en \"Mi firma\" y luego fírmelo "
                "desde Mis Consecutivos."
            )
        else:
            mensaje_exito = (
                f"Consecutivo {numero} guardado como borrador "
                "para revisión y firma del Consultor o Administrador."
            )

        messages.success(request, mensaje_exito)

        if not firma_ahora:
            avisos.avisar_borrador_creado(consecutivo, request.user)

        if firma_ahora and consecutivo.enviar_correo:
            _informar_envio(request, consecutivo, enviar_consecutivo_por_correo(consecutivo, request.user))
        siguiente = request.POST.get("next", "")
        if siguiente and url_has_allowed_host_and_scheme(
            siguiente,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(siguiente)
        return redirect("home:consulta_consecutivos")
    except Exception as error:
        messages.error(
            request,
            f"No fue posible generar el consecutivo: {error}",
        )
        return _volver_al_formulario(request, entrada)


# ==========================================================
# BANDEJA DE RESPUESTA (lista a la izquierda + formulario)
# ==========================================================

def _entradas_visibles(user):
    """Mismas reglas de visibilidad por rol que la vista `entrada`."""
    comunicaciones = (
        comunicaciones_cuenta_actual()
        .filter(tipo="ENTRADA")
        .select_related("responsable", "usuario")
        .order_by("-fecha")
    )

    if user.is_superuser or user.groups.filter(name="Administrador").exists():
        return comunicaciones

    if user.groups.filter(name="Transaccion").exists():
        return comunicaciones.filter(remitido_transaccion=True)

    if user.groups.filter(name="Operador").exists():
        delegacion = Q(
            responsable__usuario=user,
            responsable__activo=True,
        ) | Q(
            asignaciones__responsable__usuario=user,
            asignaciones__responsable__activo=True,
            asignaciones__activa=True,
        )
        if user.email:
            delegacion |= Q(
                responsable__correo__iexact=user.email,
                responsable__activo=True,
            ) | Q(
                asignaciones__responsable__correo__iexact=user.email,
                asignaciones__responsable__activo=True,
                asignaciones__activa=True,
            )
        return comunicaciones.filter(estado="DELEGADO").filter(delegacion).distinct()

    if user.groups.filter(name="Consultor").exists():
        return comunicaciones

    return comunicaciones.none()


@login_required
def bandeja_respuesta(request):
    entradas = _entradas_visibles(request.user)

    filtro = request.GET.get("filtro", "pendientes")
    if filtro == "pendientes":
        entradas = entradas.filter(Q(consecutivo__isnull=True) | Q(consecutivo=""))
    elif filtro == "respondidas":
        entradas = entradas.exclude(consecutivo__isnull=True).exclude(consecutivo="")

    q = request.GET.get("q", "").strip()
    if q:
        entradas = entradas.filter(
            Q(radicado__icontains=q)
            | Q(asunto__icontains=q)
            | Q(remitente__icontains=q)
        )

    entradas = _con_alertas(entradas)

    seleccionada = None
    entrada_id = request.GET.get("entrada_id")
    if entrada_id and entrada_id.isdigit():
        # Solo puede abrir entradas que su rol le permite ver.
        seleccionada = (
            _entradas_visibles(request.user)
            .filter(pk=entrada_id)
            .prefetch_related("adjuntos")
            .first()
        )

    contexto = {
        "entradas": entradas[:200],
        "seleccionada": seleccionada,
        "filtro": filtro,
        "q": q,
    }
    if seleccionada:
        contexto.update(_contexto_formulario_consecutivo(request, seleccionada))
        contexto["next_url"] = request.get_full_path()
        contexto["respuestas"] = list(
            seleccionada.consecutivos_relacionados
            .select_related("usuario", "firmado_por")
            .order_by("-id")
        )
        # Si hay una respuesta sin firmar, el formulario nuevo se pliega para
        # no generar respuestas duplicadas por error.
        contexto["respuesta_en_curso"] = any(
            r.estado_flujo != "AUTORIZADO" for r in contexto["respuestas"]
        )
        contexto["asignaciones_activas"] = (
            seleccionada.asignaciones.filter(activa=True)
            .select_related("responsable")
        )

    contexto["volver_url"] = request.get_full_path()
    contexto["firma_novedades"] = _firma_novedades(request.user)
    contexto["puede_delegar"] = _puede_delegar(request.user)
    if contexto["puede_delegar"]:
        visibles = _entradas_visibles(request.user)
        contexto["sin_asignar"] = visibles.filter(responsable__isnull=True)[:200]
        contexto["asignadas"] = (
            visibles.filter(responsable__isnull=False)
            .select_related("responsable")[:300]
        )
        contexto["responsables"] = (
            Responsable.objects.filter(activo=True).order_by("nombre")
        )

    return render(request, "home/bandeja_respuesta.html", contexto)


def _puede_delegar(user):
    return user.is_superuser or user.groups.filter(
        name__in=["Administrador", "Transaccion"]
    ).exists()


def _notificar_delegacion(comunicacion, responsable):
    """Envía el correo de delegación; un fallo de Gmail no revierte la asignación."""
    try:
        return _enviar_delegacion_gmail(_servicio_gmail(), comunicacion, responsable)
    except Exception as error:
        logger.warning("No fue posible enviar el correo de delegación: %s", error)
        return False


@login_required
@require_POST
def delegar_bandeja(request):
    """Asigna (sin responsable) o reasigna comunicaciones desde la bandeja."""
    siguiente = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        siguiente,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        siguiente = reverse("home:bandeja_respuesta")

    if not _puede_delegar(request.user):
        messages.error(request, "No tiene permisos para delegar comunicaciones.")
        return redirect(siguiente)

    responsable = Responsable.objects.filter(
        pk=request.POST.get("responsable_id") or None, activo=True
    ).first()
    if not responsable:
        messages.error(request, "Seleccione un responsable activo.")
        return redirect(siguiente)

    modo = request.POST.get("modo")
    observacion = request.POST.get("observacion", "").strip()
    visibles = _entradas_visibles(request.user)
    notificar = []

    if modo == "asignar":
        ids = [i for i in request.POST.getlist("comunicacion_ids") if i.isdigit()]
        with transaction.atomic():
            # Solo las que siguen sin responsable (evita pisar a otro usuario
            # que haya asignado mientras tanto).
            comunicaciones = list(
                visibles.filter(pk__in=ids, responsable__isnull=True)
                .select_for_update()
            )
            for comunicacion in comunicaciones:
                comunicacion.responsable = responsable
                comunicacion.estado = "DELEGADO"
                comunicacion.save(update_fields=["responsable", "estado", "fecha_actualizacion"])
                Asignacion.objects.create(
                    comunicacion=comunicacion,
                    responsable=responsable,
                    usuario_asignador=request.user,
                    observaciones=observacion,
                )
                Historial.objects.create(
                    comunicacion=comunicacion,
                    usuario=request.user,
                    accion="Delegacion manual",
                    descripcion=(
                        f"Asignado a {responsable.nombre}"
                        + (f". Observación: {observacion}" if observacion else "")
                    ),
                )
                notificar.append(comunicacion)

        if not notificar:
            messages.warning(request, "No se asignó ninguna comunicación (ya tenían responsable o no se seleccionaron).")
            return redirect(siguiente)

        enviados = sum(_notificar_delegacion(c, responsable) for c in notificar)
        messages.success(
            request,
            f"{len(notificar)} comunicación(es) asignada(s) a {responsable.nombre}. "
            f"Correos de delegación enviados: {enviados}.",
        )
        return redirect(siguiente)

    if modo == "reasignar":
        comunicacion_id = request.POST.get("comunicacion_id", "")
        mantener = request.POST.get("mantener_actual") == "1"
        if not observacion:
            messages.error(request, "Indique el motivo de la reasignación.")
            return redirect(siguiente)

        with transaction.atomic():
            comunicacion = (
                visibles.filter(pk=comunicacion_id if comunicacion_id.isdigit() else None)
                .select_related("responsable")
                .select_for_update()
                .first()
            )
            if not comunicacion:
                messages.error(request, "La comunicación no existe o no tiene acceso a ella.")
                return redirect(siguiente)

            anterior = comunicacion.responsable
            ya_activa = comunicacion.asignaciones.filter(
                responsable=responsable, activa=True
            ).exists()
            if (anterior and anterior.pk == responsable.pk) or (mantener and ya_activa):
                messages.warning(request, f"{responsable.nombre} ya es responsable de esta comunicación.")
                return redirect(siguiente)

            if mantener:
                # Se agrega como responsable adicional; el principal no cambia.
                descripcion = f"Se agregó a {responsable.nombre} (se mantiene {anterior.nombre if anterior else 'sin responsable'})"
            else:
                comunicacion.asignaciones.filter(activa=True).update(activa=False)
                comunicacion.responsable = responsable
                descripcion = f"De {anterior.nombre if anterior else 'sin responsable'} a {responsable.nombre}"

            if not comunicacion.responsable_id:
                comunicacion.responsable = responsable
            comunicacion.estado = "DELEGADO"
            comunicacion.save(update_fields=["responsable", "estado", "fecha_actualizacion"])
            Asignacion.objects.create(
                comunicacion=comunicacion,
                responsable=responsable,
                usuario_asignador=request.user,
                observaciones=observacion,
            )
            Historial.objects.create(
                comunicacion=comunicacion,
                usuario=request.user,
                accion="Reasignacion manual",
                descripcion=f"{descripcion}. Motivo: {observacion}",
            )

        enviado = _notificar_delegacion(comunicacion, responsable)
        messages.success(
            request,
            f"{comunicacion.radicado or 'La comunicación'} quedó a cargo de {responsable.nombre}."
            + ("" if enviado else " (No se envió correo: ya se le había notificado o falló Gmail.)"),
        )
        return redirect(siguiente)

    messages.error(request, "Acción de delegación no válida.")
    return redirect(siguiente)


# ==========================================================
# NOVEDADES (actualización automática de Entradas / Bandeja)
# ==========================================================

def _firma_novedades(user):
    """Resumen de las entradas visibles: cambia cuando llega un correo nuevo."""
    datos = _entradas_visibles(user).aggregate(ultimo=Max("id"), total=Count("id", distinct=True))
    return f"{datos['ultimo'] or 0}:{datos['total'] or 0}"


@login_required
def novedades_entradas(request):
    return JsonResponse({"firma": _firma_novedades(request.user)})


@login_required
def ver_adjunto(request, adjunto_id):
    """Entrega un adjunto solo a quien puede ver la comunicación (no por /media/)."""
    adjunto = get_object_or_404(Adjunto.objects.select_related("comunicacion"), pk=adjunto_id)
    if not adjunto.archivo or not _entradas_visibles(request.user).filter(pk=adjunto.comunicacion_id).exists():
        raise Http404("Adjunto no disponible")
    return FileResponse(adjunto.archivo.open("rb"), filename=adjunto.nombre)
