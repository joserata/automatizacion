"""
Sincronización local de mensajes de Gmail con el modelo Comunicacion.

FUNCIONES PRINCIPALES
---------------------
1. Sincronizar mensajes de Gmail.
2. Registrar entradas y salidas.
3. Radicar automáticamente las entradas.
4. Delegar automáticamente según las reglas activas.
5. Actualizar la delegación si cambia una regla.
6. Generar PDF para entradas.
7. Generar consecutivo para salidas.
8. Generar PDF para salidas.
"""

import base64
import threading
from contextlib import contextmanager
import re
import unicodedata

from email.header import decode_header
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from .models import Comunicacion, FiltroDelegacion, Historial, Regla
from .numeracion import siguiente_consecutivo
from .pdf_service import generar_pdf


# ==========================================================
# GMAIL
# ==========================================================

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
]


class GmailSyncError(Exception):
    """
    Error controlado para mostrar mensajes claros
    en la interfaz de Django.
    """
    pass


# ==========================================================
# SERVICIO GMAIL
# ==========================================================

def _servicio_gmail():
    """
    Crea y devuelve el servicio autenticado de Gmail.
    """

    if getattr(settings, "EN_PRUEBAS", False):
        raise RuntimeError("Google deshabilitado durante las pruebas automáticas.")

    try:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

    except ImportError as error:

        raise GmailSyncError(
            "Faltan dependencias de Gmail. "
            "Instale las dependencias de requirements.txt."
        ) from error

    token = settings.GMAIL_TOKEN_FILE
    credentials_file = settings.GMAIL_CREDENTIALS_FILE

    credentials = None

    # ------------------------------------------------------
    # Cargar token existente
    # ------------------------------------------------------

    if token.exists():

        try:

            credentials = Credentials.from_authorized_user_file(
                token,
                SCOPES
            )

        except Exception:

            credentials = None

    # ------------------------------------------------------
    # Renovar token
    # ------------------------------------------------------

    if credentials and credentials.expired and credentials.refresh_token:

        try:

            credentials.refresh(Request())

        except RefreshError as error:

            # Google revoked or rejected the refresh token. Retrying it on
            # every synchronization would only return ``invalid_grant``.
            raise GmailSyncError(
                "La autorizacion de Gmail ya no es valida. "
                "Ejecute `python manage.py autorizar_gmail` y complete "
                "la autorizacion en el navegador."
            ) from error

        except Exception as error:

            raise GmailSyncError(
                "No fue posible renovar la autorizacion de Gmail. "
                "Ejecute `python manage.py autorizar_gmail` para "
                "autorizar la cuenta nuevamente."
            ) from error

    # ------------------------------------------------------
    # Solicitar autorización si no existe
    # ------------------------------------------------------

    if not credentials or not credentials.valid:

        if not credentials_file.exists():

            raise GmailSyncError(
                "Falta config/google_client_secret.json. "
                "Descargue el cliente OAuth de Google Cloud "
                "y guárdelo allí."
            )

        try:

            credentials = (
                InstalledAppFlow
                .from_client_secrets_file(
                    credentials_file,
                    SCOPES
                )
                .run_local_server(port=0)
            )

        except Exception as error:

            raise GmailSyncError(
                f"No fue posible autenticar Gmail: {error}"
            ) from error

    # ------------------------------------------------------
    # Guardar token
    # ------------------------------------------------------

    token.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    token.write_text(
        credentials.to_json(),
        encoding="utf-8"
    )

    # ------------------------------------------------------
    # Crear servicio
    # ------------------------------------------------------

    return build(
        "gmail",
        "v1",
        credentials=credentials,
        cache_discovery=False
    )


# ==========================================================
# ENVIAR DELEGACIÓN POR GMAIL
# ==========================================================

# Frase con la que empieza el correo de delegación. Sirve para reconocerlo
# cuando Gmail lo devuelve en "Enviados" (ver _es_aviso_delegacion).
MARCA_AVISO_DELEGACION = "Se le ha delegado una comunicación para su atención."


