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
    AreaForm,
    FiltroDelegacionForm,
    ReglaForm,
    ResponsableForm,
)
from applications.comunicaciones.forms_consecutivo import ConsecutivoForm
from applications.comunicaciones.models import (
    Adjunto,
    AdjuntoConsecutivo,
    Alerta,
    Area,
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
from applications.comunicaciones.paquetes import nombre_seguro, tipo_mime, validar_anexos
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
from .services import (
    comunicaciones_cuenta_actual,
    consecutivos_cuenta_actual,
    entradas_visibles,
    sin_bloqueo_de_seguridad,
    sin_delegar,
)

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

    Se filtra por rango (y no con __date / __year / __month) porque así se
    aprovechan los índices y funciona igual en cualquier motor; en el MySQL
    que se usaba antes esos filtros devolvían siempre 0 por falta de las
    tablas de zonas horarias.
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
        "c_sin_asignar": sin_delegar(entradas).count(),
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

    # Administrador y Consultor: todas · Transacción: remitidas ·
    # Operador: las que le delegaron · otros: ninguna.
    comunicaciones = _con_alertas(entradas_visibles(request.user))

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
    comunicaciones = list(sin_bloqueo_de_seguridad(
        Comunicacion.objects.filter(id__in=ids, tipo="ENTRADA", remitido_transaccion=False)
    ))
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
        if comunicacion.bloqueada_por_seguridad:
            continue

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
        .order_by("prioridad", "palabra")
    )

    return render(
        request,
        "home/reglas.html",
        {
            "reglas": reglas,
            "ayuda_coincidencia": Regla._meta.get_field("coincidencia").help_text,
            "ayuda_prioridad": Regla._meta.get_field("prioridad").help_text,
            "areas": Area.objects.prefetch_related("miembros").order_by("nombre"),
            "responsables": (
                Responsable.objects.select_related("usuario")
                .prefetch_related("areas").order_by("nombre")
            ),
        },
    )


@grupo_requerido("Administrador")
def editar_area(request, area_id=None):
    area = get_object_or_404(Area, pk=area_id) if area_id else None
    form = AreaForm(request.POST or None, instance=area)
    if request.method == "POST" and form.is_valid():
        guardada = form.save()
        messages.success(request, f"Área {guardada.nombre} guardada correctamente.")
        return redirect("home:reglas")
    return render(request, "home/formulario.html", {"form": form, "titulo": "Área"})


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
def cambiar_coincidencia_filtro(request, filtro_id):
    filtro = get_object_or_404(FiltroDelegacion, pk=filtro_id)
    filtro.coincidencia = "INICIO" if filtro.coincidencia == "EXACTA" else "EXACTA"
    filtro.save(update_fields=["coincidencia"])
    messages.success(request, f"El filtro \"{filtro.palabra}\" ahora usa: {filtro.get_coincidencia_display().lower()}.")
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

    # Paquete .zip (PDF firmado + anexos), si lo hay.
    if consecutivo.paquete_zip and not consecutivo.paquete_drive_url:
        try:
            from applications.comunicaciones.drive_service import subir_zip_a_drive
            resultado_zip = subir_zip_a_drive(consecutivo.paquete_zip.path, tipo="SALIDA")
            url_zip = resultado_zip.get("webViewLink") if resultado_zip else ""
            if url_zip:
                consecutivo.paquete_drive_url = url_zip[:300]
                consecutivo.save(update_fields=["paquete_drive_url"])
        except Exception as drive_err:
            logger.warning(
                "No fue posible subir el paquete ZIP de %s a Drive: %s", consecutivo.consecutivo, drive_err,
            )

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
            "adjuntos",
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
                "anexos": consecutivo.adjuntos.all(),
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
                "anexos": consecutivo.adjuntos.all(),
                "elaboro": consecutivo.funcionario_responsable,
            },
        )

    # Anexos: los marcados se quitan y los nuevos se agregan.
    eliminar_ids = [i for i in request.POST.getlist("eliminar_anexos") if i.isdigit()]
    anexos_a_eliminar = list(consecutivo.adjuntos.filter(pk__in=eliminar_ids))
    anexos_nuevos = request.FILES.getlist("anexos")
    conservados = sum(
        a.tamano for a in consecutivo.adjuntos.exclude(pk__in=[a.pk for a in anexos_a_eliminar])
    )
    errores_anexos = validar_anexos(anexos_nuevos, ya_cargados=conservados)
    if errores_anexos:
        messages.error(request, "Revise los anexos: " + " ".join(errores_anexos))
        return redirect("home:editar_consecutivo", consecutivo_id=consecutivo.id)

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

        for anexo in anexos_a_eliminar:
            # El archivo se borra solo si el cambio se confirma.
            storage, ruta = anexo.archivo.storage, anexo.archivo.name
            anexo.delete()
            if ruta:
                transaction.on_commit(lambda s=storage, r=ruta: s.delete(r))
        _guardar_anexos(consecutivo, anexos_nuevos, request.user)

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
        .select_related("responsable", "area")
        .prefetch_related("asignaciones__responsable", "asignaciones__area")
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
        .select_related("responsable", "area")
        .prefetch_related("asignaciones__responsable", "asignaciones__area")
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
            c.delegado_a_texto() or "Sin asignar",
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


