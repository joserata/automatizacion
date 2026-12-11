"""Análisis de seguridad de los correos de entrada (phishing y adjuntos maliciosos).

Herramienta propia del sistema: no reemplaza el antivirus institucional, lo
complementa. No reconoce virus por firma; detecta los engaños y los patrones
con los que suelen llegar el phishing, los troyanos y el ransomware:

* Remitente: autenticación SPF/DKIM/DMARC, dominios que imitan a los de
  confianza, nombre visible engañoso, "Responder a" distinto.
* Contenido: frases típicas de suplantación y de robo de credenciales.
* Enlaces: texto que no coincide con el destino, IPs, acortadores, etc.
* Adjuntos: ejecutables (también disfrazados), macros de Office, PDF con
  JavaScript, comprimidos con contraseña, HTML de captura de credenciales.

Cada hallazgo es una "señal" con un peso. La suma da el puntaje (0-100) y el
nivel: SEGURO, SOSPECHOSO o PELIGROSO. Una señal crítica (p. ej. un
ejecutable) hace PELIGROSO el correo sin importar el puntaje. Un correo
PELIGROSO queda en cuarentena hasta que un Administrador decida.

Las funciones de análisis son puras (no tocan la base de datos) para poder
probarlas y ajustarlas con facilidad; analizar_comunicacion() es la que
guarda el resultado.
"""

import base64
import html as html_lib
import ipaddress
import logging
import re
import unicodedata
import zipfile
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from email.header import decode_header
from email.utils import getaddresses, parseaddr
from io import BytesIO
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# ==========================================================
# PARÁMETROS
# ==========================================================
# Los editables (dominios de confianza y bloqueados, palabras y umbrales) se
# guardan en ConfiguracionSeguridad y se cambian en la pantalla Seguridad.
# Las funciones de análisis los leen con config(): la configuración de la
# base de datos mientras corre analizar_comunicacion(), o la de settings
# fuera de ella (así las funciones puras se prueban sin base de datos).

@dataclass(frozen=True)
class Config:
    dominios_confianza: tuple = ()
    bloqueados: tuple = ()
    palabras: tuple = ()
    umbral_sospechoso: int = 30
    umbral_peligroso: int = 60


def _dominios_de_settings():
    configurados = getattr(settings, "SEGURIDAD_DOMINIOS_CONFIANZA", None) or ["unal.edu.co"]
    if isinstance(configurados, str):
        configurados = configurados.split(",")
    return tuple(d.strip().lower() for d in configurados if d.strip())


def config_de_settings():
    return Config(
        dominios_confianza=_dominios_de_settings(),
        umbral_sospechoso=getattr(settings, "SEGURIDAD_UMBRAL_SOSPECHOSO", 30),
        umbral_peligroso=getattr(settings, "SEGURIDAD_UMBRAL_PELIGROSO", 60),
    )


def config_de_bd():
    """Configuración guardada en pantalla; la de settings si aún no hay ninguna."""
    from .models import ConfiguracionSeguridad

    fila = ConfiguracionSeguridad.objects.filter(pk=1).first()
    if not fila:
        return config_de_settings()
    lista = ConfiguracionSeguridad.lista
    return Config(
        dominios_confianza=tuple(lista(fila.dominios_confianza)) or _dominios_de_settings(),
        bloqueados=tuple(lista(fila.bloqueados)),
        palabras=tuple(normalizar(p) for p in lista(fila.palabras_sospechosas)),
        umbral_sospechoso=fila.umbral_sospechoso,
        umbral_peligroso=fila.umbral_peligroso,
    )


_config_activa = ContextVar("config_seguridad", default=None)


def config():
    return _config_activa.get() or config_de_settings()


@contextmanager
def usar_config(valor):
    token = _config_activa.set(valor)
    try:
        yield valor
    finally:
        _config_activa.reset(token)

PROVEEDORES_GRATUITOS = {
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.es", "outlook.com", "outlook.es",
    "live.com", "msn.com", "yahoo.com", "yahoo.es", "ymail.com", "aol.com", "icloud.com",
    "me.com", "proton.me", "protonmail.com", "gmx.com", "mail.com", "zoho.com", "yandex.com",
}

# Palabras que, en el nombre visible, hacen pasar a alguien por la entidad,
# un banco o soporte técnico.
NOMBRES_INSTITUCIONALES = (
    "unal", "universidad nacional", "rector", "rectoria", "vicerrector", "decanatura",
    "decano", "secretaria general", "tesoreria", "nomina", "talento humano",
    "soporte", "mesa de ayuda", "help desk", "helpdesk", "administrador", "sistemas",
    "seguridad informatica", "dian", "banco", "bancolombia", "davivienda", "fiscalia",
    "policia", "procuraduria", "contraloria", "microsoft", "office 365", "google",
)