def _enviar_delegacion_gmail(servicio, comunicacion, responsable):
    """
    Envía al responsable el correo delegado.

    Se evita duplicar el envío consultando Historial.
    """

    if not responsable or not responsable.correo:
        print("NO SE PUEDE ENVIAR DELEGACION: responsable sin correo.")
        return False

    # ==========================================================
    # VERIFICAR SI YA SE ENVIÓ A ESTE RESPONSABLE
    # ==========================================================

    correo_ya_enviado = Historial.objects.filter(
        comunicacion=comunicacion,
        accion="Correo de delegacion enviado",
        descripcion__icontains=responsable.correo,
    ).exists()

    if correo_ya_enviado:
        print(
        "CORREO DE DELEGACION YA ENVIADO:",
        responsable.correo,
        )
        return False

    asunto = (
        f"[{comunicacion.radicado}] "
        f"{comunicacion.asunto or 'Comunicación delegada'}"
    )[:500]

    cuerpo = f"""
{MARCA_AVISO_DELEGACION}

RADICADO: {comunicacion.radicado or 'Pendiente'}
FECHA: {timezone.localtime(comunicacion.fecha).strftime('%Y-%m-%d %H:%M')}
REMITENTE: {comunicacion.remitente}
ASUNTO: {comunicacion.asunto}
REGLA / ETIQUETA: {comunicacion.etiqueta or 'N/A'}

------------------------------------------------------------
MENSAJE ORIGINAL
------------------------------------------------------------

{comunicacion.mensaje or '(Sin contenido)'}

------------------------------------------------------------
Este mensaje fue enviado automáticamente por el sistema de gestión.
""".strip()

    mensaje = EmailMessage()
    mensaje["To"] = responsable.correo
    mensaje["Subject"] = asunto
    mensaje.set_content(cuerpo)

    raw = base64.urlsafe_b64encode(
        mensaje.as_bytes()
    ).decode("utf-8")

    try:
        resultado = (
            servicio
            .users()
            .messages()
            .send(
                userId="me",
                body={"raw": raw},
            )
            .execute()
        )

        Historial.objects.create(
            comunicacion=comunicacion,
            accion="Correo de delegacion enviado",
            descripcion=(
                f"Enviado a: {responsable.nombre} "
                f"<{responsable.correo}> | "
                f"Gmail ID: {resultado.get('id', 'N/A')}"
            ),
        )

        print(
            "DELEGACION ENVIADA POR GMAIL:",
            responsable.correo,
        )
        return True

    except Exception as error:
        Historial.objects.create(
            comunicacion=comunicacion,
            accion="Error envio delegacion",
            descripcion=(
                f"Destinatario: {responsable.correo} | "
                f"Error: {error}"
            ),
        )

        print(
            "ERROR ENVIANDO DELEGACION:",
            error,
        )
        return False


# ==========================================================
# CABECERAS GMAIL
# ==========================================================

def _cabecera(headers, nombre):
    """
    Obtiene una cabecera de Gmail y la decodifica correctamente.
    """

    valor = next(
        (
            h.get("value", "")
            for h in headers
            if h.get("name", "").lower() == nombre.lower()
        ),
        ""
    )

    partes = decode_header(valor)

    resultado = []

    for fragmento, charset in partes:

        if isinstance(fragmento, bytes):

            resultado.append(
                fragmento.decode(
                    charset or "utf-8",
                    errors="replace"
                )
            )

        else:

            resultado.append(fragmento)

    return "".join(resultado)


# ==========================================================
# CUERPO DEL MENSAJE
# ==========================================================

def _cuerpo(payload):
    """
    Extrae el contenido texto/plain o text/html del correo.

    Devuelve:
        contenido
        tiene_adjuntos
    """

    partes = [payload]

    texto_plano = ""
    texto_html = ""

    tiene_adjuntos = False

    while partes:

        parte = partes.pop()

        # --------------------------------------------------
        # Adjuntos
        # --------------------------------------------------

        if parte.get("filename"):

            tiene_adjuntos = True

        # --------------------------------------------------
        # Subpartes
        # --------------------------------------------------

        partes.extend(
            parte.get("parts", [])
        )

        # --------------------------------------------------
        # Datos
        # --------------------------------------------------

        data = (
            parte
            .get("body", {})
            .get("data")
        )

        if not data:
            continue

        try:

            padding = "=" * (
                (-len(data)) % 4
            )

            contenido = (
                base64.urlsafe_b64decode(
                    data + padding
                )
                .decode(
                    "utf-8",
                    errors="replace"
                )
            )

        except Exception:

            continue

        mime_type = parte.get(
            "mimeType",
            ""
        )

        if mime_type == "text/plain":

            texto_plano += contenido

        elif mime_type == "text/html":

            texto_html += contenido

    return (
        texto_plano
        or texto_html
        or "(Mensaje sin contenido legible)"
    ), tiene_adjuntos


# ==========================================================
# GUARDAR MENSAJE
# ==========================================================

