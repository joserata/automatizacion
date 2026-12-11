import base64
from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.comunicaciones import seguridad
from applications.comunicaciones.models import Comunicacion, ConfiguracionSeguridad


def _payload(texto):
    return {
        "mimeType": "multipart/mixed",
        "parts": [{"mimeType": "text/plain", "body": {"data": base64.urlsafe_b64encode(texto.encode()).decode()}}],
    }


def _datos(**extra):
    base = {"remitente": "", "responder_a": "", "autenticacion": [], "asunto": "", "texto": "", "html": ""}
    base.update(extra)
    return base


@override_settings(SEGURIDAD_DOMINIOS_CONFIANZA="unal.edu.co", GMAIL_ACCOUNT="cuenta@unal.edu.co")
class ConfigAnalizadorTest(SimpleTestCase):
    def test_remitente_bloqueado_por_dominio_y_correo(self):
        config = seguridad.Config(dominios_confianza=("unal.edu.co",), bloqueados=("estafa.com", "malo@gmail.com"))
        with seguridad.usar_config(config):
            for remitente in ("x@estafa.com", "x@correo.estafa.com", "Malo <MALO@gmail.com>"):
                with self.subTest(remitente=remitente):
                    resultado = seguridad.analizar(_datos(remitente=remitente))
                    self.assertEqual(resultado["nivel"], "PELIGROSO")
                    self.assertIn("remitente_bloqueado", {s["codigo"] for s in resultado["senales"]})
            self.assertEqual(seguridad.analizar(_datos(remitente="bueno@gmail.com"))["nivel"], "SEGURO")

    def test_palabras_configuradas_suman(self):
        config = seguridad.Config(palabras=("giro postal",), umbral_sospechoso=10, umbral_peligroso=60)
        with seguridad.usar_config(config):
            resultado = seguridad.analizar(_datos(remitente="a@b.com", texto="Envíe el GIRO postal hoy"))
        self.assertIn("palabras_configuradas", {s["codigo"] for s in resultado["senales"]})
        self.assertEqual(resultado["nivel"], "SOSPECHOSO")

    def test_umbrales_configurables(self):
        with seguridad.usar_config(seguridad.Config(umbral_sospechoso=10, umbral_peligroso=20)):
            self.assertEqual(seguridad.clasificar([{"peso": 15}])[1], "SOSPECHOSO")
            self.assertEqual(seguridad.clasificar([{"peso": 20}])[1], "PELIGROSO")
        # Fuera del bloque vuelven los de settings.
        self.assertEqual(seguridad.clasificar([{"peso": 20}])[1], "SEGURO")

    def test_dominios_de_confianza_configurables(self):
        with seguridad.usar_config(seguridad.Config(dominios_confianza=("minsalud.gov.co",))):
            self.assertEqual(seguridad.dominio_imitado("minsa1ud.gov.co"), "minsalud.gov.co")


@override_settings(SEGURIDAD_DOMINIOS_CONFIANZA="unal.edu.co")
class ConfigEnBaseDeDatosTest(TestCase):
    def test_sin_fila_usa_settings(self):
        config = seguridad.config_de_bd()
        self.assertEqual(config.dominios_confianza, ("unal.edu.co",))
        self.assertEqual((config.umbral_sospechoso, config.umbral_peligroso), (30, 60))

    def test_analizar_comunicacion_usa_la_configuracion_guardada(self):
        ConfiguracionSeguridad.objects.create(pk=1, dominios_confianza="unal.edu.co", bloqueados="spam.co")
        c = Comunicacion.objects.create(tipo="ENTRADA", fecha=timezone.now(), remitente="Oferta <o@spam.co>",
                                        asunto="Hola", mensaje="Hola")
        nivel = seguridad.analizar_comunicacion(c, [{"name": "From", "value": c.remitente}], _payload("Hola"))
        c.refresh_from_db()
        self.assertEqual(nivel, "PELIGROSO")
        self.assertEqual(c.seguridad_estado, "CUARENTENA")


class PantallasSeguridadTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("admin1", password="x")
        self.admin.groups.add(Group.objects.create(name="Administrador"))
        self.operador = User.objects.create_user("oper1", password="x")
        self.operador.groups.add(Group.objects.create(name="Operador"))

    def _post(self, **datos):
        base = {"dominios_confianza": "unal.edu.co", "bloqueados": "", "palabras_sospechosas": "",
                "umbral_sospechoso": 30, "umbral_peligroso": 60}
        base.update(datos)
        return self.client.post(reverse("home:seguridad_configuracion"), base)

    def test_solo_administrador(self):
        self.client.force_login(self.operador)
        self.assertNotEqual(self.client.get(reverse("home:seguridad_configuracion")).status_code, 200)
        self.assertNotEqual(self.client.get(reverse("home:seguridad_reporte")).status_code, 200)

    def test_guardar_configuracion(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("home:seguridad_configuracion")).status_code, 200)
        respuesta = self._post(bloqueados="Estafa.com, malo@gmail.com\nestafa.com", palabras_sospechosas="Giro postal")
        self.assertEqual(respuesta.status_code, 302)
        fila = ConfiguracionSeguridad.objects.get(pk=1)
        self.assertEqual(fila.bloqueados, "estafa.com\nmalo@gmail.com")
        self.assertEqual(fila.actualizado_por, self.admin)
        self.assertEqual(seguridad.config_de_bd().palabras, ("giro postal",))

    def test_valida_dominios_y_umbrales(self):
        self.client.force_login(self.admin)
        respuesta = self._post(bloqueados="no es dominio", umbral_sospechoso=70, umbral_peligroso=60)
        self.assertEqual(respuesta.status_code, 200)
        errores = respuesta.context["form"].errors
        self.assertIn("bloqueados", errores)
        self.assertIn("umbral_peligroso", errores)
        self.assertIn("dominios_confianza", self._post(dominios_confianza="").context["form"].errors)
        self.assertFalse(ConfiguracionSeguridad.objects.exists())

    def test_reporte_y_excel(self):
        ahora = timezone.now()
        Comunicacion.objects.create(
            tipo="ENTRADA", fecha=ahora, remitente="x@estafa.com", asunto="a", mensaje="m",
            seguridad_nivel="PELIGROSO", seguridad_puntaje=80, seguridad_estado="AMENAZA",
            seguridad_senales=[{"codigo": "ejecutable", "categoria": "adjuntos", "peso": 60, "detalle": "d"}],
            seguridad_revisado_por=self.admin, seguridad_fecha_revision=ahora + timedelta(hours=2),
        )
        Comunicacion.objects.create(tipo="ENTRADA", fecha=ahora, remitente="y@unal.edu.co", asunto="b",
                                    mensaje="m", seguridad_nivel="SEGURO")
        Comunicacion.objects.create(tipo="ENTRADA", fecha=ahora, remitente="z@b.com", asunto="sin analizar",
                                    mensaje="m")
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("home:seguridad_reporte"))
        self.assertEqual(respuesta.status_code, 200)
        contexto = respuesta.context
        self.assertEqual(contexto["total"], 2)
        self.assertEqual(contexto["amenazas"], 1)
        self.assertEqual(contexto["horas_promedio_revision"], 2.0)
        self.assertEqual(contexto["senales"][0]["nombre"], "Adjunto ejecutable")
        self.assertEqual(contexto["dominios"][0]["dominio"], "estafa.com")

        excel = self.client.get(reverse("home:seguridad_reporte"), {"formato": "excel"})
        self.assertEqual(excel.status_code, 200)
        self.assertIn("spreadsheetml", excel["Content-Type"])

    def test_rango_invertido_o_invalido(self):
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("home:seguridad_reporte"), {"desde": "2026-12-10", "hasta": "2026-12-01"})
        self.assertLess(respuesta.context["desde"], respuesta.context["hasta"])
        self.assertEqual(self.client.get(reverse("home:seguridad_reporte"), {"desde": "basura"}).status_code, 200)