def _guardar_anexos(consecutivo, archivos, usuario):
    """Guarda los anexos subidos al consecutivo (ya validados)."""
    for archivo in archivos:
        nombre = nombre_seguro(archivo.name, "anexo")
        anexo = AdjuntoConsecutivo(
            consecutivo=consecutivo,
            nombre=nombre,
            tamano=archivo.size,
            tipo=(archivo.content_type or tipo_mime(nombre))[:100],
            usuario=usuario,
        )
        anexo.archivo.save(nombre, archivo, save=True)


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
    # Anexos del consecutivo: van sueltos (no en el zip) para que el
    # destinatario los abra directamente.
    for anexo in consecutivo.adjuntos.all():
        if not anexo.archivo:
            continue
        principal, _, secundario = (anexo.tipo or tipo_mime(anexo.nombre)).partition("/")
        with anexo.archivo.open("rb") as contenido:
            mensaje.add_attachment(
                contenido.read(),
                maintype=principal or "application",
                subtype=secundario or "octet-stream",
                filename=anexo.nombre,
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


def _clave_contacto(nombre):
    """Clave para no repetir el mismo contacto escrito con otras mayúsculas o espacios."""
    return " ".join((nombre or "").lower().split())


@login_required
def buscar_contactos(request):
    """Sugerencias para 'Dirigido a' a partir del historial.

    Fuentes: consecutivos ya emitidos (nombre, cargo, entidad y correo) y
    remitentes de los radicados de entrada. Gana el registro más reciente.
    """
    from email.utils import parseaddr

    termino = " ".join(request.GET.get("q", "").split())
    if len(termino) < 2:
        return JsonResponse({"resultados": []})

    limite = 10
    contactos = {}

    consecutivos = (
        Consecutivo.objects.filter(
            Q(dirigido_a__icontains=termino) | Q(correo_destinatario__icontains=termino)
        )
        .only("dirigido_a", "correo_destinatario", "observaciones", "caso_aranda", "asunto")
        .order_by("-fecha_creacion", "-id")[:200]
    )
    for consecutivo in consecutivos:
        clave = _clave_contacto(consecutivo.dirigido_a)
        if not clave or clave in contactos:
            continue
        datos = extraer_datos_consecutivo(consecutivo)
        contactos[clave] = {
            "nombre": consecutivo.dirigido_a.strip(),
            "cargo": datos["cargo_destinatario"],
            "entidad": datos["entidad_destinatario"],
            "correo": consecutivo.correo_destinatario or "",
            "origen": "Consecutivo",
        }
        if len(contactos) >= limite:
            break

    if len(contactos) < limite:
        remitentes = (
            Comunicacion.objects.filter(tipo="ENTRADA", remitente__icontains=termino)
            .order_by("-fecha")
            .values_list("remitente", flat=True)[:200]
        )
        correos_vistos = {c["correo"].lower() for c in contactos.values() if c["correo"]}
        for remitente in remitentes:
            nombre, correo = parseaddr(remitente or "")
            correo = correo if "@" in correo else _correo_de(remitente)
            nombre = (nombre or "").strip().strip('"') or correo
            clave = _clave_contacto(nombre)
            if not clave or clave in contactos or (correo and correo.lower() in correos_vistos):
                continue
            contactos[clave] = {
                "nombre": nombre, "cargo": "", "entidad": "",
                "correo": correo, "origen": "Radicado",
            }
            if correo:
                correos_vistos.add(correo.lower())
            if len(contactos) >= limite:
                break

    return JsonResponse({"resultados": list(contactos.values())})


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

    anexos = request.FILES.getlist("anexos")
    errores_anexos = validar_anexos(anexos)
    if errores_anexos:
        messages.error(request, "Revise los anexos: " + " ".join(errores_anexos))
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

            # Antes del PDF: el paquete .zip se arma al firmar.
            _guardar_anexos(consecutivo, anexos, request.user)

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
    """Visibilidad de entradas por rol (ver home/services.entradas_visibles)."""
    return entradas_visibles(user)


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
            .prefetch_related("adjuntos")
            .order_by("-id")
        )
        # Si hay una respuesta sin firmar, el formulario nuevo se pliega para
        # no generar respuestas duplicadas por error.
        contexto["respuesta_en_curso"] = any(
            r.estado_flujo != "AUTORIZADO" for r in contexto["respuestas"]
        )
        contexto["delegados_personas"], contexto["delegados_areas"] = seleccionada.delegados()

    contexto["volver_url"] = request.get_full_path()
    contexto["firma_novedades"] = _firma_novedades(request.user)
    contexto["puede_delegar"] = _puede_delegar(request.user)
    if contexto["puede_delegar"]:
        visibles = _entradas_visibles(request.user)
        contexto["sin_asignar"] = sin_delegar(visibles)[:200]
        contexto["asignadas"] = (
            visibles.filter(Q(responsable__isnull=False) | Q(area__isnull=False))
            .prefetch_related("asignaciones__responsable", "asignaciones__area")[:300]
        )
        contexto["responsables"] = (
            Responsable.objects.filter(activo=True).prefetch_related("areas").order_by("nombre")
        )
        contexto["areas"] = (
            Area.objects.filter(activa=True).prefetch_related("miembros").order_by("nombre")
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


def _texto_destinos(personas, areas):
    return ", ".join([p.nombre for p in personas] + [f"Área {a.nombre}" for a in areas])


def _separar(destinos):
    """Divide una lista mixta en (personas, areas)."""
    return (
        [d for d in destinos if isinstance(d, Responsable)],
        [d for d in destinos if isinstance(d, Area)],
    )


def _aplicar_delegacion(comunicacion, personas, areas, usuario, observacion, reemplazar):
    """Deja la comunicación a cargo de las personas y/o áreas indicadas.

    reemplazar=True: quita a los actuales; el principal pasa a ser la primera
    persona y la primera área elegidas. reemplazar=False: agrega a los
    elegidos que aún no estaban. Devuelve la lista de destinos nuevos.
    """
    if reemplazar:
        comunicacion.asignaciones.filter(activa=True).update(activa=False)
        comunicacion.responsable = personas[0] if personas else None
        comunicacion.area = areas[0] if areas else None
    else:
        actuales_p, actuales_a = comunicacion.delegados()
        ya_p = {p.id for p in actuales_p}
        ya_a = {a.id for a in actuales_a}
        personas = [p for p in personas if p.id not in ya_p]
        areas = [a for a in areas if a.id not in ya_a]
        if not personas and not areas:
            return []
        if not comunicacion.responsable_id and personas:
            comunicacion.responsable = personas[0]
        if not comunicacion.area_id and areas:
            comunicacion.area = areas[0]

    comunicacion.estado = "DELEGADO"
    comunicacion.save(update_fields=["responsable", "area", "estado", "fecha_actualizacion"])
    for persona in personas:
        Asignacion.objects.create(
            comunicacion=comunicacion, responsable=persona,
            usuario_asignador=usuario, observaciones=observacion,
        )
    for area in areas:
        Asignacion.objects.create(
            comunicacion=comunicacion, area=area,
            usuario_asignador=usuario, observaciones=observacion,
        )
    return personas + areas


def _notificar_destinos(comunicacion, destinos):
    """Correo de delegación a cada persona y a cada miembro activo de las áreas.

    Cada correo se envía una sola vez por comunicación (lo controla
    _enviar_delegacion_gmail). Devuelve cuántos se enviaron.
    """
    personas, areas = _separar(destinos)
    destinatarios = {p.id: p for p in personas}
    for area in areas:
        for miembro in area.miembros_activos():
            destinatarios.setdefault(miembro.id, miembro)
    return sum(bool(_notificar_delegacion(comunicacion, r)) for r in destinatarios.values())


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

    # Destinos: una o varias personas y/o una o varias áreas.
    ids_personas = [
        i for i in request.POST.getlist("responsable_ids") + request.POST.getlist("responsable_id")
        if str(i).isdigit()
    ]
    ids_areas = [i for i in request.POST.getlist("area_ids") if str(i).isdigit()]
    personas = list(Responsable.objects.filter(pk__in=ids_personas, activo=True).order_by("nombre"))
    areas = list(
        Area.objects.filter(pk__in=ids_areas, activa=True)
        .prefetch_related("miembros").order_by("nombre")
    )
    if not personas and not areas:
        messages.error(request, "Seleccione al menos una persona o un área.")
        return redirect(siguiente)

    modo = request.POST.get("modo")
    observacion = request.POST.get("observacion", "").strip()
    # Lo que está en cuarentena no se puede delegar hasta que se libere.
    visibles = sin_bloqueo_de_seguridad(_entradas_visibles(request.user))

    if modo == "asignar":
        ids = [i for i in request.POST.getlist("comunicacion_ids") if i.isdigit()]
        avisos_pendientes = []
        with transaction.atomic():
            # Solo las que siguen sin delegar (evita pisar a otro usuario
            # que haya asignado mientras tanto).
            comunicaciones = list(
                sin_delegar(visibles.filter(pk__in=ids))
                # Solo la fila de la comunicación: PostgreSQL no permite
                # bloquear el lado nulo de un LEFT JOIN (select_related).
                .select_for_update(of=("self",))
            )
            for comunicacion in comunicaciones:
                nuevos = _aplicar_delegacion(
                    comunicacion, personas, areas, request.user, observacion, reemplazar=True,
                )
                Historial.objects.create(
                    comunicacion=comunicacion,
                    usuario=request.user,
                    accion="Delegacion manual",
                    descripcion=(
                        f"Asignado a {_texto_destinos(personas, areas)}"
                        + (f". Observación: {observacion}" if observacion else "")
                    ),
                )
                avisos_pendientes.append((comunicacion, nuevos))

        if not avisos_pendientes:
            messages.warning(request, "No se asignó ninguna comunicación (ya tenían responsable o no se seleccionaron).")
            return redirect(siguiente)

        enviados = sum(_notificar_destinos(c, nuevos) for c, nuevos in avisos_pendientes)
        messages.success(
            request,
            f"{len(avisos_pendientes)} comunicación(es) asignada(s) a {_texto_destinos(personas, areas)}. "
            f"Correos de delegación enviados: {enviados}.",
        )
        return redirect(siguiente)

    if modo == "reasignar":
        comunicacion_id = request.POST.get("comunicacion_id", "")
        # "Agregar" conserva a los actuales; "reemplazar" los quita.
        agregar = request.POST.get("mantener_actual") == "1"
        if not observacion:
            messages.error(request, "Indique el motivo de la reasignación.")
            return redirect(siguiente)

        with transaction.atomic():
            comunicacion = (
                visibles.filter(pk=comunicacion_id if comunicacion_id.isdigit() else None)
                .select_related("responsable", "area")
                .select_for_update(of=("self",))
                .first()
            )
            if not comunicacion:
                messages.error(
                    request,
                    "La comunicación no existe, no tiene acceso a ella o está bloqueada por seguridad.",
                )
                return redirect(siguiente)

            antes = comunicacion.delegado_a_texto() or "sin responsable"
            nuevos = _aplicar_delegacion(
                comunicacion, personas, areas, request.user, observacion, reemplazar=not agregar,
            )
            if agregar and not nuevos:
                messages.warning(request, "Las personas o áreas elegidas ya están a cargo de esta comunicación.")
                return redirect(siguiente)

            comunicacion = Comunicacion.objects.prefetch_related(
                "asignaciones__responsable", "asignaciones__area"
            ).select_related("responsable", "area").get(pk=comunicacion.pk)
            despues = comunicacion.delegado_a_texto()
            if agregar:
                descripcion = f"Se agregó a {_texto_destinos(*_separar(nuevos))} (se mantiene {antes})"
            else:
                descripcion = f"De {antes} a {despues}"
            Historial.objects.create(
                comunicacion=comunicacion,
                usuario=request.user,
                accion="Reasignacion manual",
                descripcion=f"{descripcion}. Motivo: {observacion}",
            )

        enviados = _notificar_destinos(comunicacion, nuevos)
        messages.success(
            request,
            f"{comunicacion.radicado or 'La comunicación'} quedó a cargo de {despues}."
            + ("" if enviados else " (No se envió correo: ya se le había notificado o falló Gmail.)"),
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
    if adjunto.comunicacion.bloqueada_por_seguridad:
        # Ni siquiera el Administrador lo abre desde el sistema.
        raise PermissionDenied("Adjunto bloqueado por seguridad.")
    return FileResponse(adjunto.archivo.open("rb"), filename=adjunto.nombre)


@login_required
def descargar_paquete_radicado(request, comunicacion_id):
    """Zip del radicado + adjuntos, solo para quien puede ver la entrada."""
    comunicacion = get_object_or_404(_entradas_visibles(request.user), pk=comunicacion_id)
    if comunicacion.bloqueada_por_seguridad:
        raise PermissionDenied("Paquete bloqueado por seguridad.")
    if not comunicacion.paquete_zip:
        raise Http404("Este radicado no tiene paquete ZIP.")
    return FileResponse(
        comunicacion.paquete_zip.open("rb"),
        as_attachment=True,
        filename=f"{comunicacion.radicado}.zip",
        content_type="application/zip",
    )


def _consecutivo_visible(user, consecutivo_id):
    """Mismos permisos que el PDF firmado: autorizadores o quien lo elaboró."""
    filtro = {"pk": consecutivo_id}
    if not es_usuario_autorizador(user):
        filtro["usuario"] = user
    return get_object_or_404(Consecutivo, **filtro)


@login_required
def descargar_paquete_consecutivo(request, consecutivo_id):
    consecutivo = _consecutivo_visible(request.user, consecutivo_id)
    if not consecutivo.paquete_zip:
        raise Http404("Este consecutivo no tiene paquete ZIP.")
    return FileResponse(
        consecutivo.paquete_zip.open("rb"),
        as_attachment=True,
        filename=f"{consecutivo.consecutivo}.zip",
        content_type="application/zip",
    )


@login_required
def ver_anexo_consecutivo(request, anexo_id):
    anexo = get_object_or_404(AdjuntoConsecutivo, pk=anexo_id)
    _consecutivo_visible(request.user, anexo.consecutivo_id)
    if not anexo.archivo:
        raise Http404("Anexo no disponible")
    return FileResponse(anexo.archivo.open("rb"), filename=anexo.nombre)


@login_required
def avisos_estado(request):
    """Pendientes del usuario para la campana y las notificaciones de escritorio."""
    lista, eventos = avisos.pendientes_de(request.user)
    return JsonResponse({
        "total": sum(a["cantidad"] for a in lista),
        "avisos": lista,
        "eventos": eventos,
    })


# ==========================================================
# SEGURIDAD: CUARENTENA Y REVISIÓN DE CORREOS SOSPECHOSOS
# ==========================================================

FILTROS_SEGURIDAD = {
    "cuarentena": ("En cuarentena", Q(seguridad_estado="CUARENTENA")),
    "sospechosos": ("Sospechosos por revisar", Q(seguridad_nivel="SOSPECHOSO", seguridad_estado="")),
    "revisados": ("Revisados", Q(seguridad_estado__in=["LIBERADO", "AMENAZA"])),
    "todos": ("Todos los analizados", ~Q(seguridad_nivel="")),
}


@grupo_requerido("Administrador")
def seguridad_panel(request):
    from applications.comunicaciones.seguridad import autenticacion_de, senales_visibles

    base = comunicaciones_cuenta_actual().filter(tipo="ENTRADA")
    filtro = request.GET.get("filtro", "cuarentena")
    if filtro not in FILTROS_SEGURIDAD:
        filtro = "cuarentena"

    pestanas = [
        {"clave": clave, "titulo": titulo, "cantidad": base.filter(condicion).count()}
        for clave, (titulo, condicion) in FILTROS_SEGURIDAD.items()
    ]
    comunicaciones = (
        base.filter(FILTROS_SEGURIDAD[filtro][1])
        .select_related("seguridad_revisado_por")
        .order_by("-fecha")[:300]
    )

    seleccionada = None
    seleccionada_id = request.GET.get("id", "")
    if seleccionada_id.isdigit():
        seleccionada = (
            base.exclude(seguridad_nivel="").filter(pk=seleccionada_id)
            .select_related("seguridad_revisado_por", "responsable", "area")
            .prefetch_related("adjuntos")
            .first()
        )

    contexto = {
        "filtro": filtro,
        "pestanas": pestanas,
        "comunicaciones": comunicaciones,
        "seleccionada": seleccionada,
    }
    if seleccionada:
        contexto["senales"] = senales_visibles(seleccionada)
        contexto["autenticacion"] = autenticacion_de(seleccionada)
        contexto["historial_seguridad"] = seleccionada.historial_set.filter(
            accion__in=[
                "Analisis de seguridad", "Puesto en cuarentena",
                "Liberado por seguridad", "Amenaza confirmada",
            ]
        ).select_related("usuario")
    return render(request, "home/seguridad.html", contexto)


@require_POST
@grupo_requerido("Administrador")
def seguridad_decidir(request, comunicacion_id):
    """Liberar (no es amenaza) o confirmar la amenaza de un correo analizado."""
    from applications.comunicaciones.seguridad import revision_registrada

    accion = request.POST.get("accion")
    observacion = request.POST.get("observacion", "").strip()
    volver = f"{reverse('home:seguridad')}?filtro={request.POST.get('filtro', 'cuarentena')}&id={comunicacion_id}"

    if accion not in ("liberar", "amenaza"):
        messages.error(request, "Acción no válida.")
        return redirect(volver)
    if not observacion:
        messages.error(request, "Escriba una observación que justifique la decisión.")
        return redirect(volver)

    with transaction.atomic():
        comunicacion = get_object_or_404(
            comunicaciones_cuenta_actual()
            .filter(tipo="ENTRADA").exclude(seguridad_nivel="")
            .select_for_update(of=("self",)),
            pk=comunicacion_id,
        )
        if comunicacion.seguridad_estado == "AMENAZA" and accion == "amenaza":
            messages.info(request, "Esta comunicación ya estaba marcada como amenaza.")
            return redirect(volver)
        estaba_bloqueada = comunicacion.bloqueada_por_seguridad
        quien = request.user.get_full_name().strip() or request.user.username

        if accion == "amenaza":
            revision_registrada(comunicacion, request.user, "AMENAZA", observacion)
            quitada = ""
            if comunicacion.tiene_delegacion:
                # Se retira de las bandejas de quienes la tenían asignada.
                quitada = comunicacion.delegado_a_texto()
                comunicacion.asignaciones.filter(activa=True).update(activa=False)
                comunicacion.responsable = None
                comunicacion.area = None
                comunicacion.estado = "RADICADO"
                comunicacion.save(update_fields=["responsable", "area", "estado", "fecha_actualizacion"])
            Historial.objects.create(
                comunicacion=comunicacion, usuario=request.user,
                accion="Amenaza confirmada",
                descripcion=f"{quien} confirmó que es una amenaza. Observación: {observacion}"
                            + (f". Se retiró la delegación a {quitada}." if quitada else ""),
            )
        else:
            revision_registrada(comunicacion, request.user, "LIBERADO", observacion)
            Historial.objects.create(
                comunicacion=comunicacion, usuario=request.user,
                accion="Liberado por seguridad",
                descripcion=f"{quien} revisó el correo y lo liberó. Observación: {observacion}",
            )

    if accion == "amenaza":
        messages.success(
            request,
            f"{comunicacion.radicado or 'El correo'} quedó marcado como amenaza: sigue bloqueado y "
            "registrado como evidencia.",
        )
        return redirect(volver)

    if estaba_bloqueada:
        # Continúa el flujo normal que se detuvo: paquete .zip con los
        # adjuntos, subida a Drive y delegación automática según las reglas.
        from applications.comunicaciones.services import _radicar_si_aplica

        try:
            _radicar_si_aplica(comunicacion)
        except Exception as error:
            logger.exception("Error al continuar el flujo del correo liberado %s", comunicacion.pk)
            messages.warning(
                request,
                f"{comunicacion.radicado} quedó liberado, pero no se pudo completar el paquete o la "
                f"delegación ({error}). Puede asignarlo desde la Bandeja.",
            )
            return redirect(volver)
        comunicacion.refresh_from_db()
        messages.success(
            request,
            f"{comunicacion.radicado} quedó liberado"
            + (f" y delegado a {comunicacion.delegado_a_texto()}." if comunicacion.tiene_delegacion
               else ". Ninguna regla lo delegó: asígnelo desde la Bandeja."),
        )
    else:
        messages.success(request, f"{comunicacion.radicado or 'El correo'} quedó marcado como revisado.")
    return redirect(volver)


# ==========================================================
# SEGURIDAD: CONFIGURACIÓN (FASE 2)
# ==========================================================

@grupo_requerido("Administrador")
def seguridad_configuracion(request):
    from applications.comunicaciones.forms import ConfiguracionSeguridadForm
    from applications.comunicaciones.models import ConfiguracionSeguridad
    from applications.comunicaciones.seguridad import config_de_settings

    actual = ConfiguracionSeguridad.objects.filter(pk=1).first()
    if actual is None:
        # Primera vez: se parte de los valores de settings.
        inicial = config_de_settings()
        actual = ConfiguracionSeguridad(
            pk=1,
            dominios_confianza="\n".join(inicial.dominios_confianza),
            umbral_sospechoso=inicial.umbral_sospechoso,
            umbral_peligroso=inicial.umbral_peligroso,
        )

    form = ConfiguracionSeguridadForm(request.POST or None, instance=actual)
    if request.method == "POST" and form.is_valid():
        configuracion = form.save(commit=False)
        configuracion.pk = 1
        configuracion.actualizado_por = request.user
        configuracion.save()
        logger.info("Configuración de seguridad actualizada por %s", request.user.username)
        messages.success(
            request,
            "Configuración de seguridad guardada. Aplica a los correos que lleguen desde ahora.",
        )
        return redirect("home:seguridad_configuracion")

    return render(request, "home/seguridad_configuracion.html", {
        "form": form,
        "configuracion": None if actual._state.adding else actual,
    })


# ==========================================================
# SEGURIDAD: REPORTE (FASE 3)
# ==========================================================

def _rango_reporte(request):
    """(desde, hasta) del reporte: por defecto, los últimos 30 días."""
    hoy = timezone.localdate()

    def fecha(nombre, defecto):
        try:
            return datetime.strptime(request.GET.get(nombre, ""), "%Y-%m-%d").date()
        except ValueError:
            return defecto

    desde = fecha("desde", hoy - timedelta(days=29))
    hasta = fecha("hasta", hoy)
    if desde > hasta:
        desde, hasta = hasta, desde
    return desde, hasta


def _datos_reporte_seguridad(desde, hasta):
    from collections import Counter

    from applications.comunicaciones.seguridad import dominio_de, nombre_senal

    analizados = (
        comunicaciones_cuenta_actual()
        .filter(tipo="ENTRADA", fecha__date__gte=desde, fecha__date__lte=hasta)
        .exclude(seguridad_nivel="")
        .select_related("seguridad_revisado_por")
        .order_by("-fecha")
    )
    correos = list(analizados)

    niveles = Counter(c.seguridad_nivel for c in correos)
    estados = Counter(c.seguridad_estado for c in correos)
    senales = Counter()
    dominios = Counter()
    por_mes = {}
    horas_revision = []
    for c in correos:
        for s in c.seguridad_senales or []:
            if s.get("peso", 0) > 0:
                senales[s.get("codigo", "")] += 1
        if c.seguridad_nivel in ("SOSPECHOSO", "PELIGROSO"):
            dominios[dominio_de(_correo_de(c.remitente)) or "(desconocido)"] += 1
        mes = timezone.localtime(c.fecha).strftime("%Y-%m")
        fila = por_mes.setdefault(mes, {"mes": mes, "SEGURO": 0, "SOSPECHOSO": 0, "PELIGROSO": 0, "total": 0})
        fila[c.seguridad_nivel] = fila.get(c.seguridad_nivel, 0) + 1
        fila["total"] += 1
        if c.seguridad_fecha_revision and c.seguridad_estado in ("LIBERADO", "AMENAZA"):
            horas_revision.append((c.seguridad_fecha_revision - c.fecha).total_seconds() / 3600)

    total = len(correos)
    return {
        "desde": desde,
        "hasta": hasta,
        "correos": correos,
        "total": total,
        "niveles": [
            {"clave": clave, "titulo": titulo, "cantidad": niveles.get(clave, 0),
             "porcentaje": round(100 * niveles.get(clave, 0) / total, 1) if total else 0}
            for clave, titulo in (("SEGURO", "Seguros"), ("SOSPECHOSO", "Sospechosos"), ("PELIGROSO", "Peligrosos"))
        ],
        "en_cuarentena": estados.get("CUARENTENA", 0),
        "sospechosos_sin_revisar": sum(
            1 for c in correos if c.seguridad_nivel == "SOSPECHOSO" and not c.seguridad_estado
        ),
        "liberados": estados.get("LIBERADO", 0),
        "amenazas": estados.get("AMENAZA", 0),
        "horas_promedio_revision": (
            round(sum(horas_revision) / len(horas_revision), 1) if horas_revision else None
        ),
        "senales": [
            {"codigo": codigo, "nombre": nombre_senal(codigo), "cantidad": cantidad}
            for codigo, cantidad in senales.most_common(10)
        ],
        "dominios": [{"dominio": d, "cantidad": n} for d, n in dominios.most_common(10)],
        "por_mes": sorted(por_mes.values(), key=lambda fila: fila["mes"]),
        "amenazas_lista": [c for c in correos if c.seguridad_estado == "AMENAZA"],
    }


@grupo_requerido("Administrador")
def seguridad_reporte(request):
    desde, hasta = _rango_reporte(request)
    datos = _datos_reporte_seguridad(desde, hasta)
    if request.GET.get("formato") == "excel":
        return _excel_reporte_seguridad(datos)
    return render(request, "home/seguridad_reporte.html", datos)


def _excel_reporte_seguridad(datos):
    from applications.comunicaciones.seguridad import nombre_senal

    wb = Workbook()
    negrita = Font(bold=True)
    relleno = PatternFill("solid", fgColor="DDE7F5")

    def encabezado(ws, columnas):
        ws.append(columnas)
        for celda in ws[ws.max_row]:
            celda.font = negrita
            celda.fill = relleno

    resumen = wb.active
    resumen.title = "Resumen"
    resumen.append([f"Reporte de seguridad del correo: {datos['desde']:%d/%m/%Y} a {datos['hasta']:%d/%m/%Y}"])
    resumen["A1"].font = Font(bold=True, size=13)
    resumen.append([])
    encabezado(resumen, ["Indicador", "Valor"])
    resumen.append(["Correos analizados", datos["total"]])
    for nivel in datos["niveles"]:
        resumen.append([nivel["titulo"], nivel["cantidad"]])
    resumen.append(["En cuarentena (pendientes)", datos["en_cuarentena"]])
    resumen.append(["Sospechosos sin revisar", datos["sospechosos_sin_revisar"]])
    resumen.append(["Liberados", datos["liberados"]])
    resumen.append(["Amenazas confirmadas", datos["amenazas"]])
    resumen.append(["Horas promedio hasta la decisión",
                    datos["horas_promedio_revision"] if datos["horas_promedio_revision"] is not None else "—"])
    resumen.append([])
    encabezado(resumen, ["Señal más frecuente", "Correos"])
    for s in datos["senales"]:
        resumen.append([s["nombre"], s["cantidad"]])
    resumen.append([])
    encabezado(resumen, ["Dominio con más correos riesgosos", "Correos"])
    for d in datos["dominios"]:
        resumen.append([d["dominio"], d["cantidad"]])
    resumen.append([])
    encabezado(resumen, ["Mes", "Seguros", "Sospechosos", "Peligrosos", "Total"])
    for fila in datos["por_mes"]:
        resumen.append([fila["mes"], fila["SEGURO"], fila["SOSPECHOSO"], fila["PELIGROSO"], fila["total"]])
    resumen.column_dimensions["A"].width = 48
    resumen.column_dimensions["B"].width = 14

    detalle = wb.create_sheet("Correos")
    encabezado(detalle, ["Radicado", "Fecha", "Remitente", "Asunto", "Nivel", "Puntaje",
                         "Revisión", "Revisó", "Fecha revisión", "Observación", "Señales"])
    for c in datos["correos"]:
        revisor = c.seguridad_revisado_por
        detalle.append([
            c.radicado or "",
            timezone.localtime(c.fecha).strftime("%d/%m/%Y %H:%M"),
            c.remitente,
            c.asunto,
            c.get_seguridad_nivel_display(),
            c.seguridad_puntaje,
            c.get_seguridad_estado_display() if c.seguridad_estado else "",
            (revisor.get_full_name().strip() or revisor.username) if revisor else "",
            timezone.localtime(c.seguridad_fecha_revision).strftime("%d/%m/%Y %H:%M")
            if c.seguridad_fecha_revision else "",
            c.seguridad_observacion,
            "; ".join(nombre_senal(s.get("codigo")) for s in (c.seguridad_senales or []) if s.get("peso", 0) > 0),
        ])
    for indice, ancho in enumerate((18, 17, 36, 50, 12, 9, 18, 22, 17, 40, 60), start=1):
        detalle.column_dimensions[get_column_letter(indice)].width = ancho
    detalle.freeze_panes = "A2"

    respuesta = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    respuesta["Content-Disposition"] = (
        f'attachment; filename="reporte_seguridad_{datos["desde"]:%Y%m%d}_{datos["hasta"]:%Y%m%d}.xlsx"'
    )
    wb.save(respuesta)
    return respuesta