def _guardar_mensaje(servicio, resumen, tipo):
    """
    Descarga un mensaje de Gmail y lo guarda en Comunicacion.
    """

    mensaje = (
        servicio
        .users()
        .messages()
        .get(
            userId="me",
            id=resumen["id"],
            format="full",
        )
        .execute()
    )

    payload = mensaje.get(
        "payload",
        {}
    )

    headers = payload.get(
        "headers",
        []
    )

    # ------------------------------------------------------
    # Fecha
    # ------------------------------------------------------

    fecha_texto = _cabecera(
        headers,
        "Date"
    )

    try:

        fecha = parsedate_to_datetime(
            fecha_texto
        )

    except Exception:

        fecha = timezone.now()

    if timezone.is_naive(fecha):

        fecha = timezone.make_aware(
            fecha
        )

    # ------------------------------------------------------
    # Cuerpo
    # ------------------------------------------------------

    cuerpo, tiene_adjuntos = _cuerpo(
        payload
    )

    # ------------------------------------------------------
    # Datos
    # ------------------------------------------------------

    datos = {

        "tipo": tipo,

        "fecha": fecha,

        "remitente": _cabecera(
            headers,
            "From"
        ),

        "destinatarios": _cabecera(
            headers,
            "To"
        ),

        "copia": _cabecera(
            headers,
            "Cc"
        ),

        "asunto": _cabecera(
            headers,
            "Subject"
        )[:500],

        "mensaje": cuerpo,

        "gmail_id": mensaje["id"],

        "thread_id": mensaje.get(
            "threadId",
            ""
        ),

        "tiene_adjuntos": tiene_adjuntos,

        "es_leido": (
            "UNREAD"
            not in mensaje.get(
                "labelIds",
                []
            )
        ),
    }

    objeto, creado = (
        Comunicacion.objects
        .update_or_create(
            gmail_id=mensaje["id"],
            defaults=datos,
        )
    )

    return objeto, creado


# ==========================================================
# MENSAJES DE GMAIL
# ==========================================================

def _mensajes(servicio, etiqueta):
    """
    Obtiene los mensajes de Gmail correspondientes
    al día actual.

    etiqueta:
        INBOX
        SENT
    """

    pagina = None

    hoy = timezone.localdate()

    fecha_gmail = hoy.strftime(
        "%Y/%m/%d"
    )

    while True:

        parametros = {
            "userId": "me",
            "labelIds": [etiqueta],
            "q": f"after:{fecha_gmail}",
            "maxResults": 100,
        }

        if pagina:

            parametros["pageToken"] = pagina

        respuesta = (
            servicio
            .users()
            .messages()
            .list(**parametros)
            .execute()
        )

        yield from respuesta.get(
            "messages",
            []
        )

        pagina = respuesta.get(
            "nextPageToken"
        )

        if not pagina:

            return


# ==========================================================
# NORMALIZAR TEXTO
# ==========================================================

def _normalizar(texto):
    """
    Normaliza texto para comparar reglas.

    Ejemplo:

        Seguridad
        SEGURIDAD
        seguridad
        seguridád

    terminan siendo comparables.
    """

    if not texto:

        return ""

    texto = str(texto)

    return "".join(
        caracter
        for caracter in unicodedata.normalize(
            "NFD",
            texto.casefold()
        )
        if unicodedata.category(caracter) != "Mn"
    )


# ==========================================================
# BUSCAR REGLA
# ==========================================================

def _buscar_filtro_delegacion(comunicacion):
    contenido = _normalizar(
        f"{comunicacion.asunto}\n"
        f"{comunicacion.mensaje}"
    )

    filtros = FiltroDelegacion.objects.filter(activo=True).order_by("id")

    for filtro in filtros:
        palabra = _normalizar(filtro.palabra)
        if palabra and palabra in contenido:
            return filtro

    return None


def _buscar_regla(comunicacion):
    """
    Busca la primera regla activa que aparezca
    en asunto o cuerpo del mensaje.

    Las reglas vienen directamente de la BD.

    Ejemplo:

        red       -> Responsable 1
        soporte   -> Responsable 1
        seguridad -> Responsable 1
        web       -> Responsable 2
    """

    contenido = _normalizar(
        f"{comunicacion.asunto}\n"
        f"{comunicacion.mensaje}"
    )

    reglas = (
        Regla.objects
        .filter(activa=True)
        .select_related("responsable")
        .order_by("id")
    )

    for regla in reglas:

        responsable = regla.responsable

        if not responsable:
            continue

        if not responsable.activo:
            continue

        palabra = _normalizar(
            regla.palabra
        )

        if not palabra:
            continue

        # --------------------------------------------------
        # La palabra debe aparecer en el contenido.
        #
        # Se usa "in" y no igualdad porque:
        #
        # red
        #
        # también debe encontrar:
        #
        # redes
        # redacción sobre redes
        # Microsoft y sus redes
        # --------------------------------------------------

        if palabra in contenido:

            return regla

    return None