FRASES_PHISHING = (
    "verifique su cuenta", "verificar su cuenta", "valide su cuenta", "validar su cuenta",
    "confirme su contrasena", "confirmar su contrasena", "su contrasena expira",
    "su contrasena ha expirado", "actualice sus datos", "actualizar sus datos",
    "su cuenta sera suspendida", "su cuenta ha sido suspendida", "cuenta bloqueada",
    "acceso bloqueado", "buzon lleno", "su buzon esta lleno", "cuota de correo",
    "inicie sesion para", "haga clic aqui", "de clic aqui", "click aqui", "clic en el enlace",
    "datos bancarios", "numero de tarjeta", "codigo de seguridad", "clave dinamica",
    "transferencia urgente", "pago pendiente", "factura pendiente", "factura vencida",
    "ha ganado", "usted gano", "premio", "herencia", "bitcoin", "criptomoneda",
    "verify your account", "confirm your password", "password expires", "password expired",
    "unusual sign-in", "account suspended", "update your payment", "click here",
)
FRASES_URGENCIA = (
    "urgente", "inmediato", "inmediatamente", "en las proximas 24 horas", "24 horas",
    "ultimo aviso", "de lo contrario", "evite la suspension", "accion requerida",
)
PALABRAS_CLAVE = ("contrasena", "password", "clave", "credenciales", "usuario y clave")
PEDIDOS = ("ingrese", "envie", "envienos", "confirme", "actualice", "digite", "responda con")

ACORTADORES = {
    "bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "is.gd", "buff.ly", "cutt.ly",
    "rebrand.ly", "shorturl.at", "rb.gy", "tiny.cc", "s.id", "t.ly", "v.gd", "lnkd.in",
}

# Extensiones que nunca deberían llegar por correo.
EXTENSIONES_EJECUTABLES = {
    ".exe", ".bat", ".cmd", ".com", ".msi", ".msp", ".scr", ".pif", ".cpl", ".vbs", ".vbe",
    ".js", ".jse", ".wsf", ".wsh", ".ws", ".wsc", ".ps1", ".psm1", ".ps1xml", ".jar", ".lnk",
    ".reg", ".hta", ".dll", ".sys", ".msc", ".scf", ".sct", ".inf", ".chm", ".gadget",
    ".application", ".appx", ".appxbundle", ".msix", ".apk", ".xll", ".iso", ".img",
    ".vhd", ".vhdx", ".cab", ".one", ".onepkg", ".url", ".settingcontent-ms",
}
EXTENSIONES_MACROS = {
    ".docm", ".dotm", ".xlsm", ".xltm", ".xlam", ".pptm", ".potm", ".ppam", ".ppsm", ".sldm",
}
EXTENSIONES_OFFICE_XML = {".docx", ".dotx", ".xlsx", ".xltx", ".pptx", ".potx", ".ppsx"} | EXTENSIONES_MACROS
EXTENSIONES_OFFICE_OLE = {".doc", ".dot", ".xls", ".xlt", ".ppt", ".pot", ".pps"}
EXTENSIONES_HTML = {".html", ".htm", ".shtml", ".xhtml", ".svg", ".mht", ".mhtml"}
EXTENSIONES_COMPRIMIDOS_OPACOS = {
    ".rar", ".7z", ".gz", ".tgz", ".tar", ".bz2", ".xz", ".ace", ".arj", ".lzh", ".z",
}
# Extensiones "inocentes" que se usan para disfrazar un ejecutable.
EXTENSIONES_SENUELO = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".jpg", ".jpeg",
    ".png", ".gif", ".zip", ".rar", ".csv", ".rtf", ".odt", ".mp3", ".mp4",
}

MAXIMO_MIEMBROS_ZIP = 500
MAXIMO_BYTES_ANALIZADOS = 30 * 1024 * 1024


# ==========================================================
# UTILIDADES
# ==========================================================

def normalizar(texto):
    """Minúsculas y sin tildes, para comparar frases."""
    texto = unicodedata.normalize("NFKD", str(texto or "").lower())
    return "".join(c for c in texto if not unicodedata.combining(c))


def dominio_de(correo):
    correo = (correo or "").strip().lower().rstrip(">")
    return correo.rsplit("@", 1)[-1].strip(".") if "@" in correo else ""


def pertenece_a(dominio, base):
    """True si `dominio` es `base` o un subdominio suyo."""
    dominio, base = (dominio or "").lower(), (base or "").lower()
    return bool(base) and (dominio == base or dominio.endswith("." + base))


def dominios_confianza():
    """Dominios propios (los que se suelen suplantar)."""
    dominios = set(config().dominios_confianza)
    cuenta = dominio_de(getattr(settings, "GMAIL_ACCOUNT", ""))
    if cuenta and cuenta not in PROVEEDORES_GRATUITOS:
        dominios.add(cuenta)
    return dominios


def es_de_confianza(dominio):
    return any(pertenece_a(dominio, base) for base in dominios_confianza())


def bloqueo_de(correo):
    """La entrada de la lista de bloqueados que corresponde al remitente ("" si ninguna)."""
    correo = (correo or "").lower()
    dominio = dominio_de(correo)
    for entrada in config().bloqueados:
        if "@" in entrada:
            if correo == entrada:
                return entrada
        elif pertenece_a(dominio, entrada.lstrip("@.")):
            return entrada
    return ""


