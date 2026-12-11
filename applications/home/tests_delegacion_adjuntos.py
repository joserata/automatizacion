import base64
import email
import email.policy
import shutil
import tempfile
from unittest.mock import MagicMock, call, patch

from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.utils import timezone

from applications.comunicaciones import services
from applications.comunicaciones.models import Adjunto, Comunicacion, Historial, Responsable

_MEDIA = tempfile.mkdtemp(prefix="media_deleg_adj_")


def tearDownModule():
    shutil.rmtree(_MEDIA, ignore_errors=True)


@override_settings(MEDIA_ROOT=_MEDIA)
class CorreoDelegacionConAdjuntosTest(TestCase):
    def setUp(self):
        self.responsable = Responsable.objects.create(nombre="Rosa", correo="rosa@x.com")
        self.c = Comunicacion.objects.create(
            tipo="ENTRADA", radicado="RAD-2026-900001", fecha=timezone.now(),
            remitente="a@b.com", asunto="Con adjuntos", mensaje="Hola", tiene_adjuntos=True,
            drive_url="https://drive.google.com/file/d/pdf/view",
            paquete_drive_url="https://drive.google.com/file/d/zip/view",
        )
        for nombre, datos in (("informe.pdf", b"%PDF-1.4 prueba"), ("tabla.xlsx", b"PK datos")):
            adjunto = Adjunto(comunicacion=self.c, nombre=nombre, tamano=len(datos),
                              tipo="application/pdf" if nombre.endswith(".pdf") else "")
            adjunto.archivo.save(nombre, ContentFile(datos), save=True)
        self.servicio = MagicMock()
        self.servicio.users().messages().send().execute.return_value = {"id": "g1"}

    def _enviado(self):
        body = self.servicio.users().messages().send.call_args.kwargs["body"]
        return email.message_from_bytes(
            base64.urlsafe_b64decode(body["raw"]), policy=email.policy.default
        )

    def test_adjunta_los_archivos_e_incluye_enlaces(self):
        self.assertTrue(services._enviar_delegacion_gmail(self.servicio, self.c, self.responsable))
        mensaje = self._enviado()
        adjuntos = {p.get_filename(): p.get_content() for p in mensaje.iter_attachments()}
        self.assertEqual(adjuntos["informe.pdf"], b"%PDF-1.4 prueba")
        self.assertIn("tabla.xlsx", adjuntos)
        texto = mensaje.get_body(("plain",)).get_content()
        self.assertIn("Van adjuntos a este correo.", texto)
        self.assertIn("https://drive.google.com/file/d/zip/view", texto)
        self.assertIn("https://drive.google.com/file/d/pdf/view", texto)
        historial = Historial.objects.get(accion="Correo de delegacion enviado")
        self.assertIn("Adjuntos: 2 de 2", historial.descripcion)
        self.assertIn("Gmail ID: g1", historial.descripcion)

    @patch.object(services, "TAMANO_MAXIMO_ADJUNTOS_DELEGACION", 10)
    def test_si_no_caben_va_solo_el_enlace(self):
        services._enviar_delegacion_gmail(self.servicio, self.c, self.responsable)
        mensaje = self._enviado()
        self.assertEqual(list(mensaje.iter_attachments()), [])
        texto = mensaje.get_body(("plain",)).get_content()
        self.assertIn("Por su tamaño no se adjuntan", texto)
        self.assertIn("informe.pdf", texto)
        self.assertIn("https://drive.google.com/file/d/zip/view", texto)

    def test_sin_adjuntos_no_agrega_la_seccion(self):
        self.c.adjuntos.all().delete()
        self.c.paquete_drive_url = ""
        self.c.save()
        services._enviar_delegacion_gmail(self.servicio, self.c, self.responsable)
        texto = self._enviado().get_body(("plain",)).get_content()
        self.assertNotIn("ADJUNTOS DEL CORREO ORIGINAL", texto)
        self.assertIn("PDF del radicado:", texto)


class OrdenRadicacionTest(TestCase):
    def setUp(self):
        self.c = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="a@b.com", asunto="S", mensaje="M",
        )

    def test_genera_pdf_y_paquete_antes_de_delegar(self):
        orden = MagicMock()
        with patch.object(services, "generar_pdf", orden.pdf), \
                patch.object(services, "_delegar_segun_regla", orden.delegar):
            services._radicar_si_aplica(self.c)
        self.assertEqual(orden.mock_calls, [call.pdf(self.c), call.delegar(self.c, True)])

    def test_si_falla_el_pdf_igual_delega(self):
        with patch.object(services, "generar_pdf", side_effect=RuntimeError("drive")), \
                patch.object(services, "_delegar_segun_regla") as delegar:
            with self.assertRaises(RuntimeError):
                services._radicar_si_aplica(self.c)
        delegar.assert_called_once()
