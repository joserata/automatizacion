"""Pruebas de adjuntos, paquetes .zip y enlace responsable-usuario (avisos)."""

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
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.comunicaciones.forms import ResponsableForm
from applications.comunicaciones.models import (
    Adjunto,
    AdjuntoConsecutivo,
    Comunicacion,
    Consecutivo,
    Historial,
    Responsable,
)
from applications.comunicaciones.paquetes import (
    construir_zip,
    crear_paquete_radicado,
    nombre_seguro,
    validar_anexos,
)
from applications.comunicaciones.services import _partes_adjuntas, descargar_adjuntos

from .tests import _dar_firma

_MEDIA = tempfile.mkdtemp(prefix="media_paquetes_")


def tearDownModule():
    shutil.rmtree(_MEDIA, ignore_errors=True)


def _b64(texto):
    return base64.urlsafe_b64encode(texto).decode().rstrip("=")


def _payload_con_adjuntos():
    """Correo con: texto, un logo incrustado (cid) y dos adjuntos reales."""
    return {
        "mimeType": "multipart/mixed",
        "parts": [
            {"mimeType": "text/plain", "body": {"data": _b64(b"Hola")}},
            {
                "mimeType": "image/png", "filename": "logo.png",
                "headers": [{"name": "Content-ID", "value": "<logo>"},
                            {"name": "Content-Disposition", "value": "inline; filename=logo.png"}],
                "body": {"data": _b64(b"PNG")},
            },
            {
                "mimeType": "application/pdf", "filename": "solicitud.pdf",
                "headers": [{"name": "Content-Disposition", "value": "attachment; filename=solicitud.pdf"}],
                "body": {"attachmentId": "att-1"},
            },
            {
                "mimeType": "text/csv", "filename": "datos.csv",
                "headers": [], "body": {"data": _b64(b"a,b\n1,2")},
            },
        ],
    }


def _gmail_falso():
    servicio = MagicMock()
    adjuntos = servicio.users.return_value.messages.return_value.attachments.return_value
    adjuntos.get.return_value.execute.return_value = {"data": _b64(b"%PDF-1.4 solicitud")}
    return servicio


def _nombres_zip(campo):
    with campo.open("rb") as f, zipfile.ZipFile(BytesIO(f.read())) as zf:
        return sorted(zf.namelist())


class UtilidadesPaqueteTest(TestCase):
    def test_omite_imagenes_incrustadas(self):
        nombres = [p["nombre"] for p in _partes_adjuntas(_payload_con_adjuntos())]
        self.assertEqual(nombres, ["solicitud.pdf", "datos.csv"])

    def test_nombres_repetidos_no_se_pisan_en_el_zip(self):
        a, b = MagicMock(), MagicMock()
        a.open.return_value.__enter__.return_value.read.return_value = b"1"
        b.open.return_value.__enter__.return_value.read.return_value = b"2"
        contenido = construir_zip(("RAD.pdf", b"pdf"), [("anexo.pdf", a), ("anexo.pdf", b)])
        with zipfile.ZipFile(BytesIO(contenido)) as zf:
            self.assertEqual(sorted(zf.namelist()), ["RAD.pdf", "adjuntos/anexo (2).pdf", "adjuntos/anexo.pdf"])

    def test_nombre_seguro_quita_rutas(self):
        self.assertEqual(nombre_seguro("..\\..\\secreto.txt"), "secreto.txt")
        self.assertEqual(nombre_seguro("a:b?.pdf"), "a_b_.pdf")

    def test_valida_extension_y_tamano(self):
        exe = SimpleUploadedFile("virus.exe", b"x")
        grande = SimpleUploadedFile("grande.pdf", b"x")
        grande.size = 21 * 1024 * 1024
        self.assertEqual(len(validar_anexos([exe])), 1)
        self.assertTrue(validar_anexos([grande]))
        self.assertEqual(validar_anexos([SimpleUploadedFile("ok.pdf", b"x")]), [])


