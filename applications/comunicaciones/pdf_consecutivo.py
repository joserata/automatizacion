"""Generación del PDF definitivo para consecutivos de consultores."""

from io import BytesIO
from pathlib import Path
from textwrap import wrap

from django.contrib.staticfiles import finders
from django.core.files.base import ContentFile
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas


def _texto(canvas_pdf, texto, x, y, ancho, interlineado=15):
    """Escribe texto conservando saltos de línea y devuelve la coordenada Y final."""
    caracteres = max(25, int(ancho / 5.6))
    for parrafo in (texto or "").splitlines() or [""]:
        lineas = wrap(parrafo, width=caracteres) or [""]
        for linea in lineas:
            canvas_pdf.drawString(x, y, linea)
            y -= interlineado
    return y


def generar_pdf_consecutivo(consecutivo, datos):
    """Crea y adjunta el PDF del consecutivo, con la firma de quien lo autoriza.

    La posición recibida está limitada al bloque de firma (valores entre 0 y 1),
    por lo que la firma nunca se puede salir de su área en el documento final.
    """
    archivo = BytesIO()
    ancho_pagina, alto_pagina = letter
    pdf = canvas.Canvas(archivo, pagesize=letter)
    margen = 72
    ancho_texto = ancho_pagina - (margen * 2)

    logo = finders.find("images/escudo_oficio.jpg")
    if logo:
        pdf.drawImage(logo, ancho_pagina - 290, alto_pagina - 115, width=210,
                      height=50, preserveAspectRatio=True, mask="auto")

    pdf.setFont("Helvetica", 10)
    pdf.drawString(margen, alto_pagina - 145, f"{datos['lugar_fecha']}, {datos['fecha']}")
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawRightString(ancho_pagina - margen, alto_pagina - 145, consecutivo.consecutivo)

    y = alto_pagina - 190
    pdf.setFont("Helvetica", 10)
    for linea in ("Señor(a)", datos["dirigido_a"], datos["cargo_destinatario"], datos["entidad_destinatario"]):
        if linea:
            pdf.setFont("Helvetica-Bold" if linea == datos["dirigido_a"] else "Helvetica", 10)
            pdf.drawString(margen, y, linea)
            y -= 15

    y -= 12
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(margen, y, "Asunto:")
    pdf.setFont("Helvetica", 10)
    pdf.drawString(margen + 43, y, datos["asunto"])
    y -= 32

    pdf.setFont("Helvetica", 10)
    y = _texto(pdf, datos["mensaje"], margen, y, ancho_texto)
    y -= 25

    # Deja una página nueva si el texto no permite una firma legible.
    if y < 185:
        pdf.showPage()
        y = alto_pagina - 110
        pdf.setFont("Helvetica", 10)

    pdf.drawString(margen, y, "Cordialmente,")
    bloque_y = y - 120
    # Firma de quien autoriza (cargada en "Mi firma"). Sin firma no se estampa
    # imagen: las vistas impiden firmar a quien no la ha cargado.
    from applications.usuarios.models import ruta_firma_de
    firma = ruta_firma_de(consecutivo.firmado_por)
    if firma:
        firma_x = min(1, max(0, float(consecutivo.firma_x)))
        firma_y = min(1, max(0, float(consecutivo.firma_y)))
        # Área de firma: 230 x 90 puntos. La imagen conserva sus proporciones.
        pdf.drawImage(
            firma,
            margen + (firma_x * 90),
            bloque_y + (firma_y * 25),
            width=140,
            height=65,
            preserveAspectRatio=True,
            anchor="sw",
            mask="auto",
        )

    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(margen, bloque_y - 12, datos["nombre_firmante"])
    pdf.setFont("Helvetica", 10)
    for linea in (datos["cargo_firmante"], datos["entidad_firmante"]):
        if linea:
            bloque_y -= 14
            pdf.drawString(margen, bloque_y - 12, linea)

    pdf.setFont("Helvetica", 8)
    pdf.drawString(margen, 42, f"Elaboró: {consecutivo.funcionario_responsable}")
    pdf.drawRightString(ancho_pagina - margen, 42, "Página 1 de 1")
    pdf.save()

    nombre = consecutivo.consecutivo.replace("/", "-")
    consecutivo.documento.save(f"{nombre}.pdf", ContentFile(archivo.getvalue()), save=False)
    consecutivo.save(update_fields=["documento", "fecha_actualizacion"])

    # Si lleva anexos, se empaqueta el PDF firmado con ellos en un .zip.
    from .paquetes import crear_paquete_consecutivo
    crear_paquete_consecutivo(consecutivo)