# ==========================================================
# RADICAR Y DELEGAR ENTRADA
# ==========================================================

# Acciones de Historial que marcan una delegación hecha a mano. Si existe
# alguna, la sincronización conserva el responsable elegido por el usuario.
ACCIONES_DELEGACION_MANUAL = ("Delegacion manual", "Reasignacion manual")


def _asignar_radicado(comunicacion):
    """Asigna el siguiente radicado del año (RAD-AAAA-NNNNNN) sin duplicados."""
    with transaction.atomic():
        anio = comunicacion.fecha.year
        ultimo_numero = 0
        for valor in (
            Comunicacion.objects
            .select_for_update()
            .filter(tipo="ENTRADA", radicado__startswith=f"RAD-{anio}-")
            .values_list("radicado", flat=True)
        ):
            coincidencia = re.search(r"(\d{6})$", valor or "")
            if coincidencia:
                ultimo_numero = max(ultimo_numero, int(coincidencia.group(1)))

        radicado = f"RAD-{anio}-{ultimo_numero + 1:06d}"
        comunicacion.radicado = radicado
        campos = ["radicado", "fecha_actualizacion"]
        if comunicacion.estado == "NUEVO":
            comunicacion.estado = "RADICADO"
            campos.append("estado")
        comunicacion.save(update_fields=campos)

    Historial.objects.create(
        comunicacion=comunicacion,
        accion="Radicado generado",
        descripcion=f"Radicado asignado: {radicado}",
    )
    print("RADICADO GENERADO:", radicado)
    return radicado


def _delegar_segun_regla(comunicacion, es_nuevo):
    """Delega automáticamente si una regla aplica (y ningún filtro lo impide)."""
    filtro = _buscar_filtro_delegacion(comunicacion)
    if filtro:
        print("DELEGACIÓN OMITIDA POR FILTRO:", filtro.palabra)
        return

    regla = _buscar_regla(comunicacion)
    if not regla:
        print("NO SE ENCONTRO REGLA ACTIVA: queda radicado sin asignar")
        return

    responsable = regla.responsable

    # Una delegación manual (bandeja de respuesta) tiene prioridad sobre la
    # regla: se conserva el responsable que el usuario eligió.
    if comunicacion.responsable_id and Historial.objects.filter(
        comunicacion=comunicacion,
        accion__in=ACCIONES_DELEGACION_MANUAL,
    ).exists():
        responsable = comunicacion.responsable
        print("DELEGACION MANUAL VIGENTE, SE CONSERVA:", responsable.nombre)

    print("REGLA:", regla.palabra)
    print("RESPONSABLE:", responsable.id, responsable.nombre, responsable.correo)

    if not responsable.activo:
        print("RESPONSABLE INACTIVO")
        return

    cambios = []
    if comunicacion.responsable_id != responsable.id:
        comunicacion.responsable = responsable
        cambios.append("responsable")
    if comunicacion.estado != "DELEGADO":
        comunicacion.estado = "DELEGADO"
        cambios.append("estado")
    if comunicacion.etiqueta != regla.palabra:
        comunicacion.etiqueta = regla.palabra
        cambios.append("etiqueta")

    if cambios:
        comunicacion.save(update_fields=cambios + ["fecha_actualizacion"])
        Historial.objects.create(
            comunicacion=comunicacion,
            accion="Delegacion automatica" if es_nuevo else "Delegacion automatica actualizada",
            descripcion=f"Regla: {regla.palabra} | Responsable: {responsable.nombre}",
        )
        print("DELEGACION APLICADA" if es_nuevo else "DELEGACION ACTUALIZADA")
    else:
        print("SIN CAMBIOS DE DELEGACION")

    # Envía el aviso solo si aún no se le envió a este responsable.
    try:
        _enviar_delegacion_gmail(_servicio_gmail(), comunicacion, responsable)
    except Exception as error:
        print("NO FUE POSIBLE ENVIAR DELEGACION:", error)