_HOMOGLIFOS = str.maketrans({"0": "o", "1": "l", "i": "l", "3": "e", "5": "s", "@": "a", "$": "s"})


def _esqueleto(dominio):
    """Forma "visual" del dominio: unaI.edu.co, una1.edu.co y unal.edu.co se ven igual."""
    dominio = unicodedata.normalize("NFKD", dominio.lower())
    dominio = "".join(c for c in dominio if not unicodedata.combining(c))
    dominio = dominio.replace("rn", "m").replace("vv", "w").replace("cl", "d")
    return dominio.translate(_HOMOGLIFOS)


def _distancia(a, b, tope=3):
    """Distancia de Levenshtein (corta en `tope` para no gastar de más)."""
    if abs(len(a) - len(b)) >= tope:
        return tope
    previa = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        actual = [i]
        for j, cb in enumerate(b, 1):
            actual.append(min(previa[j] + 1, actual[j - 1] + 1, previa[j - 1] + (ca != cb)))
        previa = actual
    return min(previa[-1], tope)


def dominio_imitado(dominio):
    """Devuelve el dominio de confianza que `dominio` imita, o "" si no imita ninguno."""
    dominio = (dominio or "").lower().strip(".")
    if not dominio:
        return ""
    for base in dominios_confianza():
        if pertenece_a(dominio, base):
            return ""
    for base in sorted(dominios_confianza()):
        # unal.edu.co.otro.com · unal.edu.co-seguro.net
        if re.search(rf"(^|[.-]){re.escape(base)}([.-]|$)", dominio):
            return base
        # unal-edu.co · unaI.edu.co · una1.edu.co · unal.edu.c0
        if _esqueleto(dominio.replace("-", ".")) == _esqueleto(base):
            return base
        # unall.edu.co · unl.edu.co · unal.edu.com · uanl.edu.co (misma cantidad de partes).
        # Cambiar una letra por otra NO cuenta (unab.edu.co y unad.edu.co son
        # universidades reales); las letras parecidas ya las cubre el esqueleto.
        partes = len(base.split("."))
        cola = ".".join(dominio.split(".")[-partes:])
        if cola != base and (_agrega_o_quita_una(cola, base) or _intercambia_dos(cola, base)):
            return base
    return ""


def _agrega_o_quita_una(a, b):
    return abs(len(a) - len(b)) == 1 and _distancia(a, b, tope=2) == 1


def _intercambia_dos(a, b):
    if len(a) != len(b):
        return False
    distintas = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    return (
        len(distintas) == 2 and distintas[1] == distintas[0] + 1
        and a[distintas[0]] == b[distintas[1]] and a[distintas[1]] == b[distintas[0]]
    )


def _decodificar(valor):
    partes = []
    for fragmento, charset in decode_header(valor or ""):
        if isinstance(fragmento, bytes):
            partes.append(fragmento.decode(charset or "utf-8", errors="replace"))
        else:
            partes.append(fragmento)
    return "".join(partes)


def _senal(codigo, categoria, peso, detalle, critica=False):
    return {"codigo": codigo, "categoria": categoria, "peso": peso, "detalle": detalle, "critica": critica}


# ==========================================================
# DATOS DEL CORREO DESDE GMAIL
# ==========================================================

def datos_desde_gmail(headers, payload):
    """Extrae del mensaje de Gmail lo que necesita el análisis."""
    def cabecera(nombre):
        return _decodificar(next(
            (h.get("value", "") for h in headers if h.get("name", "").lower() == nombre.lower()), ""
        ))

    texto, html = [], []
    pendientes = [payload]
    while pendientes:
        parte = pendientes.pop()
        pendientes.extend(parte.get("parts", []))
        if parte.get("filename"):
            continue
        data = parte.get("body", {}).get("data")
        if not data:
            continue
        try:
            contenido = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")
        except Exception:
            continue
        if parte.get("mimeType") == "text/plain":
            texto.append(contenido)
        elif parte.get("mimeType") == "text/html":
            html.append(contenido)

    return {
        "remitente": cabecera("From"),
        "responder_a": cabecera("Reply-To"),
        "return_path": cabecera("Return-Path"),
        "autenticacion": [
            h.get("value", "") for h in headers
            if h.get("name", "").lower() in ("authentication-results", "arc-authentication-results")
        ],
        "asunto": cabecera("Subject"),
        "texto": "\n".join(texto),
        "html": "\n".join(html),
    }


# ==========================================================
# ANÁLISIS: REMITENTE
# ==========================================================

def resultados_autenticacion(cabeceras):
    """{'spf': 'pass', 'dkim': 'fail', 'dmarc': 'pass'} (el primer resultado de cada uno)."""
    resultados = {}
    for valor in cabeceras or []:
        for mecanismo, resultado in re.findall(r"\b(spf|dkim|dmarc)=([a-z]+)", valor.lower()):
            resultados.setdefault(mecanismo, resultado)
    return resultados


