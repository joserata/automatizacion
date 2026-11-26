from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.db import transaction
from google.auth.exceptions import RefreshError
from django.utils import timezone
from django.db.models import Count, Prefetch, Q
from applications.comunicaciones.forms import (
    FiltroDelegacionForm,
    ReglaForm,
    ResponsableForm,
)
from applications.comunicaciones.forms_consecutivo import (
    ConsecutivoForm,
)
from applications.comunicaciones.models import (
    Comunicacion,
    Consecutivo,
    Alerta,
    Asignacion,
    FiltroDelegacion,
    Historial,
    Regla,
    Responsable,
    ComunicacionObservacion,
)
from applications.comunicaciones.services import (
    GmailSyncError,
    sincronizar_gmail,
    _servicio_gmail,
    _enviar_delegacion_gmail,
)
from applications.usuarios.decorators import grupo_requerido

from .dashboard import Dashboard
from .services import comunicaciones_cuenta_actual, consecutivos_cuenta_actual


import json
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.utils import timezone

from applications.comunicaciones.models import Consecutivo
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required

from django.utils import timezone

from applications.comunicaciones.forms_consecutivo import ConsecutivoForm
from applications.comunicaciones.models import Comunicacion
from applications.comunicaciones.pdf_consecutivo import generar_pdf_consecutivo

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from django.http import HttpResponse
from django.contrib.auth.decorators import login_required, user_passes_test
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
    return render(
        request,
        "home/dashboard.html",
        Dashboard.datos(),
    )
def es_administrador(user):
    return user.is_authenticated and user.is_superuser

@login_required
@user_passes_test(es_administrador)
def consecutivos_admin(request):

    from applications.comunicaciones.models import Consecutivo

    consecutivos = (
        consecutivos_cuenta_actual()
        .select_related("usuario")
        .order_by("-id")
    )

    return render(
        request,
        "home/consecutivos_admin.html",
        {
            "consecutivos": consecutivos,
        }
    )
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
        },
    )

# ==========================================================
# SALIDAS
# ==========================================================

