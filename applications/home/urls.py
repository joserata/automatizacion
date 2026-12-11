from django.urls import path
from django.views.generic import RedirectView
from . import views

app_name = "home"


urlpatterns = [

    # ======================================================
    # DASHBOARD
    # ======================================================

    path(
        "",
        views.dashboard,
        name="dashboard",
    ),

    # ======================================================
    # ENTRADAS
    # ======================================================

    path(
        "entrada/",
        views.entrada,
        name="entrada",
    ),
    path(
        "adjuntos/<int:adjunto_id>/",
        views.ver_adjunto,
        name="ver_adjunto",
    ),
    path(
        "entrada/<int:comunicacion_id>/paquete.zip",
        views.descargar_paquete_radicado,
        name="descargar_paquete_radicado",
    ),
    path(
        "consecutivos/<int:consecutivo_id>/paquete.zip",
        views.descargar_paquete_consecutivo,
        name="descargar_paquete_consecutivo",
    ),
    path(
        "consecutivos/anexos/<int:anexo_id>/",
        views.ver_anexo_consecutivo,
        name="ver_anexo_consecutivo",
    ),
    path(
        "avisos/estado/",
        views.avisos_estado,
        name="avisos_estado",
    ),
    path(
        "entrada/novedades/",
        views.novedades_entradas,
        name="novedades_entradas",
    ),

    # ======================================================
    # SALIDAS
    # ======================================================

    path(
        "salida/",
        views.salida,
        name="salida",
    ),

    # ======================================================
    # REPORTES
    # ======================================================

    path(
        "reportes/",
        views.reportes,
        name="reportes",
    ),

    # ======================================================
    # REGLAS
    # ======================================================

    path(
        "reglas/",
        views.reglas,
        name="reglas",
    ),

    path(
        "reglas/nueva/",
        views.editar_regla,
        name="nueva_regla",
    ),

    path(
        "reglas/<int:regla_id>/",
        views.editar_regla,
        name="editar_regla",
    ),

    path(
        "filtros-delegacion/",
        views.filtros_delegacion,
        name="filtros_delegacion",
    ),
    path(
        "filtros-delegacion/<int:filtro_id>/estado/",
        views.cambiar_estado_filtro_delegacion,
        name="cambiar_estado_filtro_delegacion",
    ),
    path(
        "filtros-delegacion/<int:filtro_id>/eliminar/",
        views.eliminar_filtro_delegacion,
        name="eliminar_filtro_delegacion",
    ),
    path(
        "filtros-delegacion/<int:filtro_id>/coincidencia/",
        views.cambiar_coincidencia_filtro,
        name="cambiar_coincidencia_filtro",
    ),

    # ======================================================
    # RESPONSABLES
    # ======================================================

    path(
        "responsables/nuevo/",
        views.editar_responsable,
        name="nuevo_responsable",
    ),

    path(
        "responsables/<int:responsable_id>/",
        views.editar_responsable,
        name="editar_responsable",
    ),

    path("areas/nueva/", views.editar_area, name="nueva_area"),
    path("areas/<int:area_id>/", views.editar_area, name="editar_area"),

    # ======================================================
    # GMAIL
    # ======================================================

    path(
        "sincronizar-correo/",
        views.sincronizar_correo,
        name="sincronizar_correo",
    ),

    # ======================================================
    # DELEGACIÓN
    # ======================================================

    path(
        "remitir-a-transaccion/",
        views.remitir_a_transaccion,
        name="remitir_a_transaccion",
    ),

    path(
        "asignar-responsables/",
        views.asignar_responsables,
        name="asignar_responsables",
    ),

    # ======================================================
    # TRANSACCIÓN
    # ======================================================

    path(
        "remitir-transaccion/",
        views.remitir_transaccion,
        name="remitir_transaccion",
    ),

    path(
        "entrada-transaccion/",
        views.entrada_tran,
        name="entrada_tran",
    ),

    # ======================================================
    # CONSECUTIVOS
    # ======================================================

    path(
        "consecutivos/nuevo/",
        RedirectView.as_view(pattern_name="home:consecutivo_consultor", permanent=False),
        name="consecutivo_nuevo",
    ),

    # ======================================================
    # CONSULTA DE CONSECUTIVOS
    # ======================================================

    path(
    "consecutivos/",
    views.consulta_consecutivos,
    name="consulta_consecutivos",
    ),
    path(
        "consecutivos/<int:consecutivo_id>/editar/",
        views.editar_consecutivo,
        name="editar_consecutivo",
    ),
    path(
        "consecutivos/<int:consecutivo_id>/observaciones/",
        views.crear_observaciones_consecutivo,
        name="crear_observaciones_consecutivo",
    ),
    path(
        "consecutivos/<int:consecutivo_id>/cerrar-observaciones/",
        views.cerrar_observaciones_consecutivo,
        name="cerrar_observaciones_consecutivo",
    ),
    path(
        "consecutivos/<int:consecutivo_id>/firmar/",
        views.firmar_consecutivo,
        name="firmar_consecutivo",
    ),
    path(
        "consecutivos/<int:consecutivo_id>/documento/",
        views.ver_documento_consecutivo,
        name="ver_documento_consecutivo",
    ),

    # ======================================================
    # CONSECUTIVOS - ADMINISTRADOR
    # ======================================================

    path(
    "consecutivos/admin/",
    views.consecutivos_admin,
    name="consecutivos_admin",
    ),
    # ======================================================
    # RADICADOS
    # ======================================================

    path(
    "consolidado-radicados/",
    views.consolidado_radicados,
    name="consolidado_radicados",
    ),

    # ======================================================
    # EXPORTACIONES EXCEL
    # ======================================================
path(
    "reportes/exportar-radicados/",
    views.exportar_radicados_excel,
    name="exportar_radicados_excel",
),

path(
    "reportes/exportar-consecutivos/",
    views.exportar_consecutivos_excel,
    name="exportar_consecutivos_excel",
),
    # ======================================================
    # TABLERO DE CONTROL - CONSULTOR
    # ======================================================
    path(
    "tablero-control/",
    views.tablero_control,
    name="tablero_control",
    ),
    path(
    "consecutivo-consultor/",
    views.consecutivo_consultor,
    name="consecutivo_consultor",
    ),
    path(
    "seguridad/",
    views.seguridad_panel,
    name="seguridad",
    ),
    path(
    "seguridad/configuracion/",
    views.seguridad_configuracion,
    name="seguridad_configuracion",
    ),
    path(
    "seguridad/reporte/",
    views.seguridad_reporte,
    name="seguridad_reporte",
    ),
    path(
    "seguridad/<int:comunicacion_id>/decidir/",
    views.seguridad_decidir,
    name="seguridad_decidir",
    ),
    path(
    "consecutivo-consultor/contactos/",
    views.buscar_contactos,
    name="buscar_contactos",
    ),
    path(
    "bandeja-respuesta/",
    views.bandeja_respuesta,
    name="bandeja_respuesta",
    ),
    path(
    "bandeja-respuesta/delegar/",
    views.delegar_bandeja,
    name="delegar_bandeja",
    ),

]