def analizar_remitente(datos):
    senales = []
    nombre, correo = parseaddr(datos.get("remitente", ""))
    correo = correo.lower()
    dominio = dominio_de(correo)
    nombre_norm = normalizar(nombre)
    autenticacion = resultados_autenticacion(datos.get("autenticacion"))

    if autenticacion:
        senales.append(_senal(
            "autenticacion", "info", 0,
            " · ".join(f"{m.upper()}: {autenticacion.get(m, 'sin dato')}" for m in ("spf", "dkim", "dmarc")),
        ))
    if autenticacion.get("dmarc") == "fail":
        senales.append(_senal("dmarc_fallo", "remitente", 30,
                              f"El dominio {dominio or '(desconocido)'} no autoriza este envío (DMARC falló): "
                              "es probable que alguien se esté haciendo pasar por él."))
    if autenticacion.get("spf") in ("fail", "softfail"):
        senales.append(_senal("spf_fallo", "remitente", 20 if autenticacion["spf"] == "fail" else 10,
                              "El servidor que envió el correo no está autorizado por el dominio del remitente (SPF)."))
    if autenticacion.get("dkim") == "fail":
        senales.append(_senal("dkim_fallo", "remitente", 15,
                              "La firma digital del correo no es válida (DKIM): pudo ser alterado o falsificado."))

    bloqueo = bloqueo_de(correo)
    if bloqueo:
        senales.append(_senal("remitente_bloqueado", "remitente", 60,
                              f"El remitente {correo} está en la lista de bloqueados ({bloqueo}).",
                              critica=True))

    if dominio.startswith("xn--") or ".xn--" in dominio:
        senales.append(_senal("dominio_punycode", "remitente", 25,
                              f"El dominio {dominio} usa caracteres especiales para parecerse a otro (punycode)."))
    imitado = dominio_imitado(dominio)
    if imitado:
        senales.append(_senal("dominio_imitado", "remitente", 45,
                              f"El remitente {correo} usa un dominio parecido a {imitado}, pero no es {imitado}."))

    correo_en_nombre = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", nombre or "")
    if correo_en_nombre and correo_en_nombre.group(0).lower() != correo:
        senales.append(_senal("nombre_con_otro_correo", "remitente", 30,
                              f"El nombre visible muestra {correo_en_nombre.group(0)}, pero el correo real es {correo}."))

    if dominio in PROVEEDORES_GRATUITOS:
        palabra = next((p for p in NOMBRES_INSTITUCIONALES if re.search(rf"\b{re.escape(p)}\b", nombre_norm)), "")
        if palabra:
            senales.append(_senal("nombre_institucional_gratuito", "remitente", 25,
                                  f"El nombre visible \"{nombre}\" sugiere una entidad, pero el correo es de "
                                  f"una cuenta gratuita ({dominio})."))

    _, responder = parseaddr(datos.get("responder_a", ""))
    dominio_respuesta = dominio_de(responder)
    if dominio_respuesta and dominio and dominio_respuesta != dominio and not (
        es_de_confianza(dominio) and es_de_confianza(dominio_respuesta)
    ):
        senales.append(_senal("responder_a_distinto", "remitente", 15,
                              f"Las respuestas irían a {responder.lower()}, no al remitente {correo}."))

    if es_de_confianza(dominio) and (
        autenticacion.get("dmarc") == "pass"
        or (not autenticacion.get("dmarc") and autenticacion.get("dkim") == "pass")
    ):
        senales.append(_senal("dominio_confianza", "confianza", -20,
                              f"Remitente verificado de un dominio de confianza ({dominio})."))
    return senales


# ==========================================================
# ANÁLISIS: CONTENIDO
# ==========================================================

def _texto_plano(datos):
    texto = datos.get("texto") or ""
    if not texto.strip() and datos.get("html"):
        texto = re.sub(r"<(script|style)\b.*?</\1>", " ", datos["html"], flags=re.S | re.I)
        texto = html_lib.unescape(re.sub(r"<[^>]+>", " ", texto))
    return texto


def analizar_contenido(datos):
    senales = []
    contenido = normalizar(f"{datos.get('asunto', '')}\n{_texto_plano(datos)}")
    contenido = re.sub(r"\s+", " ", contenido)

    frases = [f for f in FRASES_PHISHING if f in contenido]
    if frases:
        senales.append(_senal("frases_phishing", "contenido", min(8 * len(frases), 30),
                              "Usa frases típicas de suplantación: " + ", ".join(f"\"{f}\"" for f in frases[:5]) + "."))
    urgencia = [f for f in FRASES_URGENCIA if f in contenido]
    if urgencia:
        senales.append(_senal("urgencia", "contenido", min(5 * len(urgencia), 10),
                              "Presiona con urgencia o amenazas: " + ", ".join(f"\"{f}\"" for f in urgencia[:4]) + "."))
    propias = [p for p in config().palabras if p and p in contenido]
    if propias:
        senales.append(_senal("palabras_configuradas", "contenido", min(10 * len(propias), 30),
                              "Contiene palabras marcadas como sospechosas por el Administrador: "
                              + ", ".join(f"\"{p}\"" for p in propias[:5]) + "."))
    if any(p in contenido for p in PALABRAS_CLAVE) and any(p in contenido for p in PEDIDOS):
        senales.append(_senal("pide_credenciales", "contenido", 20,
                              "Pide ingresar, confirmar o enviar contraseñas o credenciales."))
    return senales


