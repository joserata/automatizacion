"""Texto "propio" de un correo, para comparar reglas, filtros y alertas.

Se quita lo que no escribió el remitente en este mensaje:

* El historial citado de una respuesta ("El lun., X escribió:", "On ... wrote:",
  "-----Mensaje original-----", bloque "De: / Enviado:" de Outlook, líneas que
  empiezan con ">").
* La firma (delimitador "-- " y firmas marcadas por Gmail).

En un **reenvío** (asunto "RV:", "Fwd:", "Reenviado:"…) el mensaje reenviado
es justamente el contenido que importa, así que se conserva; solo se quita la
firma de quien reenvía.
"""

import re

_PATRON_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)

_PREFIJO_REENVIO = re.compile(r"^\s*((re|rv|fw|fwd|tr|reenviado|enc)\s*:\s*)*(rv|fw|fwd|tr|reenviado|enc)\s*:", re.IGNORECASE)

# Líneas donde empieza el historial citado de una respuesta.
_INICIO_CITA = [
    re.compile(r"^\s*(el|on)\s.{0,200}(escribi[oó]|wrote)\s*:\s*$", re.IGNORECASE),
    re.compile(r"^\s*-{2,}\s*(mensaje original|original message)\s*-{2,}", re.IGNORECASE),
    re.compile(r"^\s*_{5,}\s*$"),  # separador de Outlook antes de "De: / Enviado:"
    re.compile(r"^\s*(de|from)\s*:.*$", re.IGNORECASE),
]
_ENVIADO = re.compile(r"^\s*(enviado|sent|fecha|date)\s*:", re.IGNORECASE)
_FIRMA = re.compile(r"^--\s*$")

# Clases/ids de HTML con citas o firmas (Gmail, Outlook, Yahoo, Apple Mail).
_SELECTORES_CITA = [
    ".gmail_quote", "blockquote", ".yahoo_quoted", "#divRplyFwdMsg",
    "#appendonsend", "[type=cite]",
]
_SELECTORES_FIRMA = [".gmail_signature", "[data-smartmail=gmail_signature]", "#Signature"]


def es_reenvio(asunto):
    return bool(_PREFIJO_REENVIO.match(asunto or ""))


def _quitar_html(mensaje, conservar_citas):
    from bs4 import BeautifulSoup

    sopa = BeautifulSoup(mensaje, "html.parser")
    for etiqueta in sopa(["style", "script", "head"]):
        etiqueta.decompose()
    for selector in _SELECTORES_FIRMA:
        for nodo in sopa.select(selector):
            nodo.decompose()
    if not conservar_citas:
        for selector in _SELECTORES_CITA:
            for nodo in sopa.select(selector):
                # En Outlook, todo lo que sigue a #divRplyFwdMsg es el historial.
                if selector in ("#divRplyFwdMsg", "#appendonsend"):
                    for hermano in list(nodo.find_next_siblings()):
                        hermano.decompose()
                nodo.decompose()
    return sopa.get_text("\n")


def _cortar_texto(texto, conservar_citas):
    lineas = texto.splitlines()
    resultado = []
    saltando_firma = False
    for indice, linea in enumerate(lineas):
        if saltando_firma:
            # En un reenvío, la firma de quien reenvía va antes del mensaje
            # reenviado: se salta hasta el encabezado de ese mensaje.
            if re.search(r"reenviado|forwarded", linea, re.IGNORECASE):
                saltando_firma = False
                resultado.append(linea)
            continue
        if _FIRMA.match(linea):
            if conservar_citas:
                saltando_firma = True
                continue
            break
        if not conservar_citas:
            if linea.lstrip().startswith(">"):
                continue
            if any(patron.match(linea) for patron in _INICIO_CITA[:3]):
                break
            # "De: ..." solo cuenta como historial si le sigue "Enviado:/Fecha:".
            if _INICIO_CITA[3].match(linea):
                siguientes = [l for l in lineas[indice + 1:indice + 4] if l.strip()]
                if siguientes and _ENVIADO.match(siguientes[0]):
                    break
        resultado.append(linea)
    return "\n".join(resultado)


def texto_propio(asunto, mensaje):
    """Asunto + cuerpo visible del correo sin citas (salvo reenvíos) ni firma."""
    mensaje = mensaje or ""
    reenvio = es_reenvio(asunto)
    if "<" in mensaje and ">" in mensaje:
        mensaje = _quitar_html(mensaje, conservar_citas=reenvio)
    mensaje = _cortar_texto(mensaje, conservar_citas=reenvio)
    texto = _PATRON_URL.sub(" ", f"{asunto or ''}\n{mensaje}")
    # Espacios y saltos de línea seguidos cuentan como uno: así una frase
    # partida en el HTML ("<b>derecho</b> de petición") sigue coincidiendo.
    return re.sub(r"\s+", " ", texto).strip()