def _radicar_si_aplica(comunicacion):
    """
    Procesa una comunicación de entrada:

    1. Toda entrada recibe radicado (RAD-AAAA-NNNNNN).
    2. Si una regla aplica y ningún filtro lo impide, se delega
       automáticamente; si no, queda radicada y sin asignar.
    3. Se genera el PDF y se guarda en la carpeta "radicados" del Drive.

    Retorna:
        True  -> se creó un nuevo radicado
        False -> ya tenía radicado
    """

    if comunicacion.tipo != "ENTRADA":
        return False

    print("=" * 40)
    print("PROCESANDO ENTRADA")
    print("ID:", comunicacion.id)
    print("ASUNTO:", comunicacion.asunto)
    print("RADICADO:", comunicacion.radicado)
    print("========================================")

    es_nuevo = not comunicacion.radicado
    if es_nuevo:
        _asignar_radicado(comunicacion)

    _delegar_segun_regla(comunicacion, es_nuevo)

    print("GENERANDO PDF ENTRADA")
    generar_pdf(comunicacion)

    return es_nuevo


# ==========================================================
# CONSECUTIVO SALIDA
# ==========================================================

def _es_aviso_delegacion(comunicacion):
    """True si la salida es un correo de delegación enviado por el sistema."""
    if comunicacion.gmail_id and Historial.objects.filter(
        accion="Correo de delegacion enviado",
        descripcion__contains=f"Gmail ID: {comunicacion.gmail_id}",
    ).exists():
        return True
    return MARCA_AVISO_DELEGACION in (comunicacion.mensaje or "")


def _generar_consecutivo_salida(comunicacion):
    """
    Genera el consecutivo para una comunicación de salida.

    Formato:

        N.1.014-0001-26

        N.1.014-0002-26
        N.1.014-0003-26
        ...
    """

    # ------------------------------------------------------
    # Solo SALIDA
    # ------------------------------------------------------

    if comunicacion.tipo != "SALIDA":

        return False

    # ------------------------------------------------------
    # Avisos automáticos del sistema: no son salidas oficiales
    # ------------------------------------------------------

    if comunicacion.es_aviso_sistema:

        return False

    if _es_aviso_delegacion(comunicacion):

        comunicacion.es_aviso_sistema = True
        comunicacion.save(update_fields=["es_aviso_sistema"])
        print("AVISO DE DELEGACION: SIN CONSECUTIVO", comunicacion.id)
        return False

    # ------------------------------------------------------
    # Ya tiene consecutivo
    # ------------------------------------------------------

    if comunicacion.consecutivo:

        print(
            "SALIDA YA TIENE CONSECUTIVO:",
            comunicacion.consecutivo
        )

        # El PDF debe seguir generándose.
        generar_pdf(
            comunicacion
        )

        return False

    anio = comunicacion.fecha.year

    # ======================================================
    # Generar número
    # ======================================================

    with transaction.atomic():

        # Contador único compartido con las respuestas del formulario.
        numero = siguiente_consecutivo(anio, bloquear=True)

        comunicacion.consecutivo = (
            numero
        )

        comunicacion.save(
            update_fields=[
                "consecutivo",
                "fecha_actualizacion",
            ]
        )

    # ------------------------------------------------------
    # Historial
    # ------------------------------------------------------

    Historial.objects.create(
        comunicacion=comunicacion,
        accion="Consecutivo generado",
        descripcion=(
            f"Consecutivo asignado: {numero}"
        ),
    )

    print(
        "CONSECUTIVO GENERADO:",
        numero
    )

    # ------------------------------------------------------
    # PDF
    # ------------------------------------------------------

    print(
        "GENERANDO PDF SALIDA"
    )

    generar_pdf(
        comunicacion
    )

    return True


# ==========================================================
# SINCRONIZAR GMAIL
# ==========================================================

_sincronizacion_lock = threading.Lock()
_NOMBRE_BLOQUEO_MYSQL = "sges_sincronizar_gmail"


@contextmanager
def _bloqueo_entre_servidores(espera_segundos=60):
    """Bloqueo con nombre en MySQL (GET_LOCK) compartido por todos los procesos.

    Si hay dos servidores corriendo (dos terminales con runserver), cada uno
    tiene su propio hilo de sincronización; sin este bloqueo procesarían el
    mismo correo a la vez (registros y avisos duplicados).
    En otras bases de datos (p. ej. SQLite en pruebas) no aplica.
    """
    if connection.vendor != "mysql":
        yield True
        return

    with connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, %s)", [_NOMBRE_BLOQUEO_MYSQL, espera_segundos])
        obtenido = cursor.fetchone()[0] == 1
    try:
        yield obtenido
    finally:
        if obtenido:
            with connection.cursor() as cursor:
                cursor.execute("SELECT RELEASE_LOCK(%s)", [_NOMBRE_BLOQUEO_MYSQL])