# ==========================================================
# ANÁLISIS: ENLACES
# ==========================================================

_PATRON_A = re.compile(r"<a\b[^>]*?href\s*=\s*([\"'])(.*?)\1[^>]*>(.*?)</a>", re.S | re.I)
_PATRON_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"'()]+", re.I)
# El texto del enlace "parece una dirección" solo si todo él es una URL o un dominio.
_PATRON_DOMINIO_VISIBLE = re.compile(r"(?:https?://)?(?:www\.)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?:[/:?#]\S*)?/?", re.I)


def _host(url):
    url = url.strip()
    if url.lower().startswith("www."):
        url = "http://" + url
    try:
        partes = urlsplit(url)
        return (partes.hostname or "").lower(), partes
    except ValueError:
        return "", None


def _es_ip(host):
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def analizar_enlaces(datos):
    encontrados = {}

    def registrar(codigo, peso, detalle):
        # Una señal por tipo; se cuenta cuántos enlaces la tienen.
        if codigo in encontrados:
            encontrados[codigo]["veces"] += 1
        else:
            encontrados[codigo] = {"peso": peso, "detalle": detalle, "veces": 1}

    html = datos.get("html") or ""
    enlaces = [(html_lib.unescape(href), re.sub(r"<[^>]+>", "", html_lib.unescape(texto)).strip())
               for _, href, texto in _PATRON_A.findall(html)]
    enlaces += [(url, "") for url in _PATRON_URL.findall(_texto_plano(datos))]

    for href, texto in enlaces:
        esquema = href.split(":", 1)[0].lower().strip()
        if esquema in ("javascript", "data", "vbscript"):
            registrar("enlace_script", 30, f"Hay un enlace que ejecuta código ({esquema}:).")
            continue
        if esquema in ("mailto", "tel", "cid") or href.startswith("#"):
            continue
        host, partes = _host(href)
        if not host:
            continue
        if partes is not None and "@" in (partes.netloc or ""):
            registrar("enlace_con_arroba", 30,
                      f"Un enlace esconde su destino real con \"@\": lleva a {host}.")
        if _es_ip(host):
            registrar("enlace_ip", 25, f"Un enlace lleva a una dirección IP ({host}) en lugar de un sitio con nombre.")
        if host.startswith("xn--") or ".xn--" in host:
            registrar("enlace_punycode", 20, f"Un enlace lleva a un dominio con caracteres engañosos ({host}).")
        if host in ACORTADORES or host.removeprefix("www.") in ACORTADORES:
            registrar("enlace_acortado", 10, f"Usa enlaces acortados ({host}) que ocultan el destino.")
        imitado = dominio_imitado(host)
        if imitado:
            registrar("enlace_dominio_imitado", 40,
                      f"Un enlace lleva a {host}, que imita a {imitado}.")
        visible = _PATRON_DOMINIO_VISIBLE.fullmatch((texto or "").strip())
        if visible:
            dominio_visible = visible.group(1).lower().removeprefix("www.")
            destino = host.removeprefix("www.")
            if not (pertenece_a(destino, dominio_visible) or pertenece_a(dominio_visible, destino)):
                registrar("enlace_enganoso", 25,
                          f"Un enlace muestra \"{dominio_visible}\" pero en realidad lleva a {destino}.")

    if re.search(r"<form\b", html, re.I):
        registrar("formulario", 20, "El correo trae un formulario para escribir datos dentro del mensaje.")

    return [
        _senal(codigo, "enlaces", info["peso"],
               info["detalle"] + (f" ({info['veces']} enlaces)" if info["veces"] > 1 else ""))
        for codigo, info in encontrados.items()
    ]


# ==========================================================
# ANÁLISIS: ADJUNTOS
# ==========================================================

def _extensiones(nombre):
    return [s.lower() for s in PurePosixPath(nombre.strip()).suffixes]


def _tiene_macros_ole(contenido):
    """Documento Office antiguo (.doc/.xls) con proyecto de macros VBA."""
    return (
        b"_VBA_PROJECT" in contenido
        or "_VBA_PROJECT".encode("utf-16-le") in contenido
        or (b"VBA" in contenido and ("Macros".encode("utf-16-le") in contenido or b"Macros" in contenido))
    )


