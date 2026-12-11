import re
from django.db import models
from django.contrib.auth.models import User
from datetime import datetime, timedelta
from django.utils import timezone

class Responsable(models.Model):

    nombre = models.CharField(
        max_length=200
    )

    correo = models.EmailField()

    cargo = models.CharField(
        max_length=150,
        blank=True
    )

    dependencia = models.CharField(
        max_length=150
    )

    activo = models.BooleanField(
        default=True
    )

    usuario = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="responsables"
    )

    class Meta:
        verbose_name = "Responsable"
        verbose_name_plural = "Responsables"
        ordering = ["nombre"]

    def __str__(self):
        return f"{self.nombre} - {self.dependencia}"


class Area(models.Model):
    """Área o dependencia (Redes, Web, Seguridad…) a la que se puede delegar.

    Una comunicación delegada a un área la ven y la atienden todos sus
    miembros activos.
    """

    nombre = models.CharField(max_length=100, unique=True)
    descripcion = models.CharField(max_length=250, blank=True)
    miembros = models.ManyToManyField(
        Responsable,
        related_name="areas",
        blank=True,
        help_text="Responsables que atienden lo que se delega a esta área.",
    )
    activa = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Área"
        verbose_name_plural = "Áreas"
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre

    def miembros_activos(self):
        return [m for m in self.miembros.all() if m.activo]



COINCIDENCIA = (
    ("EXACTA", "Palabra exacta"),
    ("INICIO", "Inicio de palabra"),
)
COINCIDENCIA_AYUDA = (
    "Palabra exacta: \"soporte\" encuentra \"soporte\" pero no \"soportes\". "
    "Inicio de palabra: \"red\" encuentra \"red\" y \"redes\", pero también \"redacción\"."
)


class Regla(models.Model):
    palabra = models.CharField(max_length=100, unique=True)
    responsable = models.ForeignKey(
        Responsable,
        on_delete=models.CASCADE
    )
    activa = models.BooleanField(default=True)
    coincidencia = models.CharField(
        max_length=6, choices=COINCIDENCIA, default="EXACTA", help_text=COINCIDENCIA_AYUDA,
    )
    prioridad = models.PositiveSmallIntegerField(
        default=100,
        help_text="Si un correo coincide con varias reglas, se delega según la de menor número.",
    )

    class Meta:
        verbose_name = "Regla"
        verbose_name_plural = "Reglas"
        ordering = ["prioridad", "palabra"]

    def __str__(self):
        return self.palabra


class FiltroDelegacion(models.Model):
    palabra = models.CharField(max_length=100, unique=True)
    activo = models.BooleanField(default=True)
    coincidencia = models.CharField(
        max_length=6, choices=COINCIDENCIA, default="EXACTA", help_text=COINCIDENCIA_AYUDA,
    )

    class Meta:
        verbose_name = "Filtro de delegación"
        verbose_name_plural = "Filtros de delegación"
        ordering = ["palabra"]

    def __str__(self):
        return self.palabra


class ReglaAlerta(models.Model):
    """Criterio configurable para identificar comunicaciones con plazo legal."""

    nombre = models.CharField(max_length=150, unique=True)
    palabras_clave = models.TextField(
        help_text="Separe con comas las expresiones que deben coincidir en el asunto (o en el cuerpo)."
    )
    buscar_en_cuerpo = models.BooleanField(
        default=True,
        verbose_name="Buscar también en el cuerpo",
        help_text="Además del asunto, revisa el texto del correo (sin el historial citado ni la firma).",
    )
    TIPO_DIAS = (
        ("HABILES", "Días hábiles"),
        ("CALENDARIO", "Días calendario"),
    )
    plazo_dias = models.PositiveIntegerField(
        help_text="Plazo contado desde el día siguiente a la recepción."
    )
    tipo_dias = models.CharField(
        max_length=10, choices=TIPO_DIAS, default="HABILES",
        help_text="Hábiles: de lunes a viernes sin festivos de Colombia (términos legales, Ley 1755).",
    )
    dias_alerta = models.PositiveIntegerField(
        default=3,
        help_text="Días restantes a partir de los cuales el semáforo se muestra amarillo.",
    )
    activa = models.BooleanField(default=True)
    prioridad = models.PositiveSmallIntegerField(
        default=100,
        help_text="Una regla con menor número tiene precedencia si hay varias coincidencias.",
    )

    class Meta:
        verbose_name = "Regla de alerta"
        verbose_name_plural = "Reglas de alertas"
        ordering = ["prioridad", "nombre"]

    def __str__(self):
        return self.nombre


