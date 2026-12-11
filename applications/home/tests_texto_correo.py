from datetime import datetime, timezone as tz

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from applications.comunicaciones import services
from applications.comunicaciones.alertas import calcular_vencimiento
from applications.comunicaciones.models import Alerta, Comunicacion, Regla, ReglaAlerta, Responsable
from applications.comunicaciones.texto_correo import es_reenvio, texto_propio


class TextoPropioTest(SimpleTestCase):
    def test_respuesta_en_texto_quita_historial_y_firma(self):
        mensaje = (
            "Gracias, quedo atento.\n"
            "--\n"
            "Ana Pérez\nSoporte técnico\n"
            "\n"
            "El lun, 7 dic 2026 a las 10:00, Juan <j@x.co> escribió:\n"
            "> Solicito revisar la red del edificio\n"
        )
        texto = texto_propio("Re: consulta", mensaje)
        self.assertIn("Gracias", texto)
        self.assertNotIn("Soporte", texto)
        self.assertNotIn("red del edificio", texto)

    def test_historial_outlook(self):
        mensaje = (
            "Recibido.\n"
            "________________________________\n"
            "De: Pedro <p@x.co>\nEnviado: lunes, 7 de diciembre de 2026\n"
            "Asunto: tutela 123\n"
        )
        self.assertNotIn("tutela", texto_propio("RE: oficio", mensaje))

    def test_de_suelto_no_corta(self):
        # "De:" sin "Enviado:" debajo no es un historial.
        texto = texto_propio("Solicitud", "De: la oficina jurídica\nderecho de petición adjunto")
        self.assertIn("derecho de petición", texto)

    def test_html_gmail_quita_cita_y_firma(self):
        mensaje = (
            "<div>Respondo su <b>consulta</b></div>"
            '<div class="gmail_signature">Ana - Oficina de soporte</div>'
            '<div class="gmail_quote">El lun escribió:<blockquote>derecho de petición</blockquote></div>'
        )
        texto = texto_propio("Re: hola", mensaje)
        self.assertIn("consulta", texto)
        self.assertNotIn("soporte", texto)
        self.assertNotIn("petición", texto)

    def test_reenvio_conserva_mensaje_reenviado(self):
        mensaje = (
            "<div>Para su trámite.</div>"
            '<div class="gmail_quote">---------- Forwarded message ---------<br>'
            "Asunto: Derecho de petición<br>Solicito información</div>"
        )
        self.assertTrue(es_reenvio("Fwd: Derecho de petición"))
        self.assertTrue(es_reenvio("RV: RE: algo"))
        self.assertFalse(es_reenvio("Re: algo"))
        self.assertIn("Solicito información", texto_propio("Fwd: algo", mensaje))

    def test_reenvio_texto_salta_firma_de_quien_reenvia(self):
        mensaje = (
            "Para su trámite.\n-- \nAna\nOficina de soporte\n"
            "---------- Mensaje reenviado ---------\nSolicito tutela\n"
        )
        texto = texto_propio("RV: algo", mensaje)
        self.assertNotIn("soporte", texto)
        self.assertIn("Solicito tutela", texto)

    def test_frase_partida_en_html_sigue_unida(self):
        self.assertIn("derecho de petición", texto_propio("x", "<p><b>derecho</b>\n de <i>petición</i></p>"))


class PrioridadReglasTest(TestCase):
    def setUp(self):
        Regla.objects.all().delete()
        self.ana = Responsable.objects.create(nombre="Ana", correo="ana@x.co")
        self.luis = Responsable.objects.create(nombre="Luis", correo="luis@x.co")

    def _correo(self, asunto, mensaje="M"):
        return Comunicacion.objects.create(tipo="ENTRADA", fecha=datetime(2026, 12, 1, tzinfo=tz.utc),
                                           remitente="a@b.com", asunto=asunto, mensaje=mensaje)

    def test_gana_la_de_menor_prioridad(self):
        Regla.objects.create(palabra="red", responsable=self.ana, prioridad=50)
        Regla.objects.create(palabra="seguridad", responsable=self.luis, prioridad=10)
        regla = services._buscar_regla(self._correo("Falla de red y seguridad"))
        self.assertEqual(regla.responsable, self.luis)

    def test_a_igual_prioridad_gana_la_mas_antigua(self):
        Regla.objects.create(palabra="red", responsable=self.ana)
        Regla.objects.create(palabra="seguridad", responsable=self.luis)
        self.assertEqual(services._buscar_regla(self._correo("red y seguridad")).responsable, self.ana)

    def test_no_delega_por_texto_citado(self):
        Regla.objects.create(palabra="red", responsable=self.ana)
        correo = self._correo("Re: consulta", "Gracias.\n\nOn Mon, Juan wrote:\n> problema de red\n")
        self.assertIsNone(services._buscar_regla(correo))


class AlertasCuerpoYCuarentenaTest(TestCase):
    def setUp(self):
        ReglaAlerta.objects.update(activa=False)
        self.regla = ReglaAlerta.objects.create(nombre="Tutela X", palabras_clave="tutela", plazo_dias=10)

    def _correo(self, asunto, mensaje="M", **extra):
        return Comunicacion.objects.create(tipo="ENTRADA", fecha=datetime(2026, 12, 1, tzinfo=tz.utc),
                                           remitente="a@b.com", asunto=asunto, mensaje=mensaje, **extra)

    def test_alerta_por_el_cuerpo(self):
        c = self._correo("Notificación", "Se admite la acción de tutela 2026-123")
        self.assertTrue(Alerta.objects.filter(comunicacion=c).exists())

    def test_sin_buscar_en_cuerpo(self):
        self.regla.buscar_en_cuerpo = False
        self.regla.save()
        c = self._correo("Notificación", "Se admite la acción de tutela")
        self.assertFalse(Alerta.objects.filter(comunicacion=c).exists())

    def test_cuerpo_citado_o_firma_no_cuenta(self):
        c = self._correo("Re: hola", "Gracias\n-- \nAbogada de tutelas\n")
        self.assertFalse(Alerta.objects.filter(comunicacion=c).exists())

    def test_cuarentena_quita_la_alerta_y_al_liberar_vuelve(self):
        c = self._correo("Tutela urgente")
        self.assertEqual(Alerta.objects.filter(comunicacion=c).count(), 1)
        c.seguridad_estado = "CUARENTENA"
        c.save()
        self.assertFalse(Alerta.objects.filter(comunicacion=c).exists())
        c.seguridad_estado = "LIBERADO"
        c.save()
        primera_fecha = calcular_vencimiento(self.regla, timezone.localdate(c.fecha_recepcion))
        # El plazo se cuenta desde la recepción, no desde la liberación.
        self.assertEqual(Alerta.objects.get(comunicacion=c).fecha_vencimiento, primera_fecha)

    def test_en_cuarentena_desde_el_inicio_no_crea(self):
        c = self._correo("Tutela", seguridad_estado="AMENAZA")
        self.assertFalse(Alerta.objects.filter(comunicacion=c).exists())