def _analizar_zip(nombre, contenido, es_office):
    """Señales de un .zip o de un documento Office moderno (que también es un zip)."""
    senales = []
    try:
        with zipfile.ZipFile(BytesIO(contenido)) as zf:
            miembros = zf.infolist()[:MAXIMO_MIEMBROS_ZIP]
            nombres = [m.filename for m in miembros]
            if es_office:
                if any(n.lower().endswith("vbaproject.bin") for n in nombres):
                    senales.append(_senal("macros", "adjuntos", 60,
                                          f"{nombre} contiene macros: es la forma más común de instalar ransomware.",
                                          critica=True))
                return senales
            if any(m.flag_bits & 0x1 for m in miembros):
                senales.append(_senal("zip_con_clave", "adjuntos", 40,
                                      f"{nombre} está protegido con contraseña: así se evita que los antivirus lo revisen."))
            peligrosos = [n for n in nombres if _extensiones(n) and _extensiones(n)[-1] in EXTENSIONES_EJECUTABLES]
            if peligrosos:
                senales.append(_senal("zip_con_ejecutable", "adjuntos", 60,
                                      f"{nombre} trae archivos ejecutables dentro: {', '.join(peligrosos[:3])}.",
                                      critica=True))
            con_macros = [n for n in nombres if _extensiones(n) and _extensiones(n)[-1] in EXTENSIONES_MACROS]
            if con_macros:
                senales.append(_senal("zip_con_macros", "adjuntos", 45,
                                      f"{nombre} trae documentos con macros: {', '.join(con_macros[:3])}."))
            anidados = [n for n in nombres if _extensiones(n) and _extensiones(n)[-1] in
                        ({".zip"} | EXTENSIONES_COMPRIMIDOS_OPACOS)]
            if anidados:
                senales.append(_senal("zip_anidado", "adjuntos", 10,
                                      f"{nombre} trae otros comprimidos dentro ({', '.join(anidados[:3])})."))
    except zipfile.BadZipFile:
        if es_office:
            senales.append(_senal("tipo_no_coincide", "adjuntos", 20,
                                  f"{nombre} dice ser un documento de Office, pero su contenido no lo es."))
    except Exception as error:
        logger.warning("No se pudo revisar el comprimido %s: %s", nombre, error)
    return senales


def analizar_adjunto(nombre, contenido=None):
    """Señales de un adjunto. Sin `contenido` solo se revisa el nombre."""
    senales = []
    nombre = nombre or "adjunto"
    if "‮" in nombre or "‭" in nombre:
        senales.append(_senal("nombre_invertido", "adjuntos", 60,
                              f"El nombre del archivo usa un carácter que invierte el texto para ocultar su "
                              f"extensión real ({nombre!r}).", critica=True))
        nombre = nombre.replace("‮", "").replace("‭", "")
    extensiones = _extensiones(nombre)
    extension = extensiones[-1] if extensiones else ""

    if extension in EXTENSIONES_EJECUTABLES:
        if len(extensiones) >= 2 and extensiones[-2] in EXTENSIONES_SENUELO:
            senales.append(_senal("doble_extension", "adjuntos", 70,
                                  f"{nombre} se disfraza de {extensiones[-2]} pero es {extension}: "
                                  "un ejecutable camuflado.", critica=True))
        else:
            senales.append(_senal("ejecutable", "adjuntos", 60,
                                  f"{nombre} es un archivo ejecutable o de instalación ({extension}).", critica=True))
    elif re.search(r"\s{5,}\.\w+$", nombre):
        senales.append(_senal("extension_oculta", "adjuntos", 40,
                              f"{nombre} esconde su extensión real con muchos espacios."))
    if extension in EXTENSIONES_MACROS:
        senales.append(_senal("macros", "adjuntos", 60,
                              f"{nombre} es un documento de Office con macros habilitadas.", critica=True))
    if extension in EXTENSIONES_HTML:
        senales.append(_senal("adjunto_html", "adjuntos", 35,
                              f"{nombre} es una página web adjunta: se usan para mostrar inicios de sesión falsos."))
    if extension in EXTENSIONES_COMPRIMIDOS_OPACOS:
        senales.append(_senal("comprimido_opaco", "adjuntos", 15,
                              f"{nombre} es un comprimido que el sistema no puede revisar por dentro ({extension})."))

    if not contenido:
        return senales
    contenido = contenido[:MAXIMO_BYTES_ANALIZADOS]
    inicio = contenido[:1024]

    if contenido.startswith(b"MZ") or contenido.startswith(b"\x7fELF"):
        if extension not in EXTENSIONES_EJECUTABLES:
            senales.append(_senal("ejecutable_disfrazado", "adjuntos", 70,
                                  f"{nombre} es en realidad un programa ejecutable, aunque su nombre diga {extension or 'otra cosa'}.",
                                  critica=True))
        return senales

    if extension == ".pdf":
        if b"%PDF" not in inicio:
            senales.append(_senal("tipo_no_coincide", "adjuntos", 20,
                                  f"{nombre} dice ser PDF, pero su contenido no lo es."))
        else:
            if b"/Launch" in contenido:
                senales.append(_senal("pdf_ejecuta", "adjuntos", 60,
                                      f"{nombre} intenta abrir programas al abrirse (/Launch).", critica=True))
            if b"/JavaScript" in contenido or re.search(rb"/JS\s*[(<\[]", contenido):
                senales.append(_senal("pdf_javascript", "adjuntos", 40,
                                      f"{nombre} trae código JavaScript dentro del PDF."))
            if b"/EmbeddedFile" in contenido:
                senales.append(_senal("pdf_archivo_incrustado", "adjuntos", 15,
                                      f"{nombre} trae otros archivos escondidos dentro del PDF."))

    es_office_xml = extension in EXTENSIONES_OFFICE_XML
    if contenido.startswith(b"PK\x03\x04") or es_office_xml or extension == ".zip":
        senales += _analizar_zip(nombre, contenido, es_office_xml)

    if contenido.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        if _tiene_macros_ole(contenido):
            senales.append(_senal("macros", "adjuntos", 60,
                                  f"{nombre} contiene macros: es la forma más común de instalar ransomware.",
                                  critica=True))
    elif extension in EXTENSIONES_OFFICE_OLE and contenido:
        senales.append(_senal("tipo_no_coincide", "adjuntos", 20,
                              f"{nombre} dice ser un documento de Office, pero su contenido no lo es."))

    if extension == ".rtf" or contenido.startswith(b"{\\rt"):
        if b"\\objdata" in contenido or b"\\objupdate" in contenido:
            senales.append(_senal("rtf_objeto", "adjuntos", 40,
                                  f"{nombre} trae objetos incrustados que se usan para explotar fallas de Office."))

    if extension in EXTENSIONES_HTML:
        texto = normalizar(contenido[:200_000].decode("utf-8", errors="ignore"))
        if "<form" in texto or "password" in texto or "contrasena" in texto:
            senales.append(_senal("html_formulario", "adjuntos", 25,
                                  f"{nombre} trae un formulario que pide datos o contraseñas."))
    return senales