class Alerta(models.Model):
    ESTADO = (
        ("ACTIVA", "Activa"),
        ("ATENDIDA", "Atendida"),
        ("CANCELADA", "Cancelada"),
    )
    COLOR = (
        ("VERDE", "Verde"),
        ("AMARILLO", "Amarillo"),
        ("ROJO", "Rojo"),
        ("GRIS", "Gris"),
    )

    comunicacion = models.ForeignKey(
        "Comunicacion", on_delete=models.CASCADE, related_name="alertas"
    )
    regla = models.ForeignKey(
        ReglaAlerta, on_delete=models.PROTECT, related_name="alertas"
    )
    fecha_vencimiento = models.DateField(db_index=True)
    estado = models.CharField(max_length=10, choices=ESTADO, default="ACTIVA", db_index=True)
    observaciones = models.TextField(blank=True)
    # Cuándo se atendió (respuesta firmada): sirve para medir el cumplimiento.
    fecha_atencion = models.DateTimeField(null=True, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Alerta"
        verbose_name_plural = "Alertas"
        ordering = ["fecha_vencimiento", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["comunicacion", "regla"], name="alerta_unica_por_regla_y_comunicacion"
            )
        ]

    def __str__(self):
        return f"{self.regla.nombre}: {self.comunicacion}"

    @property
    def dias_restantes(self):
        """Días que faltan para el vencimiento, en la misma unidad de la regla."""
        hoy = timezone.localdate()
        if self.regla.tipo_dias == "HABILES":
            from .festivos import dias_habiles_entre

            return dias_habiles_entre(hoy, self.fecha_vencimiento)
        return (self.fecha_vencimiento - hoy).days

    @property
    def atendida_a_tiempo(self):
        if self.estado != "ATENDIDA" or not self.fecha_atencion:
            return None
        return timezone.localdate(self.fecha_atencion) <= self.fecha_vencimiento

    @property
    def color_semaforo(self):
        """Color calculado al consultar la alerta, por lo que nunca queda desactualizado."""
        if self.estado != "ACTIVA":
            return "GRIS"
        if self.dias_restantes <= 0:
            return "ROJO"
        if self.dias_restantes <= self.regla.dias_alerta:
            return "AMARILLO"
        return "VERDE"

