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
    
    
class Regla(models.Model):
    palabra = models.CharField(max_length=100, unique=True)
    responsable = models.ForeignKey(
        Responsable,
        on_delete=models.CASCADE
    )
    activa = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Regla"
        verbose_name_plural = "Reglas"
        ordering = ["palabra"]

    def __str__(self):
        return self.palabra


class FiltroDelegacion(models.Model):
    palabra = models.CharField(max_length=100, unique=True)
    activo = models.BooleanField(default=True)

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
        help_text="Separe las expresiones que deben coincidir en el asunto con comas."
    )
    plazo_dias = models.PositiveIntegerField(
        help_text="Plazo en días calendario contado desde la recepción."
    )
    dias_prta = models.PositiveIntegerField(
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
        return (self.fecha_vencimiento - timezone.localdate()).days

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

    prioridad = models.CharField(
    max_length=20,
    choices=PRIORIDAD,
    default="NORMAL"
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
    class Meta:
        verbose_name = "Comunicación"
        verbose_name_plural = "Comunicaciones"
        ordering = ["-fecha"]

    def __str__(self):
        return f"{self.asunto}"

    def estado_logico_display(self):
        historial = self.historial_set.order_by("-fecha").first()
        if historial and historial.accion == "Remitido a Transaccion":
            return "Remitido a Transacción"
        if self.responsable_id and self.estado == "DELEGADO":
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
        upload_to="adjuntos/"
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

    class Meta:

        verbose_name = "Consecutivo"
        verbose_name_plural = "Consecutivos"

        ordering = [
            "-fecha",
            "-id"
        ]

        
    def __str__(self):

        return self.consecutivo
    
class Asignacion(models.Model):

    comunicacion = models.ForeignKey(
        Comunicacion,
        on_delete=models.CASCADE,
        related_name="asignaciones"
    )

    responsable = models.ForeignKey(
        Responsable,
        on_delete=models.CASCADE,
        related_name="asignaciones"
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
        return (
            f"{self.comunicacion} - "
            f"{self.responsable}"
        )