def analizar_adjuntos(adjuntos):
    """adjuntos: [{"nombre": str, "contenido": bytes | None}]"""
    senales = []
    for adjunto in adjuntos:
        try:
            senales += analizar_adjunto(adjunto.get("nombre"), adjunto.get("contenido"))
        except Exception as error:
            logger.warning("No se pudo analizar el adjunto %s: %s", adjunto.get("nombre"), error)
            senales.append(_senal("adjunto_no_analizado", "adjuntos", 15,
                                  f"No se pudo revisar {adjunto.get('nombre')}."))
    return senales


# ==========================================================
# CLASIFICACIÓN
# ==========================================================

def clasificar(senales):
    """(puntaje 0-100, nivel) a partir de las señales."""
    puntaje = max(0, min(100, sum(s.get("peso", 0) for s in senales)))
    umbrales = config()
    if any(s.get("critica") for s in senales) or puntaje >= umbrales.umbral_peligroso:
        return puntaje, "PELIGROSO"
    if puntaje >= umbrales.umbral_sospechoso:
        return puntaje, "SOSPECHOSO"
    return puntaje, "SEGURO"


def analizar(datos, adjuntos=()):
    """Análisis completo. Devuelve {"puntaje", "nivel", "senales"}."""
    senales = (
        analizar_remitente(datos)
        + analizar_contenido(datos)
        + analizar_enlaces(datos)
        + analizar_adjuntos(adjuntos)
    )
    puntaje, nivel = clasificar(senales)
    return {"puntaje": puntaje, "nivel": nivel, "senales": senales}


# ==========================================================
# GUARDAR EL RESULTADO EN LA COMUNICACIÓN
# ==========================================================

def _adjuntos_de(comunicacion, nombres_en_correo=()):
    """Adjuntos descargados (con contenido) y los que aún no se bajan (solo nombre)."""
    adjuntos = []
    for adjunto in comunicacion.adjuntos.all():
        contenido = None
        if adjunto.archivo:
            try:
                with adjunto.archivo.open("rb") as origen:
                    contenido = origen.read(MAXIMO_BYTES_ANALIZADOS)
            except Exception as error:
                logger.warning("No se pudo leer el adjunto %s: %s", adjunto.nombre, error)
        adjuntos.append({"nombre": adjunto.nombre, "contenido": contenido})
    descargados = len(adjuntos)
    adjuntos += [{"nombre": n, "contenido": None} for n in list(nombres_en_correo)[descargados:]]
    return adjuntos


def _guardar(comunicacion, senales):
    from .models import Historial

    puntaje, nivel = clasificar(senales)
    anterior = comunicacion.seguridad_nivel
    comunicacion.seguridad_senales = senales
    comunicacion.seguridad_puntaje = puntaje
    comunicacion.seguridad_nivel = nivel
    campos = ["seguridad_senales", "seguridad_puntaje", "seguridad_nivel"]
    entra_en_cuarentena = nivel == "PELIGROSO" and not comunicacion.seguridad_estado
    if entra_en_cuarentena:
        comunicacion.seguridad_estado = "CUARENTENA"
        campos.append("seguridad_estado")
    comunicacion.save(update_fields=campos)

    if nivel != anterior:
        resumen = "; ".join(s["detalle"] for s in senales if s["peso"] > 0)[:1500]
        Historial.objects.create(
            comunicacion=comunicacion,
            accion="Analisis de seguridad",
            descripcion=f"Nivel: {comunicacion.get_seguridad_nivel_display()} ({puntaje}/100)"
                        + (f". {resumen}" if resumen else ""),
        )
    if entra_en_cuarentena:
        Historial.objects.create(
            comunicacion=comunicacion,
            accion="Puesto en cuarentena",
            descripcion="Bloqueado hasta que un Administrador lo revise: no se delega y sus adjuntos no se entregan.",
        )
        print("CORREO EN CUARENTENA:", comunicacion.id, comunicacion.asunto)
    return nivel