@login_required
def salida(request):

    comunicaciones = (
        comunicaciones_cuenta_actual()
        .filter(tipo="SALIDA")
        .select_related("usuario")
        .order_by("-fecha")
    )

    # ======================================================
    # ADMINISTRADOR
    # ======================================================

    if request.user.is_superuser or request.user.groups.filter(
        name="Administrador"
    ).exists():

        # Administrador puede ver todas.
        pass

    # ======================================================
    # CUALQUIER OTRO USUARIO
    # ======================================================

    else:

        # Cada usuario solamente ve sus propias salidas.
        comunicaciones = comunicaciones.filter(
            usuario=request.user
        )

    return render(
        request,
        "home/salida.html",
        {
            "comunicaciones": comunicaciones,
        },
    )

    # ======================================================
    # ADMINISTRADOR
    # ======================================================
    if request.user.groups.filter(name="Administrador").exists():

        # El administrador puede ver todas.
        pass

    # ======================================================
    # DEMÁS USUARIOS
    # ======================================================
    else:

        comunicaciones = comunicaciones.filter(
            usuario=request.user
        )

    return render(
        request,
        "home/salida.html",
        {
            "comunicaciones": comunicaciones,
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

@login_required
def remitir_a_transaccion(request):

    if request.method != "POST":

        return JsonResponse(
            {
                "ok": False,
                "mensaje": "Método no permitido.",
            },
            status=405,
        )

    remitidos = request.POST.getlist("remitidos")

    procesados = []

    for valor in remitidos:

        try:
            comunicacion_id = int(valor)

        except (TypeError, ValueError):
            continue

        comunicacion = get_object_or_404(
            Comunicacion,
            pk=comunicacion_id,
        )

        Historial.objects.create(
            comunicacion=comunicacion,
            usuario=request.user,
            accion="Remitido a Transaccion",
            descripcion="Remitido por administrador",
        )

        procesados.append(
            comunicacion.id
        )

    return JsonResponse(
        {
            "ok": True,
            "mensaje": (
                f"Se remitieron "
                f"{len(procesados)} "
                f"comunicaciones a Transacción."
            ),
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
    print("==========================================")
    print("ASIGNACIONES RECIBIDAS")
    print("==========================================")
    print("POST completo:", request.POST)
    print("asignaciones:", asignaciones)
    print("==========================================")

    
    procesados = []
    asignaciones_creadas = 0
    asignaciones_existentes = 0

    for valor in asignaciones:
        print("VALOR DE ASIGNACION RECIBIDO:", valor)
        if ":" not in valor:
            continue

        comunicacion_id_raw, responsable_id_raw = (
            valor.split(":", 1)
        )
        print(
    "COMUNICACION:",
    comunicacion_id_raw,
    "RESPONSABLE:",
    responsable_id_raw,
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

                if enviado:
                    print(
                    "CORREO DE DELEGACIÓN ENVIADO:",
                    responsable.correo,
                )
                else:
                    print(
                    "CORREO DE DELEGACIÓN NO ENVIADO:",
                    responsable.correo,
            )

            except Exception as error:
                print(
                "ERROR ENVIANDO CORREO DE DELEGACIÓN:",
                 error,
            )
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

@login_required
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

@login_required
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

@login_required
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

    ids = request.POST.getlist(
        "ids[]"
    )

    cantidad = (
        Comunicacion.objects
        .filter(
            id__in=ids,
            tipo="ENTRADA",
        )
        .update(
            remitido_transaccion=True,
            fecha_remision=timezone.now(),
        )
    )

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
# NUEVO CONSECUTIVO
# ==========================================================

@login_required
def nuevo_consecutivo(request):

    anio = timezone.now().year

    # ======================================================
    # BUSCAR ÚLTIMO CONSECUTIVO DEL AÑO
    # ======================================================

    ultimo = (
        Consecutivo.objects
        .filter(fecha__year=anio)
        .order_by("-id")
        .first()
    )

    ultimo_numero = 0

    if ultimo and ultimo.consecutivo:

        try:
            partes = ultimo.consecutivo.split("-")

            # N.1.014-0003-26
            ultimo_numero = int(partes[1])

        except (ValueError, IndexError):
            ultimo_numero = 0

    # ======================================================
    # SIGUIENTE CONSECUTIVO
    # ======================================================

    siguiente_numero = ultimo_numero + 1

    siguiente_consecutivo = (
        f"N.1.014-"
        f"{siguiente_numero:04d}-"
        f"{str(anio)[2:]}"
    )

    # ======================================================
    # POST
    # ======================================================

    if request.method == "POST":

        form = ConsecutivoForm(request.POST)

        if form.is_valid():

            try:

                with transaction.atomic():

                    # Volvemos a consultar dentro de la
                    # transacción para evitar duplicados.

                    ultimo = (
                        Consecutivo.objects
                        .select_for_update()
                        .filter(fecha__year=anio)
                        .order_by("-id")
                        .first()
                    )

                    ultimo_numero = 0

                    if ultimo and ultimo.consecutivo:

                        try:

                            partes = ultimo.consecutivo.split("-")

                            ultimo_numero = int(partes[1])

                        except (ValueError, IndexError):

                            ultimo_numero = 0

                    # ======================================
                    # GENERAR CONSECUTIVO GLOBAL
                    # ======================================

                    siguiente_numero = ultimo_numero + 1

                    numero = (
                        f"N.1.014-"
                        f"{siguiente_numero:04d}-"
                        f"{str(anio)[2:]}"
                    )

                    # ======================================
                    # GUARDAR
                    # ======================================

                    consecutivo = form.save(commit=False)

                    consecutivo.consecutivo = numero
                    consecutivo.usuario = request.user

                    consecutivo.save()

                messages.success(
                    request,
                    f"Consecutivo {numero} generado correctamente."
                )

                return redirect("home:salida")

            except Exception as e:

                messages.error(
                    request,
                    f"No fue posible generar el consecutivo: {e}"
                )

    else:

        form = ConsecutivoForm()

    # ======================================================
    # MOSTRAR ÚLTIMO Y SIGUIENTE
    # ======================================================

    contexto = {
        "form": form,
        "titulo": "Nuevo consecutivo",
        "ultimo_consecutivo": (
            ultimo.consecutivo
            if ultimo
            else "No existen consecutivos"
        ),
        "siguiente_consecutivo": siguiente_consecutivo,
    }

    return render(
        request,
        "home/consecutivo_nuevo.html",
        contexto
    )

from django.core.exceptions import PermissionDenied
import logging

logger = logging.getLogger(__name__)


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
        consecutivo.estado_flujo = "BORRADOR"
        consecutivo.save(update_fields=[
            "dirigido_a", "asunto", "caso_aranda", "observaciones",
            "firma_x", "firma_y", "estado_flujo", "fecha_actualizacion",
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

    total_comunicaciones = comunicaciones_cuenta_actual().count()

    total_radicados = comunicaciones_cuenta_actual().exclude(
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

    total_delegadas = comunicaciones_cuenta_actual().filter(
        estado="DELEGADO"
    ).count()

    asignaciones_activas = Asignacion.objects.filter(
        activa=True,
        comunicacion__in=comunicaciones_cuenta_actual(),
    ).count()

    responsables_activos = Responsable.objects.count()

    # ------------------------------------------------------
    # PENDIENTES
    # ------------------------------------------------------

    total_pendientes = comunicaciones_cuenta_actual().filter(
        estado__in=["NUEVO", "PENDIENTE"]
    ).count()

    # ------------------------------------------------------
    # CONSECUTIVOS
    # ------------------------------------------------------

    total_consecutivos = comunicaciones_cuenta_actual().exclude(
        consecutivo__isnull=True
    ).exclude(
        consecutivo=""
    ).count()

    total_archivados = comunicaciones_cuenta_actual().filter(
    es_archivado=True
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
        anio = timezone.localdate().year
        ultimo = (
            Consecutivo.objects.filter(fecha__year=anio)
            .order_by("-id")
            .first()
        )
        ultimo_numero = 0
        if ultimo and ultimo.consecutivo:
            try:
                ultimo_numero = int(ultimo.consecutivo.split("-")[1])
            except (ValueError, IndexError):
                pass

        return render(
            request,
            "home/consecutivo_consultor.html",
            {
                "siguiente_consecutivo": (
                    f"N.1.014-{ultimo_numero + 1:04d}-{str(anio)[2:]}"
                ),
                "elaboro": (
                    request.user.get_full_name().strip()
                    or request.user.username
                ),
                "entrada": entrada,
                "entrada_id": entrada.id if entrada else "",
                "es_consultor": es_consultor,
                "es_administrador": es_administrador,
                "es_autorizador": es_autorizador,
                # Solo se ofrecen observaciones de la entrada que todavía no
                # están vinculadas a otro consecutivo.
                "observaciones_disponibles": (
                    entrada.observaciones_registro.filter(consecutivo__isnull=True)
                    .select_related("usuario")
                    if entrada else []
                ),
            },
        )

    dirigido_a = request.POST.get("dirigido_a", "").strip()
    asunto = request.POST.get("asunto", "").strip()
    mensaje = request.POST.get("mensaje", "").strip()

    if not dirigido_a or not asunto or not mensaje:
        messages.error(
            request,
            "Dirigido a, asunto y contenido son obligatorios.",
        )
        return render(request, "home/consecutivo_consultor.html")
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
        "nombre_firmante": request.POST.get("nombre_firmante", "").strip(),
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
        return render(request, "home/consecutivo_consultor.html")

    try:
        firma_x = min(1, max(0, float(request.POST.get("firma_x", 0.5))))
        firma_y = min(1, max(0, float(request.POST.get("firma_y", 0.5))))
    except (TypeError, ValueError):
        firma_x = firma_y = 0.5

    try:
        with transaction.atomic():
            ultimo = (
                Consecutivo.objects.select_for_update()
                .filter(fecha__year=timezone.localdate().year)
                .order_by("-id")
                .first()
            )
            ultimo_numero = 0
            if ultimo and ultimo.consecutivo:
                try:
                    ultimo_numero = int(ultimo.consecutivo.split("-")[1])
                except (ValueError, IndexError):
                    pass

            numero = (
                f"N.1.014-{ultimo_numero + 1:04d}-"
                f"{str(timezone.localdate().year)[2:]}"
            )
            consecutivo = form.save(commit=False)
            consecutivo.consecutivo = numero
            consecutivo.usuario = request.user
            consecutivo.firma_x = firma_x
            consecutivo.firma_y = firma_y
            consecutivo.comunicacion = entrada
            consecutivo.estado_flujo = "AUTORIZADO" if es_consultor else "BORRADOR"
            if es_consultor:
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

            # El PDF con firma representa la autorización del Consultor. Los
            # demás roles solo dejan el documento como borrador ajustable.
            if es_consultor:
                generar_pdf_consecutivo(consecutivo, datos_documento)

        drive_url = (
            subir_consecutivo_a_drive(consecutivo)
            if es_consultor
            else None
        )

        if es_consultor and drive_url:
            mensaje_exito = (
                f"Consecutivo {numero} autorizado y firmado; "
                "PDF guardado en Google Drive."
            )
        elif es_consultor:
            mensaje_exito = (
                f"Consecutivo {numero} autorizado y firmado, pero no fue "
                "posible subir el PDF a Drive. Se conserva localmente."
            )
        else:
            mensaje_exito = (
                f"Consecutivo {numero} guardado como borrador "
                "para revisión del Consultor."
            )

        messages.success(request, mensaje_exito)
        return redirect("home:consulta_consecutivos")
    except Exception as error:
        messages.error(
            request,
            f"No fue posible generar el consecutivo: {error}",
        )
        return render(request, "home/consecutivo_consultor.html")

