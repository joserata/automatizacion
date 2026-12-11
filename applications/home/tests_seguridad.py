import base64
import email
import email.policy
import shutil
import tempfile
import zipfile
from io import BytesIO
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Group, User
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.comunicaciones import seguridad, services
from applications.comunicaciones.models import (
    Adjunto, Asignacion, Comunicacion, Historial, Regla, Responsable,
)

_MEDIA = tempfile.mkdtemp(prefix="media_seguridad_")


def tearDownModule():
    shutil.rmtree(_MEDIA, ignore_errors=True)


def _zip(archivos, cifrado=False):
    salida = BytesIO()
    with zipfile.ZipFile(salida, "w") as zf:
        for nombre, datos in archivos.items():
            zf.writestr(nombre, datos)
    contenido = bytearray(salida.getvalue())
    if cifrado:
        # zipfile no escribe zips cifrados: se marca el bit "encriptado" en el
        # directorio central, que es lo que lee el análisis.
        posicion = contenido.find(b"PK\x01\x02")
        while posicion != -1:
            contenido[posicion + 8] |= 0x1
            posicion = contenido.find(b"PK\x01\x02", posicion + 4)
    return bytes(contenido)


def _datos(**extra):
    base = {"remitente": "", "responder_a": "", "autenticacion": [], "asunto": "", "texto": "", "html": ""}
    base.update(extra)
    return base


def _codigos(senales):
    return {s["codigo"] for s in senales}


AUTH_OK = ["mx.google.com; dkim=pass header.i=@unal.edu.co; spf=pass; dmarc=pass (p=REJECT)"]
AUTH_MAL = ["mx.google.com; dkim=fail; spf=fail smtp.mailfrom=x; dmarc=fail (p=REJECT)"]