class Comunicacion(models.Model):

    TIPO = (
        ("ENTRADA", "Entrada"),
        ("SALIDA", "Salida"),
    )

    ESTADO = (
        ("NUEVO", "Nuevo"),
        ("RADICADO", "Radicado"),
        ("DELEGADO", "Delegado"),
        ("EN_PROCESO", "En Proceso"),
        ("FINALIZADO", "Finalizado"),
    )

    PRIORIDAD = (
        ("BAJA", "Baja"),
        ("NORMAL", "Normal"),
        ("ALTA", "Alta"),
        ("URGENTE", "Urgente"),
    )

    tipo = models.CharField(
        max_length=20,
        choices=TIPO
    )

    radicado = models.CharField(
        max_length=30,
        unique=True,
        blank=True,
        null=True,
        db_index=True
    )

    consecutivo = models.CharField(
        max_length=30,
        unique=True,
        blank=True,
        null=True,
        db_index=True
    )

    fecha = models.DateTimeField(
        verbose_name="Fecha del correo"
    )

    fecha_recepcion = models.DateTimeField(
        auto_now_add=True
    )

    remitente = models.CharField(max_length=250)

    destinatarios = models.TextField(blank=True)

    copia = models.TextField(blank=True)

    asunto = models.CharField(max_length=500)

    mensaje = models.TextField()

    referencia = models.CharField(
        max_length=100,
        blank=True
    )

    responsable = models.ForeignKey(
        Responsable,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    # Área principal a cargo (además de, o en lugar de, una persona). Las
    # personas y áreas adicionales están en las asignaciones activas.
    area = models.ForeignKey(
        Area,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comunicaciones",
    )

    estado = models.CharField(
        max_length=20,
        choices=ESTADO,
        default="NUEVO",
        db_index=True
    )

    remitido_transaccion = models.BooleanField(
    default=False
)

    fecha_remision = models.DateTimeField(
    null=True,
    blank=True
)

    ESTADO_FLUJO = (
        ("ADMIN", "Administrador"),
        ("TRANSACCION", "Transacción"),
        ("FUNCIONARIO", "Funcionario"),
        ("FINALIZADO", "Finalizado"),
    )

    estado_flujo = models.CharField(
        max_length=20,
        choices=ESTADO_FLUJO,
        default="ADMIN",
        db_index=True,
    )

    prioridad = models.CharField(
        max_length=20,
        choices=PRIORIDAD,
        default="NORMAL"
    )

    usuario = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    observaciones = models.TextField(blank=True)

    gmail_id = models.CharField(
        max_length=200,
        blank=True,
        db_index=True
    )

    thread_id = models.CharField(
        max_length=200,
        blank=True,
        db_index=True
    )

    tiene_adjuntos = models.BooleanField(default=False)

    # Correo automático del sistema (p. ej. aviso de delegación) que Gmail
    # devuelve en "Enviados". No es una comunicación oficial de salida: no
    # lleva consecutivo ni se muestra en Salidas.
    es_aviso_sistema = models.BooleanField(default=False, db_index=True)

    es_leido = models.BooleanField(default=False)

    es_archivado = models.BooleanField(default=False)

    etiqueta = models.CharField(
        max_length=100,
        blank=True
    )

    fecha_creacion = models.DateTimeField(auto_now_add=True)

    fecha_actualizacion = models.DateTimeField(auto_now=True)
    evidencia = models.FileField(
    upload_to="evidencias/",
    blank=True,
    null=True,
    verbose_name="PDF Evidencia"
)
    drive_file_id = models.CharField(
    max_length=200,
    blank=True,
    null=True,
    db_index=True,
    verbose_name="ID archivo Google Drive"
)

    drive_url = models.URLField(
    max_length=200,
    blank=True,
    null=True,
    verbose_name="URL Google Drive"
)

    drive_fecha_subida = models.DateTimeField(
    blank=True,
    null=True,
    verbose_name="Fecha subida a Drive"
)
    # Paquete .zip con el PDF del radicado y los adjuntos del correo (solo si
    # el correo trae adjuntos).
    paquete_zip = models.FileField(
        upload_to="paquetes/radicados/%Y/%m/",
        blank=True,
        null=True,
        verbose_name="Paquete ZIP (radicado + adjuntos)",
    )
    paquete_drive_url = models.URLField(
        max_length=300,
        blank=True,
        verbose_name="URL del paquete ZIP en Drive",
    )

    # ------------------------------------------------------
    # Seguridad (análisis de phishing / adjuntos maliciosos)
    # ------------------------------------------------------
    NIVEL_SEGURIDAD = (
        ("", "Sin analizar"),
        ("SEGURO", "Seguro"),
        ("SOSPECHOSO", "Sospechoso"),
        ("PELIGROSO", "Peligroso"),
    )
    ESTADO_SEGURIDAD = (
        ("", "Sin revisión"),
        ("CUARENTENA", "En cuarentena"),
        ("LIBERADO", "Liberado por Administrador"),
        ("AMENAZA", "Amenaza confirmada"),
    )
    # Estados en los que la comunicación queda bloqueada: no se delega, no se
    # empaquetan ni se entregan sus adjuntos.
    ESTADOS_BLOQUEADOS = ("CUARENTENA", "AMENAZA")

    seguridad_nivel = models.CharField(
        max_length=12, choices=NIVEL_SEGURIDAD, blank=True, default="", db_index=True,
        verbose_name="Nivel de riesgo",
    )
    seguridad_puntaje = models.PositiveSmallIntegerField(default=0, verbose_name="Puntaje de riesgo")
    seguridad_senales = models.JSONField(default=list, blank=True, verbose_name="Señales detectadas")
    seguridad_estado = models.CharField(
        max_length=12, choices=ESTADO_SEGURIDAD, blank=True, default="", db_index=True,
        verbose_name="Revisión de seguridad",
    )
    seguridad_revisado_por = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="revisiones_seguridad",
    )
    seguridad_fecha_revision = models.DateTimeField(null=True, blank=True)
    seguridad_observacion = models.TextField(blank=True)

    # Filtro de delegación que impidió la delegación automática (vacío si ninguno).
    filtro_aplicado = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        verbose_name = "Comunicación"
        verbose_name_plural = "Comunicaciones"
        ordering = ["-fecha"]

    def __str__(self):
        return f"{self.asunto}"

    # ------------------------------------------------------
    # A quién está delegada (personas y áreas)
    # ------------------------------------------------------

    @property
    def tiene_delegacion(self):
        return bool(self.responsable_id or self.area_id)

    @property
    def bloqueada_por_seguridad(self):
        return self.seguridad_estado in self.ESTADOS_BLOQUEADOS

    @property
    def requiere_revision_seguridad(self):
        """Sospechosa o en cuarentena y aún sin decisión del Administrador."""
        return self.seguridad_estado == "CUARENTENA" or (
            self.seguridad_nivel == "SOSPECHOSO" and not self.seguridad_estado
        )

    def delegados(self):
        """(personas, areas) a cargo: el principal y las asignaciones activas.

        Usa self.asignaciones.all() para aprovechar prefetch_related.
        """
        personas, areas = [], []
        if self.responsable_id:
            personas.append(self.responsable)
        if self.area_id:
            areas.append(self.area)
        for asignacion in self.asignaciones.all():
            if not asignacion.activa:
                continue
            if asignacion.responsable_id and all(p.id != asignacion.responsable_id for p in personas):
                personas.append(asignacion.responsable)
            if asignacion.area_id and all(a.id != asignacion.area_id for a in areas):
                areas.append(asignacion.area)
        return personas, areas

    def delegado_a_texto(self):
        personas, areas = self.delegados()
        return ", ".join([p.nombre for p in personas] + [f"Área {a.nombre}" for a in areas])

    def estado_logico_display(self):
        historial = self.historial_set.order_by("-fecha").first()
        if historial and historial.accion == "Remitido a Transaccion":
            return "Remitido a Transacción"
        if self.tiene_delegacion and self.estado == "DELEGADO":
            return "Delegado a responsable"
        return self.get_estado_display()