def sincronizar_gmail():
    """Ejecuta la sincronización de a una a la vez.

    El hilo automático y el botón "Sincronizar Gmail" pueden coincidir, y
    puede haber más de un servidor corriendo; si sincronizaran en paralelo,
    un mismo correo se guardaría o notificaría dos veces.
    """
    with _sincronizacion_lock, _bloqueo_entre_servidores() as obtenido:
        if not obtenido:
            print("OTRA SINCRONIZACION EN CURSO: se omite esta ejecucion")
            return 0, 0
        return _sincronizar_gmail()


def _sincronizar_gmail():
    """
    Sincroniza Gmail con la base de datos.

    ENTRADA:
        Gmail INBOX
        ↓
        Comunicacion
        ↓
        Buscar Regla
        ↓
        Responsable
        ↓
        Radicado
        ↓
        Historial
        ↓
        PDF

    SALIDA:
        Gmail SENT
        ↓
        Comunicacion
        ↓
        Consecutivo
        ↓
        Historial
        ↓
        PDF

    Retorna:

        creados,
        actualizados
    """

    print("\n")
    print("==========================================")
    print("INICIANDO SINCRONIZACION GMAIL")
    print("==========================================")

    servicio = _servicio_gmail()

    inicio_hoy = (
        timezone.localtime()
        .replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
    )

    creados = 0
    actualizados = 0

    # ======================================================
    # ENTRADAS Y SALIDAS
    # ======================================================

    # Solo se sincroniza la bandeja de entrada. Las salidas oficiales son los
    # consecutivos (formulario / respuesta), no los correos de "Enviados":
    # ahí solo hay avisos de delegación y correos manuales, que no deben
    # recibir consecutivo, PDF ni subirse a la carpeta de consecutivos.
    for etiqueta, tipo in (
        ("INBOX", "ENTRADA"),
    ):

        print("\n")
        print("------------------------------------------")
        print(
            "PROCESANDO:",
            tipo
        )
        print("------------------------------------------")

        for resumen in _mensajes(
            servicio,
            etiqueta
        ):

            gmail_id = resumen["id"]

            # --------------------------------------------------
            # Buscar existente
            # --------------------------------------------------

            comunicacion = (
                Comunicacion.objects
                .filter(
                    gmail_id=gmail_id
                )
                .first()
            )

            # ==================================================
            # YA EXISTE
            # ==================================================

            if comunicacion:

                # ----------------------------------------------
                # Solo procesamos mensajes del día actual.
                # ----------------------------------------------

                if (
                    timezone.localtime(
                        comunicacion.fecha
                    )
                    < inicio_hoy
                ):

                    continue

                # ----------------------------------------------
                # ENTRADA
                # ----------------------------------------------

                if comunicacion.tipo == "ENTRADA":

                    _radicar_si_aplica(
                        comunicacion
                    )

                # ----------------------------------------------
                # SALIDA
                # ----------------------------------------------

                elif comunicacion.tipo == "SALIDA":

                    _generar_consecutivo_salida(
                        comunicacion
                    )

                actualizados += 1

                continue

            # ==================================================
            # NO EXISTE → CREAR
            # ==================================================

            comunicacion, creado = (
                _guardar_mensaje(
                    servicio,
                    resumen,
                    tipo
                )
            )

            # --------------------------------------------------
            # Validar fecha
            # --------------------------------------------------

            if (
                timezone.localtime(
                    comunicacion.fecha
                )
                < inicio_hoy
            ):

                continue

            # ==================================================
            # ENTRADA
            # ==================================================

            if comunicacion.tipo == "ENTRADA":

                _radicar_si_aplica(
                    comunicacion
                )

            # ==================================================
            # SALIDA
            # ==================================================

            elif comunicacion.tipo == "SALIDA":

                _generar_consecutivo_salida(
                    comunicacion
                )

            # --------------------------------------------------
            # Contadores
            # --------------------------------------------------

            if creado:

                creados += 1

            else:

                actualizados += 1

    # ======================================================
    # FINAL
    # ======================================================

    print("\n")
    print("==========================================")
    print("SINCRONIZACION TERMINADA")
    print("CREADOS:", creados)
    print("ACTUALIZADOS:", actualizados)
    print("==========================================")

    return creados, actualizados