@override_settings(MEDIA_ROOT=_MEDIA)
class AdjuntosDeEntradaTest(TestCase):
    def setUp(self):
        self.entrada = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="x@t.com", asunto="Con anexos",
            mensaje="m", radicado="RAD-2026-900001", gmail_id="g-1", tiene_adjuntos=True,
        )

    def test_descarga_los_adjuntos_una_sola_vez(self):
        servicio = _gmail_falso()
        self.assertEqual(descargar_adjuntos(servicio, self.entrada, _payload_con_adjuntos()), 2)
        self.assertEqual(
            list(self.entrada.adjuntos.values_list("nombre", flat=True)), ["solicitud.pdf", "datos.csv"],
        )
        with self.entrada.adjuntos.get(nombre="solicitud.pdf").archivo.open("rb") as f:
            self.assertEqual(f.read(), b"%PDF-1.4 solicitud")
        # Una segunda sincronización no duplica.
        self.assertEqual(descargar_adjuntos(servicio, self.entrada, _payload_con_adjuntos()), 0)
        self.assertEqual(self.entrada.adjuntos.count(), 2)

    def test_reintenta_lo_que_fallo(self):
        servicio = _gmail_falso()
        attachments = servicio.users.return_value.messages.return_value.attachments.return_value
        attachments.get.return_value.execute.side_effect = [RuntimeError("red"), {"data": _b64(b"ok")}]
        self.assertEqual(descargar_adjuntos(servicio, self.entrada, _payload_con_adjuntos()), 0)
        self.assertEqual(descargar_adjuntos(servicio, self.entrada, _payload_con_adjuntos()), 2)

    def test_paquete_del_radicado(self):
        Adjunto.objects.create(comunicacion=self.entrada, nombre="solicitud.pdf", tamano=3, tipo="application/pdf",
                               archivo=ContentFile(b"abc", name="solicitud.pdf"))
        pdf = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
        pdf.write(b"%PDF radicado")
        pdf.close()
        crear_paquete_radicado(self.entrada, pdf.name)
        self.entrada.refresh_from_db()
        self.assertTrue(self.entrada.paquete_zip.name.endswith(".zip"))
        self.assertEqual(_nombres_zip(self.entrada.paquete_zip),
                         ["RAD-2026-900001.pdf", "adjuntos/solicitud.pdf"])

    def test_sin_adjuntos_no_hay_paquete(self):
        self.assertIsNone(crear_paquete_radicado(self.entrada, __file__))

    @patch("applications.comunicaciones.pdf_service.subir_zip_a_drive",
           return_value={"webViewLink": "https://drive.google.com/zip"})
    @patch("applications.comunicaciones.pdf_service.subir_pdf_a_drive",
           return_value={"id": "p1", "webViewLink": "https://drive.google.com/pdf"})
    def test_generar_pdf_arma_y_sube_el_zip(self, subir_pdf, subir_zip):
        from applications.comunicaciones.pdf_service import generar_pdf
        Adjunto.objects.create(comunicacion=self.entrada, nombre="datos.csv", tamano=3, tipo="text/csv",
                               archivo=ContentFile(b"a,b", name="datos.csv"))
        generar_pdf(self.entrada)
        self.entrada.refresh_from_db()
        self.assertEqual(_nombres_zip(self.entrada.paquete_zip),
                         ["RAD-2026-900001.pdf", "adjuntos/datos.csv"])
        self.assertEqual(self.entrada.paquete_drive_url, "https://drive.google.com/zip")
        self.assertTrue(Historial.objects.filter(comunicacion=self.entrada, accion="Paquete ZIP generado").exists())
        # Volver a sincronizar no rehace ni vuelve a subir el paquete.
        generar_pdf(self.entrada)
        self.assertEqual(subir_zip.call_count, 1)

    def test_descarga_del_paquete_respeta_permisos(self):
        self.entrada.paquete_zip.save("RAD.zip", ContentFile(b"PK"), save=True)
        url = reverse("home:descargar_paquete_radicado", args=[self.entrada.id])
        admin = User.objects.create_superuser("adm_zip", "a@t.com", "x")
        operador = User.objects.create_user("op_zip", "o@t.com", "x")
        operador.groups.add(Group.objects.create(name="Operador"))
        self.client.force_login(operador)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(admin)
        respuesta = self.client.get(url)
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("RAD-2026-900001.zip", respuesta["Content-Disposition"])


@override_settings(MEDIA_ROOT=_MEDIA)
@patch("applications.comunicaciones.drive_service.subir_zip_a_drive",
       return_value={"webViewLink": "https://drive.google.com/zip-c"})
@patch("applications.comunicaciones.drive_service.subir_pdf_a_drive",
       return_value={"id": "d1", "webViewLink": "https://drive.google.com/pdf-c"})