class Adjunto(models.Model):

    comunicacion = models.ForeignKey(
        Comunicacion,
        on_delete=models.CASCADE,
        related_name="adjuntos"
    )

    nombre = models.CharField(max_length=250)

    archivo = models.FileField(
        upload_to="adjuntos/%Y/%m/"
    )

    tamano = models.PositiveIntegerField()

    tipo = models.CharField(max_length=100)

    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Adjunto"
        verbose_name_plural = "Adjuntos"

    def __str__(self):
        return self.nombre

class Historial(models.Model):

    comunicacion = models.ForeignKey(
        Comunicacion,
        on_delete=models.CASCADE
    )

    usuario = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True
    )

    accion = models.CharField(max_length=200)

    descripcion = models.TextField(blank=True)

    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Historial"
        verbose_name_plural = "Historial"
        ordering = ["-fecha"]

    def __str__(self):
        return self.accion


class ComunicacionObservacion(models.Model):
    ESTADOS = (
        ("ABIERTA", "Abierta"),
        ("CERRADA", "Cerrada"),
    )
    comunicacion = models.ForeignKey(
        Comunicacion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="observaciones_registro",
    )
    consecutivo = models.ForeignKey(
        "Consecutivo",
        on_delete=models.CASCADE,
        related_name="observaciones_registro",
        null=True,
        blank=True,
    )
    usuario = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comunicaciones_observaciones",
    )
    texto = models.TextField(blank=True)
    estado = models.CharField(max_length=10, choices=ESTADOS, default="ABIERTA")
    cerrada_por = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="observaciones_cerradas",
    )
    fecha_cierre = models.DateTimeField(null=True, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "comunicaciones_observaciones"
        verbose_name = "Observación de comunicación"
        verbose_name_plural = "Observaciones de comunicaciones"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"Observación de {self.consecutivo or self.comunicacion}"


class Consecutivo(models.Model):

    ESTADOS_FLUJO = (
        ("BORRADOR", "Borrador"),
        ("EN_TRAMITE", "En trámite"),
        ("AUTORIZADO", "Autorizado y firmado"),
    )

    ARCHIVADO = (
        ("SI", "SI"),
        ("NO", "NO"),
    )

    consecutivo = models.CharField(
    max_length=20,
    unique=True,
    editable=False,
    verbose_name="Consecutivo"
    )

    comunicacion = models.ForeignKey(
        Comunicacion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="consecutivos_relacionados",
        verbose_name="Entrada asociada",
    )

    fecha = models.DateField(
        verbose_name="Fecha"
    )

    dirigido_a = models.CharField(
        max_length=300,
        verbose_name="Dirigido a"
    )

    asunto = models.CharField(
        max_length=500
    )

    funcionario_responsable = models.CharField(
        max_length=200
    )

    caso_aranda = models.CharField(
        max_length=200,
        blank=True
    )

    observaciones = models.TextField(
        blank=True
    )

    fecha_envio = models.DateField(
        null=True,
        blank=True
    )

    # Envío por correo del documento firmado (al remitente si es respuesta,
    # o a quien se dirige si se generó desde cero).
    correo_destinatario = models.EmailField(
        blank=True,
        verbose_name="Correo del destinatario",
    )
    enviar_correo = models.BooleanField(
        default=False,
        verbose_name="Enviar por correo al firmar",
    )

    tipo_archivo = models.CharField(
        max_length=150,
        verbose_name="Tipo Archivo / TRD"
    )

    ubicacion = models.CharField(
        max_length=300,
        verbose_name="Ubicación (Carpeta Archivo)"
    )

    archivado = models.CharField(
        max_length=2,
        choices=ARCHIVADO,
        default="NO"
    )

    usuario = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="consecutivos"
    )

    fecha_creacion = models.DateTimeField(
        auto_now_add=True
    )

    fecha_actualizacion = models.DateTimeField(
        auto_now=True
    )

    documento = models.FileField(
        upload_to="consecutivos_pdf/%Y/%m/",
        blank=True,
        null=True,
        verbose_name="Documento firmado",
    )

    firma_x = models.FloatField(default=0.5)
    firma_y = models.FloatField(default=0.5)
    estado_flujo = models.CharField(
        max_length=15, choices=ESTADOS_FLUJO, default="BORRADOR",
    )
    firmado_por = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="consecutivos_firmados",
    )
    fecha_firma = models.DateTimeField(null=True, blank=True)

    # Paquete .zip con el PDF firmado y los anexos del consecutivo (solo si
    # el consecutivo lleva anexos).
    paquete_zip = models.FileField(
        upload_to="paquetes/consecutivos/%Y/%m/",
        blank=True,
        null=True,
        verbose_name="Paquete ZIP (consecutivo + anexos)",
    )
    paquete_drive_url = models.URLField(
        max_length=300,
        blank=True,
        verbose_name="URL del paquete ZIP en Drive",
    )

    class Meta:

        verbose_name = "Consecutivo"
        verbose_name_plural = "Consecutivos"

        ordering = [
            "-fecha",
            "-id"
        ]

        
    def __str__(self):

        return self.consecutivo