@override_settings(SEGURIDAD_DOMINIOS_CONFIANZA="unal.edu.co", GMAIL_ACCOUNT="cuenta@unal.edu.co")
class AnalizadorTest(SimpleTestCase):

    # ---------- dominios ----------
    def test_detecta_dominios_que_imitan(self):
        for dominio in ("unal-edu.co", "unaI.edu.co", "una1.edu.co", "unal.edu.co.seguro.com",
                        "unall.edu.co", "unl.edu.co", "unal.edu.com", "uanl.edu.co"):
            with self.subTest(dominio=dominio):
                self.assertEqual(seguridad.dominio_imitado(dominio), "unal.edu.co")

    def test_no_confunde_dominios_legitimos(self):
        for dominio in ("unal.edu.co", "correo.unal.edu.co", "unab.edu.co", "unad.edu.co",
                        "comunal.edu.co", "udea.edu.co", "gmail.com", "uan.edu.co"):
            with self.subTest(dominio=dominio):
                self.assertEqual(seguridad.dominio_imitado(dominio), "")

    # ---------- correos completos ----------
    def test_correo_institucional_normal_es_seguro(self):
        resultado = seguridad.analizar(_datos(
            remitente="Decanatura <decanatura@unal.edu.co>", autenticacion=AUTH_OK,
            asunto="Solicitud de información", texto="Buenos días, adjunto la solicitud. Ver https://unal.edu.co/x",
        ))
        self.assertEqual(resultado["nivel"], "SEGURO")
        self.assertIn("dominio_confianza", _codigos(resultado["senales"]))
        self.assertEqual(resultado["puntaje"], 0)

    def test_ciudadano_con_gmail_es_seguro(self):
        resultado = seguridad.analizar(_datos(
            remitente="Pedro Pérez <pedro.perez@gmail.com>",
            autenticacion=["mx.google.com; dkim=pass; spf=pass; dmarc=pass"],
            asunto="Derecho de petición", texto="Solicito copia de mi certificado. Gracias.",
        ))
        self.assertEqual(resultado["nivel"], "SEGURO")

    def test_phishing_tipico_es_peligroso(self):
        resultado = seguridad.analizar(_datos(
            remitente="Mesa de Ayuda UNAL <soporte.unal2026@gmail.com>",
            asunto="Urgente: su buzón está lleno",
            html=('<p>Su buzón está lleno. Verifique su cuenta en las próximas 24 horas, '
                  'ingrese su contraseña aquí: <a href="http://198.51.100.7/login">www.unal.edu.co</a></p>'),
        ))
        codigos = _codigos(resultado["senales"])
        self.assertEqual(resultado["nivel"], "PELIGROSO")
        self.assertTrue({"nombre_institucional_gratuito", "frases_phishing", "pide_credenciales",
                         "enlace_ip", "enlace_enganoso"} <= codigos, codigos)

    def test_suplantacion_con_dmarc_fallido(self):
        resultado = seguridad.analizar(_datos(
            remitente="Rectoría <rectoria@unaI-edu.co>", autenticacion=AUTH_MAL, texto="Hola",
        ))
        self.assertEqual(resultado["nivel"], "PELIGROSO")
        self.assertTrue({"dmarc_fallo", "spf_fallo", "dominio_imitado"} <= _codigos(resultado["senales"]))

    def test_responder_a_otro_dominio_y_nombre_con_correo(self):
        senales = seguridad.analizar_remitente(_datos(
            remitente='"tesoreria@unal.edu.co" <pagos@otro.com>', responder_a="x@ladron.net",
        ))
        self.assertTrue({"nombre_con_otro_correo", "responder_a_distinto"} <= _codigos(senales))

    def test_texto_de_enlace_que_no_es_dominio_no_alerta(self):
        senales = seguridad.analizar_enlaces(_datos(
            html='<a href="https://encuestas.com/x">Ver en el portal.Gracias</a>'
                 '<a href="https://www.unal.edu.co/a">https://unal.edu.co</a>',
        ))
        self.assertNotIn("enlace_enganoso", _codigos(senales))

    def test_enlaces_acortados_script_y_arroba(self):
        senales = seguridad.analizar_enlaces(_datos(
            html='<a href="https://bit.ly/abc">aquí</a><a href="javascript:alert(1)">x</a>'
                 '<a href="http://unal.edu.co@malo.com/">clic</a><form action="x"></form>',
        ))
        self.assertTrue({"enlace_acortado", "enlace_script", "enlace_con_arroba", "formulario"} <= _codigos(senales))

    # ---------- adjuntos ----------
    def test_ejecutables_y_disfraces(self):
        casos = {
            ("factura.pdf.exe", None): "doble_extension",
            ("instalador.msi", None): "ejecutable",
            ("informe.pdf", b"MZ\x90\x00 programa"): "ejecutable_disfrazado",
            ("foto‮gpj.exe", None): "nombre_invertido",
        }
        for (nombre, contenido), codigo in casos.items():
            with self.subTest(nombre=nombre):
                senales = seguridad.analizar_adjunto(nombre, contenido)
                self.assertIn(codigo, _codigos(senales))
                self.assertEqual(seguridad.clasificar(senales)[1], "PELIGROSO")

    def test_macros_en_office_moderno_y_antiguo(self):
        docx = _zip({"word/document.xml": "<w/>", "word/vbaProject.bin": b"\x00"})
        self.assertIn("macros", _codigos(seguridad.analizar_adjunto("contrato.docx", docx)))
        self.assertIn("macros", _codigos(seguridad.analizar_adjunto("cuadro.xlsm", None)))
        ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 50 + "_VBA_PROJECT".encode("utf-16-le")
        self.assertIn("macros", _codigos(seguridad.analizar_adjunto("viejo.doc", ole)))

    def test_documentos_limpios_no_alertan(self):
        docx = _zip({"word/document.xml": "<w/>", "[Content_Types].xml": "<t/>"})
        self.assertEqual(seguridad.analizar_adjunto("contrato.docx", docx), [])
        self.assertEqual(seguridad.analizar_adjunto("oficio.pdf", b"%PDF-1.7\n1 0 obj << /Type /Page >>"), [])
        ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 200
        self.assertEqual(seguridad.analizar_adjunto("viejo.xls", ole), [])

    def test_pdf_con_javascript_y_launch(self):
        js = seguridad.analizar_adjunto("a.pdf", b"%PDF-1.4 /OpenAction << /S /JavaScript /JS (app.alert(1)) >>")
        self.assertIn("pdf_javascript", _codigos(js))
        self.assertEqual(seguridad.clasificar(js)[1], "SOSPECHOSO")
        launch = seguridad.analizar_adjunto("b.pdf", b"%PDF-1.4 << /S /Launch /F (cmd.exe) >>")
        self.assertEqual(seguridad.clasificar(launch)[1], "PELIGROSO")

    def test_zip_con_clave_y_con_ejecutable(self):
        cifrado = _zip({"documentos.pdf": b"%PDF"}, cifrado=True)
        self.assertIn("zip_con_clave", _codigos(seguridad.analizar_adjunto("soportes.zip", cifrado)))
        con_exe = _zip({"leeme.txt": "hola", "factura.exe": b"MZ"})
        self.assertIn("zip_con_ejecutable", _codigos(seguridad.analizar_adjunto("soportes.zip", con_exe)))

    def test_html_adjunto_con_formulario_es_peligroso(self):
        senales = seguridad.analizar_adjunto(
            "Factura.html", b"<html><form action='https://x'><input type=password></form></html>")
        self.assertEqual(seguridad.clasificar(senales)[1], "PELIGROSO")

    def test_tipo_que_no_coincide(self):
        self.assertIn("tipo_no_coincide", _codigos(seguridad.analizar_adjunto("oficio.pdf", b"hola, no soy un pdf")))

    def test_umbrales(self):
        self.assertEqual(seguridad.clasificar([{"peso": 29}])[1], "SEGURO")
        self.assertEqual(seguridad.clasificar([{"peso": 30}])[1], "SOSPECHOSO")
        self.assertEqual(seguridad.clasificar([{"peso": 60}])[1], "PELIGROSO")
        self.assertEqual(seguridad.clasificar([{"peso": 5, "critica": True}])[1], "PELIGROSO")
        self.assertEqual(seguridad.clasificar([{"peso": -20}]), (0, "SEGURO"))