def analizar_comunicacion(comunicacion, headers, payload, nombres_adjuntos=()):
    """Analiza un correo recién sincronizado y guarda el resultado."""
    with usar_config(config_de_bd()):
        try:
            datos = datos_desde_gmail(headers, payload)
            resultado = analizar(datos, _adjuntos_de(comunicacion, nombres_adjuntos))
            senales = resultado["senales"]
        except Exception as error:
            logger.exception("Falló el análisis de seguridad de la comunicación %s", comunicacion.pk)
            senales = [_senal("analisis_fallido", "info", config().umbral_sospechoso,
                              f"No se pudo completar el análisis de seguridad ({error}); revíselo manualmente.")]
        return _guardar(comunicacion, senales)


def reanalizar_adjuntos(comunicacion):
    """Vuelve a revisar los adjuntos (p. ej. cuando se descargaron después)."""
    with usar_config(config_de_bd()):
        senales = [s for s in (comunicacion.seguridad_senales or []) if s.get("categoria") != "adjuntos"]
        senales += analizar_adjuntos(_adjuntos_de(comunicacion))
        return _guardar(comunicacion, senales)


def revision_registrada(comunicacion, usuario, estado, observacion):
    """Guarda la decisión del Administrador (no ejecuta efectos secundarios)."""
    comunicacion.seguridad_estado = estado
    comunicacion.seguridad_revisado_por = usuario
    comunicacion.seguridad_fecha_revision = timezone.now()
    comunicacion.seguridad_observacion = observacion
    comunicacion.save(update_fields=[
        "seguridad_estado", "seguridad_revisado_por", "seguridad_fecha_revision", "seguridad_observacion",
    ])


def senales_visibles(comunicacion):
    """Señales con peso (lo que se explica al Administrador), de mayor a menor."""
    return sorted(
        (s for s in (comunicacion.seguridad_senales or []) if s.get("peso", 0) != 0),
        key=lambda s: -s.get("peso", 0),
    )


def autenticacion_de(comunicacion):
    return next(
        (s["detalle"] for s in (comunicacion.seguridad_senales or []) if s.get("codigo") == "autenticacion"),
        "",
    )


# ==========================================================
# REPORTE
# ==========================================================

NOMBRES_SENALES = {
    "adjunto_html": "Adjunto HTML", "adjunto_no_analizado": "Adjunto que no se pudo revisar",
    "analisis_fallido": "Análisis fallido", "comprimido_opaco": "Comprimido que no se puede revisar",
    "dkim_fallo": "Firma DKIM inválida", "dmarc_fallo": "DMARC falló", "spf_fallo": "SPF falló",
    "doble_extension": "Doble extensión", "dominio_imitado": "Dominio que imita uno de confianza",
    "dominio_punycode": "Dominio con caracteres engañosos", "ejecutable": "Adjunto ejecutable",
    "ejecutable_disfrazado": "Ejecutable disfrazado", "extension_oculta": "Extensión oculta",
    "frases_phishing": "Frases de suplantación", "html_formulario": "Formulario que pide datos",
    "macros": "Macros de Office", "nombre_con_otro_correo": "Nombre visible con otro correo",
    "nombre_institucional_gratuito": "Se hace pasar por una entidad desde cuenta gratuita",
    "nombre_invertido": "Nombre de archivo invertido", "palabras_configuradas": "Palabras sospechosas configuradas",
    "pdf_archivo_incrustado": "PDF con archivo incrustado", "pdf_ejecuta": "PDF que ejecuta acciones",
    "pdf_javascript": "PDF con JavaScript", "pide_credenciales": "Pide contraseñas o credenciales",
    "remitente_bloqueado": "Remitente bloqueado", "responder_a_distinto": "Respuestas van a otro correo",
    "rtf_objeto": "RTF con objeto incrustado", "tipo_no_coincide": "El tipo real no coincide con la extensión",
    "urgencia": "Presión o urgencia", "zip_anidado": "Comprimido dentro de comprimido",
    "zip_con_clave": "Comprimido con contraseña", "zip_con_ejecutable": "Comprimido con ejecutable",
    "zip_con_macros": "Comprimido con macros",
    "enlace_acortado": "Enlace acortado", "enlace_con_arroba": "Enlace con @ engañosa",
    "enlace_dominio_imitado": "Enlace a dominio que imita uno de confianza",
    "enlace_enganoso": "Enlace cuyo texto no coincide con el destino", "enlace_ip": "Enlace a una IP",
    "enlace_punycode": "Enlace con caracteres engañosos", "enlace_script": "Enlace con código",
    "formulario": "Formulario dentro del correo",
}


def nombre_senal(codigo):
    return NOMBRES_SENALES.get(codigo) or (codigo or "").replace("_", " ").capitalize()