class AdjuntoConsecutivo(models.Model):
    """Anexo que acompaña a un consecutivo (se envía y se empaqueta con él)."""

    consecutivo = models.ForeignKey(
        Consecutivo,
        on_delete=models.CASCADE,
        related_name="adjuntos",
    )
    nombre = models.CharField(max_length=250)
    archivo = models.FileField(upload_to="adjuntos_consecutivos/%Y/%m/")
    tamano = models.PositiveIntegerField(default=0)
    tipo = models.CharField(max_length=100, blank=True)
    usuario = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="adjuntos_consecutivos",
    )
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Anexo de consecutivo"
        verbose_name_plural = "Anexos de consecutivos"
        ordering = ["id"]

    def __str__(self):
        return self.nombre

class Asignacion(models.Model):

    comunicacion = models.ForeignKey(
        Comunicacion,
        on_delete=models.CASCADE,
        related_name="asignaciones"
    )

    # Una asignación es a una persona o a un área.
    responsable = models.ForeignKey(
        Responsable,
        on_delete=models.CASCADE,
        related_name="asignaciones",
        null=True,
        blank=True,
    )

    area = models.ForeignKey(
        Area,
        on_delete=models.PROTECT,
        related_name="asignaciones",
        null=True,
        blank=True,
    )

    usuario_asignador = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    fecha = models.DateTimeField(
        auto_now_add=True
    )

    activa = models.BooleanField(
        default=True
    )

    observaciones = models.TextField(
        blank=True
    )

    class Meta:
        ordering = ["-fecha"]

    def __str__(self):
        destino = self.responsable or (f"Área {self.area}" if self.area else "—")
        return f"{self.comunicacion} - {destino}"