# ==========================================================
# INTEGRACIÓN
# ==========================================================

def _payload(texto):
    return {
        "mimeType": "multipart/mixed",
        "parts": [{"mimeType": "text/plain", "body": {"data": base64.urlsafe_b64encode(texto.encode()).decode()}}],
    }


@override_settings(MEDIA_ROOT=_MEDIA, SEGURIDAD_DOMINIOS_CONFIANZA="unal.edu.co")
class FlujoCuarentenaTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("admin1", password="x")
        self.admin.groups.add(Group.objects.create(name="Administrador"))
        self.operador = User.objects.create_user("oper1", password="x")
        self.operador.groups.add(Group.objects.create(name="Operador"))
        self.responsable = Responsable.objects.create(nombre="Rosa", correo="rosa@x.com", dependencia="D")
        Regla.objects.create(palabra="factura", responsable=self.responsable)

    def _correo(self, **extra):
        datos = dict(tipo="ENTRADA", radicado="RAD-2026-700001", fecha=timezone.now(),
                     remitente="Cobros <cobros@gmail.com>", asunto="Factura pendiente", mensaje="Pague ya")
        datos.update(extra)
        return Comunicacion.objects.create(**datos)

    def _adjunto(self, c, nombre, contenido):
        adjunto = Adjunto(comunicacion=c, nombre=nombre, tamano=len(contenido), tipo="application/octet-stream")
        adjunto.archivo.save(nombre, ContentFile(contenido), save=True)
        return adjunto

    def _en_cuarentena(self):
        c = self._correo()
        self._adjunto(c, "factura.pdf.exe", b"MZ programa")
        seguridad.analizar_comunicacion(c, [{"name": "From", "value": c.remitente}], _payload("Pague ya"))
        c.refresh_from_db()
        return c

    def test_peligroso_queda_en_cuarentena_con_historial(self):
        c = self._en_cuarentena()
        self.assertEqual(c.seguridad_nivel, "PELIGROSO")
        self.assertEqual(c.seguridad_estado, "CUARENTENA")
        self.assertTrue(c.bloqueada_por_seguridad)
        acciones = set(c.historial_set.values_list("accion", flat=True))
        self.assertTrue({"Analisis de seguridad", "Puesto en cuarentena"} <= acciones)

    def test_correo_limpio_no_queda_bloqueado(self):
        c = self._correo(asunto="Solicitud", mensaje="Buenos días")
        self._adjunto(c, "oficio.pdf", b"%PDF-1.7 limpio")
        nivel = seguridad.analizar_comunicacion(c, [{"name": "From", "value": "a@b.com"}], _payload("Buenos días"))
        c.refresh_from_db()
        self.assertEqual(nivel, "SEGURO")
        self.assertEqual(c.seguridad_estado, "")

    def test_cuarentena_no_se_delega_ni_se_empaqueta(self):
        c = self._en_cuarentena()
        with patch.object(services, "generar_pdf") as generar, \
                patch.object(services, "_enviar_delegacion_gmail") as enviar:
            services._radicar_si_aplica(c)
        generar.assert_called_once()
        enviar.assert_not_called()
        c.refresh_from_db()
        self.assertIsNone(c.responsable_id)

    def test_no_se_envia_aviso_de_delegacion_si_esta_bloqueada(self):
        c = self._en_cuarentena()
        servicio = MagicMock()
        self.assertFalse(services._enviar_delegacion_gmail(servicio, c, self.responsable))
        servicio.users().messages().send.assert_not_called()

    def test_adjuntos_bloqueados_incluso_para_el_administrador(self):
        c = self._en_cuarentena()
        self.client.force_login(self.admin)
        adjunto = c.adjuntos.first()
        self.assertEqual(self.client.get(reverse("home:ver_adjunto", args=[adjunto.id])).status_code, 403)

    def test_no_se_puede_asignar_desde_la_bandeja(self):
        c = self._en_cuarentena()
        self.client.force_login(self.admin)
        self.client.post(reverse("home:delegar_bandeja"), {
            "modo": "asignar", "comunicacion_ids": [c.id], "responsable_ids": [self.responsable.id],
        })
        c.refresh_from_db()
        self.assertIsNone(c.responsable_id)
        self.assertFalse(Asignacion.objects.filter(comunicacion=c).exists())

    def test_panel_solo_para_administradores(self):
        c = self._en_cuarentena()
        self.client.force_login(self.operador)
        self.assertEqual(self.client.get(reverse("home:seguridad")).status_code, 403)
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("home:seguridad"), {"id": c.id})
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "factura.pdf.exe")
        self.assertContains(respuesta, "Liberar (no es amenaza)")
        self.assertNotContains(respuesta, reverse("home:ver_adjunto", args=[c.adjuntos.first().id]))

    def test_decidir_exige_observacion(self):
        c = self._en_cuarentena()
        self.client.force_login(self.admin)
        self.client.post(reverse("home:seguridad_decidir", args=[c.id]), {"accion": "liberar"})
        c.refresh_from_db()
        self.assertEqual(c.seguridad_estado, "CUARENTENA")

    def test_liberar_continua_el_flujo(self):
        c = self._en_cuarentena()
        self.client.force_login(self.admin)
        with patch.object(services, "_radicar_si_aplica") as continuar:
            self.client.post(reverse("home:seguridad_decidir", args=[c.id]),
                             {"accion": "liberar", "observacion": "Confirmé con el proveedor"})
        continuar.assert_called_once()
        c.refresh_from_db()
        self.assertEqual(c.seguridad_estado, "LIBERADO")
        self.assertEqual(c.seguridad_revisado_por, self.admin)
        self.assertFalse(c.bloqueada_por_seguridad)
        self.assertTrue(c.historial_set.filter(accion="Liberado por seguridad").exists())

    def test_confirmar_amenaza_retira_la_delegacion(self):
        c = self._correo(seguridad_nivel="SOSPECHOSO", seguridad_puntaje=40,
                         responsable=self.responsable, estado="DELEGADO")
        Asignacion.objects.create(comunicacion=c, responsable=self.responsable)
        self.client.force_login(self.admin)
        self.client.post(reverse("home:seguridad_decidir", args=[c.id]),
                         {"accion": "amenaza", "observacion": "Phishing reportado por TI"})
        c.refresh_from_db()
        self.assertEqual(c.seguridad_estado, "AMENAZA")
        self.assertIsNone(c.responsable_id)
        self.assertFalse(c.asignaciones.filter(activa=True).exists())
        self.assertIn("Rosa", Historial.objects.get(comunicacion=c, accion="Amenaza confirmada").descripcion)

    def test_aviso_en_la_campana_del_administrador(self):
        self._en_cuarentena()
        from applications.home.avisos import pendientes_de

        avisos, eventos = pendientes_de(self.admin)
        self.assertTrue(any("cuarentena" in a["texto"] for a in avisos))
        self.assertTrue(any(e["clave"].startswith("cuarentena:") for e in eventos))

    def test_sospechoso_avisa_sin_reenviar_adjuntos(self):
        c = self._correo(seguridad_nivel="SOSPECHOSO", seguridad_puntaje=35, seguridad_senales=[
            {"codigo": "frases_phishing", "categoria": "contenido", "peso": 35,
             "detalle": "Usa frases típicas de suplantación.", "critica": False},
        ])
        self._adjunto(c, "soporte.pdf", b"%PDF-1.7")
        servicio = MagicMock()
        servicio.users().messages().send().execute.return_value = {"id": "g1"}
        self.assertTrue(services._enviar_delegacion_gmail(servicio, c, self.responsable))
        raw = servicio.users().messages().send.call_args.kwargs["body"]["raw"]
        mensaje = email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=email.policy.default)
        self.assertEqual(list(mensaje.iter_attachments()), [])
        texto = mensaje.get_body(("plain",)).get_content()
        self.assertIn("ADVERTENCIA DE SEGURIDAD", texto)
        self.assertIn("Usa frases típicas de suplantación.", texto)

    def test_adjuntos_descargados_despues_se_reanalizan(self):
        c = self._correo(asunto="Solicitud", mensaje="Hola")
        seguridad.analizar_comunicacion(c, [], _payload("Hola"))
        c.refresh_from_db()
        self.assertEqual(c.seguridad_nivel, "SEGURO")
        self._adjunto(c, "macro.xlsm", b"PK\x03\x04")
        self.assertEqual(seguridad.reanalizar_adjuntos(c), "PELIGROSO")
        c.refresh_from_db()
        self.assertEqual(c.seguridad_estado, "CUARENTENA")
