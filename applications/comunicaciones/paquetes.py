"""Paquetes .zip: documento principal + adjuntos.

* Radicado (entrada): RAD-AAAA-NNNNNN.zip con el PDF del radicado y los
  adjuntos que trajo el correo.
* Consecutivo (salida): N.1.014-NNNN-AA.zip con el PDF firmado y los anexos
  que cargó quien lo elaboró.

El paquete solo se crea cuando hay adjuntos: sin adjuntos basta con el PDF.
"""

import logging
import mimetypes
import re
import unicodedata
import zipfile
from io import BytesIO
from pathlib import Path

from django.core.files.base import ContentFile

logger = logging.getLogger(__name__)

# Anexos que los usuarios suben a un consecutivo.
TAMANO_MAXIMO_ANEXO = 20 * 1024 * 1024        # por archivo
TAMANO_MAXIMO_ANEXOS = 24 * 1024 * 1024       # todos juntos (límite de Gmail: 25 MB)
EXTENSIONES_BLOQUEADAS = {
    ".exe", ".bat", ".cmd", ".com", ".msi", ".scr", ".pif", ".cpl", ".vbs",
    ".vbe", ".js", ".jse", ".wsf", ".wsh", ".ps1", ".jar", ".lnk", ".reg", ".hta",
}


def nombre_seguro(nombre, por_defecto="archivo"):
    """Nombre de archivo sin rutas ni caracteres problemáticos (conserva tildes)."""
    # Se separa a mano (no con Path) para que "a:b.pdf" no se tome como la
    # unidad "a:" en Windows.
    nombre = re.split(r"[\\/]", str(nombre or ""))[-1]
    nombre = unicodedata.normalize("NFC", nombre).strip()
    nombre = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", nombre).strip(" .")
    return (nombre or por_defecto)[:200]


def validar_anexos(archivos, ya_cargados=0):
    """Devuelve la lista de errores de los anexos subidos ([] si todo está bien)."""
    errores = []
    total = ya_cargados
    for archivo in archivos:
        extension = Path(archivo.name).suffix.lower()
        if extension in EXTENSIONES_BLOQUEADAS:
            errores.append(f"{archivo.name}: no se permiten archivos {extension}.")
        if archivo.size > TAMANO_MAXIMO_ANEXO:
            errores.append(f"{archivo.name}: supera {TAMANO_MAXIMO_ANEXO // (1024 * 1024)} MB.")
        total += archivo.size
    if total > TAMANO_MAXIMO_ANEXOS:
        errores.append(
            f"Los anexos suman más de {TAMANO_MAXIMO_ANEXOS // (1024 * 1024)} MB, "
            "el máximo que admite el correo."
        )
    return errores


def tipo_mime(nombre, por_defecto="application/octet-stream"):
    return mimetypes.guess_type(nombre)[0] or por_defecto


def _nombres_unicos(nombres):
    """Evita que dos archivos con el mismo nombre se pisen dentro del zip."""
    usados = set()
    for nombre in nombres:
        base, extension = Path(nombre).stem, Path(nombre).suffix
        candidato, n = nombre, 2
        while candidato.lower() in usados:
            candidato = f"{base} ({n}){extension}"
            n += 1
        usados.add(candidato.lower())
        yield candidato


def construir_zip(principal, adjuntos):
    """Arma el zip en memoria.

    principal: (nombre, bytes) del PDF.
    adjuntos:  iterable de (nombre, campo FileField) de cada adjunto.
    Los adjuntos van en la carpeta "adjuntos/". Un adjunto que no se pueda
    leer no impide armar el paquete (queda registrado en el log).
    """
    salida = BytesIO()
    adjuntos = list(adjuntos)
    nombres = list(_nombres_unicos([nombre_seguro(n) for n, _ in adjuntos]))
    with zipfile.ZipFile(salida, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(nombre_seguro(principal[0]), principal[1])
        for nombre, (_, campo) in zip(nombres, adjuntos):
            try:
                with campo.open("rb") as origen:
                    zf.writestr(f"adjuntos/{nombre}", origen.read())
            except Exception:
                logger.exception("No se pudo agregar el adjunto %s al paquete", nombre)
    return salida.getvalue()


def _guardar_paquete(instancia, nombre_base, pdf_bytes, adjuntos):
    contenido = construir_zip((f"{nombre_base}.pdf", pdf_bytes), adjuntos)
    if instancia.paquete_zip:
        instancia.paquete_zip.delete(save=False)
    instancia.paquete_zip.save(f"{nombre_base}.zip", ContentFile(contenido), save=False)
    instancia.save(update_fields=["paquete_zip"])
    return instancia.paquete_zip.path


def crear_paquete_radicado(comunicacion, ruta_pdf):
    """Zip del radicado con sus adjuntos. Devuelve la ruta, o None si no hay adjuntos."""
    adjuntos = [(a.nombre, a.archivo) for a in comunicacion.adjuntos.all() if a.archivo]
    if not adjuntos or not comunicacion.radicado:
        return None
    return _guardar_paquete(
        comunicacion, nombre_seguro(comunicacion.radicado), Path(ruta_pdf).read_bytes(), adjuntos,
    )


def crear_paquete_consecutivo(consecutivo):
    """Zip del consecutivo firmado con sus anexos. None si no lleva anexos o PDF."""
    adjuntos = [(a.nombre, a.archivo) for a in consecutivo.adjuntos.all() if a.archivo]
    if not adjuntos or not consecutivo.documento:
        return None
    with consecutivo.documento.open("rb") as pdf:
        pdf_bytes = pdf.read()
    return _guardar_paquete(
        consecutivo, nombre_seguro(consecutivo.consecutivo.replace("/", "-")), pdf_bytes, adjuntos,
    )