class ConfiguracionSeguridad(models.Model):
    """Parámetros del análisis de seguridad, editables en la pantalla Seguridad.

    Hay una sola fila (pk=1). Si no existe, se usan los valores de settings.
    Los cambios aplican a los correos que lleguen después; los ya analizados
    conservan su resultado.
    """

    dominios_confianza = models.TextField(
        blank=True,
        verbose_name="Dominios de confianza",
        help_text="Uno por línea (o separados por coma). Incluye sus subdominios. "
                  "Son los dominios propios: se vigila que nadie los imite.",
    )
    bloqueados = models.TextField(
        blank=True,
        verbose_name="Dominios o correos bloqueados",
        help_text="Uno por línea. Un correo de estos remitentes queda en cuarentena. "
                  "Ejemplos: estafa.com o persona@gmail.com.",
    )
    palabras_sospechosas = models.TextField(
        blank=True,
        verbose_name="Palabras o frases sospechosas",
        help_text="Una por línea. Se suman a las frases de suplantación que ya trae el sistema "
                  "(+10 puntos cada una, máximo +30).",
    )
    umbral_sospechoso = models.PositiveSmallIntegerField(
        default=30, verbose_name="Puntaje para «sospechoso»",
        help_text="Desde este puntaje el correo se marca para revisión.",
    )
    umbral_peligroso = models.PositiveSmallIntegerField(
        default=60, verbose_name="Puntaje para «peligroso»",
        help_text="Desde este puntaje el correo queda en cuarentena.",
    )
    actualizado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuración de seguridad"
        verbose_name_plural = "Configuración de seguridad"

    def __str__(self):
        return "Configuración de seguridad"

    @staticmethod
    def lista(valor):
        """Texto con un elemento por línea o separado por comas -> lista sin vacíos ni repetidos."""
        vistos = []
        for parte in re.split(r"[\n,;]+", valor or ""):
            parte = parte.strip().lower()
            if parte and parte not in vistos:
                vistos.append(parte)
        return vistos