@patch("applications.home.views._servicio_gmail")
class AnexosDeConsecutivoTest(TestCase):
    def setUp(self):
        self.consultor = User.objects.create_user("cons_zip", password="x")
        self.consultor.groups.add(Group.objects.create(name="Consultor"))
        self.operador = User.objects.create_user("oper_zip", password="x")
        self.operador.groups.add(Group.objects.create(name="Operador"))
        self.url = reverse("home:consecutivo_consultor")

    def _datos(self, *anexos, **extra):
        datos = {"dirigido_a": "Pedro", "asunto": "Respuesta", "mensaje": "Contenido",
                 "enviar_correo": "SI", "correo_destinatario": "pedro@externo.com",
                 "anexos": list(anexos)}
        datos.update(extra)
        return datos

    def test_firmado_con_anexos_genera_zip_y_los_envia(self, gmail, subir_pdf, subir_zip):
        _dar_firma(self.consultor)
        self.client.force_login(self.consultor)
        self.client.post(self.url, self._datos(
            SimpleUploadedFile("tabla.xlsx", b"xlsx", content_type="application/vnd.ms-excel"),
            SimpleUploadedFile("acta.pdf", b"%PDF acta", content_type="application/pdf"),
        ))
        c = Consecutivo.objects.get()
        self.assertEqual(c.estado_flujo, "AUTORIZADO")
        self.assertEqual(list(c.adjuntos.values_list("nombre", flat=True)), ["tabla.xlsx", "acta.pdf"])
        self.assertEqual(_nombres_zip(c.paquete_zip),
                         [f"{c.consecutivo}.pdf", "adjuntos/acta.pdf", "adjuntos/tabla.xlsx"])
        self.assertEqual(c.paquete_drive_url, "https://drive.google.com/zip-c")

        envio = gmail.return_value.users.return_value.messages.return_value.send
        raw = envio.call_args.kwargs["body"]["raw"]
        msg = email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=email.policy.default)
        self.assertEqual([p.get_filename() for p in msg.iter_attachments()],
                         [f"{c.consecutivo}.pdf", "tabla.xlsx", "acta.pdf"])

    def test_sin_anexos_no_hay_zip(self, gmail, subir_pdf, subir_zip):
        _dar_firma(self.consultor)
        self.client.force_login(self.consultor)
        self.client.post(self.url, self._datos(enviar_correo="NO"))
        c = Consecutivo.objects.get()
        self.assertFalse(c.paquete_zip)
        subir_zip.assert_not_called()

    def test_anexo_bloqueado_no_crea_consecutivo(self, gmail, subir_pdf, subir_zip):
        self.client.force_login(self.operador)
        self.client.post(self.url, self._datos(SimpleUploadedFile("x.exe", b"MZ")))
        self.assertFalse(Consecutivo.objects.exists())

    def test_borrador_con_anexos_se_empaqueta_al_firmar(self, gmail, subir_pdf, subir_zip):
        self.client.force_login(self.operador)
        self.client.post(self.url, self._datos(SimpleUploadedFile("soporte.pdf", b"%PDF s")))
        c = Consecutivo.objects.get()
        self.assertEqual(c.estado_flujo, "BORRADOR")
        self.assertFalse(c.paquete_zip)

        # El operador quita el anexo y agrega otro al corregir.
        anexo = c.adjuntos.get()
        self.client.post(reverse("home:editar_consecutivo", args=[c.id]), {
            "dirigido_a": "Pedro", "asunto": "Respuesta", "mensaje": "Contenido",
            "eliminar_anexos": [anexo.id],
            "anexos": [SimpleUploadedFile("nuevo.docx", b"docx")],
        })
        self.assertEqual(list(c.adjuntos.values_list("nombre", flat=True)), ["nuevo.docx"])

        _dar_firma(self.consultor)
        self.client.force_login(self.consultor)
        self.client.post(reverse("home:firmar_consecutivo", args=[c.id]))
        c.refresh_from_db()
        self.assertEqual(_nombres_zip(c.paquete_zip), [f"{c.consecutivo}.pdf", "adjuntos/nuevo.docx"])

    def test_permisos_de_anexo_y_paquete(self, gmail, subir_pdf, subir_zip):
        self.client.force_login(self.operador)
        self.client.post(self.url, self._datos(SimpleUploadedFile("soporte.pdf", b"%PDF s")))
        anexo = AdjuntoConsecutivo.objects.get()
        otro = User.objects.create_user("otro_zip", password="x")
        self.client.force_login(otro)
        self.assertEqual(self.client.get(reverse("home:ver_anexo_consecutivo", args=[anexo.id])).status_code, 404)
        self.client.force_login(self.operador)
        self.assertEqual(self.client.get(reverse("home:ver_anexo_consecutivo", args=[anexo.id])).status_code, 200)


class ResponsableEnlazadoAUsuarioTest(TestCase):
    """Sin enlace (correos distintos) el operador no veía lo delegado ni recibía avisos."""

    def setUp(self):
        self.operador = User.objects.create_user("oper_link", "oper@unal.edu.co", "x")
        self.operador.groups.add(Group.objects.create(name="Operador"))
        self.responsable = Responsable.objects.create(
            nombre="Jose", correo="jose@gmail.com", dependencia="D",
        )
        self.entrada = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="x@t.com", asunto="Delegada",
            mensaje="m", radicado="RAD-T-950", estado="DELEGADO", responsable=self.responsable,
        )

    def _claves(self):
        self.client.force_login(self.operador)
        return {e["clave"] for e in self.client.get(reverse("home:avisos_estado")).json()["eventos"]}

    def test_el_formulario_permite_enlazar_el_usuario(self):
        self.assertEqual(self._claves(), set())
        form = ResponsableForm(
            {"nombre": "Jose", "correo": "jose@gmail.com", "dependencia": "D",
             "usuario": self.operador.id, "activo": True},
            instance=self.responsable,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertIn(f"asignado:{self.entrada.id}:{self.responsable.id}", self._claves())


class ServiceWorkerAvisosTest(TestCase):
    def test_la_pagina_declara_el_service_worker(self):
        usuario = User.objects.create_user("sw_user", password="x")
        usuario.groups.add(Group.objects.create(name="Operador"))
        self.client.force_login(usuario)
        respuesta = self.client.get(reverse("home:salida"))
        self.assertContains(respuesta, "js/avisos_sw.js")
