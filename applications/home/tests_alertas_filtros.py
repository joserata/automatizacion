from datetime import date, datetime, timezone as tz
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from applications.comunicaciones import services
from applications.comunicaciones.festivos import (
    dias_habiles_entre, es_habil, festivos_colombia, sumar_dias_habiles,
)
from applications.comunicaciones.models import (
    Alerta, Comunicacion, Consecutivo, FiltroDelegacion, Historial, Regla, ReglaAlerta, Responsable,
)


class FestivosTest(SimpleTestCase):
    def test_festivos_colombia_2026(self):
        esperados = {
            date(2026, 1, 1), date(2026, 1, 12), date(2026, 3, 23), date(2026, 4, 2), date(2026, 4, 3),
            date(2026, 5, 1), date(2026, 5, 18), date(2026, 6, 8), date(2026, 6, 15), date(2026, 6, 29),
            date(2026, 7, 20), date(2026, 8, 7), date(2026, 8, 17), date(2026, 10, 12), date(2026, 11, 2),
            date(2026, 11, 16), date(2026, 12, 8), date(2026, 12, 25),
        }
        self.assertEqual(set(festivos_colombia(2026)), esperados)

    def test_festivos_2027_semana_santa(self):
        # Pascua 2027: 28 de marzo.
        self.assertIn(date(2027, 3, 25), festivos_colombia(2027))
        self.assertIn(date(2027, 3, 26), festivos_colombia(2027))

    def test_sumar_dias_habiles(self):
        # Semana Santa 2026: jueves 2 y viernes 3 de abril no cuentan.
        self.assertEqual(sumar_dias_habiles(date(2026, 3, 31), 3), date(2026, 4, 7))
        # Un correo del sábado empieza a contar el lunes.
        self.assertEqual(sumar_dias_habiles(date(2026, 12, 5), 1), date(2026, 12, 7))
        # 15 días hábiles desde el 1 de diciembre de 2026 (8 y 25 son festivos).
        self.assertEqual(sumar_dias_habiles(date(2026, 12, 1), 15), date(2026, 12, 23))
        self.assertFalse(es_habil(date(2026, 12, 8)))

    def test_dias_habiles_entre(self):
        self.assertEqual(dias_habiles_entre(date(2026, 12, 4), date(2026, 12, 7)), 1)  # vie -> lun
        self.assertEqual(dias_habiles_entre(date(2026, 12, 7), date(2026, 12, 9)), 1)  # el 8 es festivo
        self.assertEqual(dias_habiles_entre(date(2026, 12, 9), date(2026, 12, 9)), 0)
        self.assertEqual(dias_habiles_entre(date(2026, 12, 10), date(2026, 12, 9)), -1)
        self.assertEqual(dias_habiles_entre(date(2026, 12, 6), date(2026, 12, 4)), -1)  # dom vs vie


class AlertasHabilesTest(TestCase):
    def setUp(self):
        ReglaAlerta.objects.update(activa=False)
        self.regla = ReglaAlerta.objects.create(nombre="Petición", palabras_clave="derecho de peticion",
                                                plazo_dias=15, dias_alerta=3)

    def _correo(self, recibido, asunto="Derecho de petición"):
        with patch("django.utils.timezone.now", return_value=recibido):
            return Comunicacion.objects.create(tipo="ENTRADA", fecha=recibido, remitente="a@b.com",
                                               asunto=asunto, mensaje="M")

    def test_vence_en_dias_habiles_por_defecto(self):
        c = self._correo(datetime(2026, 12, 1, 15, 0, tzinfo=tz.utc))
        self.assertEqual(Alerta.objects.get(comunicacion=c).fecha_vencimiento, date(2026, 12, 23))

    def test_dias_restantes_en_habiles(self):
        c = self._correo(datetime(2026, 12, 1, 15, 0, tzinfo=tz.utc))
        alerta = Alerta.objects.get(comunicacion=c)
        with patch("django.utils.timezone.localdate", return_value=date(2026, 12, 18)):
            self.assertEqual(alerta.dias_restantes, 3)  # 21, 22 y 23
            self.assertEqual(alerta.color_semaforo, "AMARILLO")

    def test_cambiar_el_plazo_recalcula_las_alertas_activas(self):
        c = self._correo(datetime(2026, 12, 1, 15, 0, tzinfo=tz.utc))
        self.regla.tipo_dias = "CALENDARIO"
        self.regla.save()
        self.assertEqual(Alerta.objects.get(comunicacion=c).fecha_vencimiento, date(2026, 12, 16))

    def _respuesta(self, comunicacion, estado, numero="N.1.014-0900-26"):
        return Consecutivo.objects.create(
            consecutivo=numero, comunicacion=comunicacion, fecha=timezone.localdate(), dirigido_a="X",
            asunto="Respuesta", funcionario_responsable="F", tipo_archivo="T", ubicacion="U",
            estado_flujo=estado, fecha_firma=timezone.now() if estado == "AUTORIZADO" else None,
        )

    def test_la_respuesta_firmada_cierra_la_alerta(self):
        c = self._correo(timezone.now())
        borrador = self._respuesta(c, "BORRADOR")
        self.assertEqual(Alerta.objects.get(comunicacion=c).estado, "ACTIVA")
        borrador.estado_flujo = "AUTORIZADO"
        borrador.fecha_firma = timezone.now()
        borrador.save()
        alerta = Alerta.objects.get(comunicacion=c)
        self.assertEqual(alerta.estado, "ATENDIDA")
        self.assertIsNotNone(alerta.fecha_atencion)
        self.assertTrue(alerta.atendida_a_tiempo)
        self.assertIn(borrador.consecutivo, alerta.observaciones)
        self.assertEqual(alerta.color_semaforo, "GRIS")

    def test_respuesta_fuera_de_plazo(self):
        c = self._correo(datetime(2026, 1, 5, 15, 0, tzinfo=tz.utc))
        self._respuesta(c, "AUTORIZADO")
        alerta = Alerta.objects.get(comunicacion=c)
        self.assertEqual(alerta.estado, "ATENDIDA")
        self.assertFalse(alerta.atendida_a_tiempo)
        self.assertIn("fuera de plazo", alerta.observaciones)


class CoincidenciaTest(SimpleTestCase):
    def test_exacta_e_inicio(self):
        contenido = services._normalizar("Adjunto los soportes de la redacción")
        self.assertFalse(services._coincide("soporte", contenido, "EXACTA"))
        self.assertTrue(services._coincide("soporte", contenido, "INICIO"))
        self.assertTrue(services._coincide("soportes", contenido, "EXACTA"))
        self.assertTrue(services._coincide("red", contenido, "INICIO"))
        self.assertFalse(services._coincide("red", contenido, "EXACTA"))
        self.assertTrue(services._coincide("mesa de ayuda", services._normalizar("Hola Mesa de Ayuda."), "EXACTA"))


@patch.object(services, "generar_pdf")
@patch.object(services, "_enviar_delegacion_gmail", return_value=True)
class FiltroConRastroTest(TestCase):
    def setUp(self):
        self.responsable = Responsable.objects.create(nombre="Rosa", correo="rosa@x.com", dependencia="D")
        Regla.objects.create(palabra="soporte", responsable=self.responsable, coincidencia="EXACTA")
        self.filtro = FiltroDelegacion.objects.create(palabra="oferta", coincidencia="EXACTA")

    def _correo(self, asunto):
        return Comunicacion.objects.create(tipo="ENTRADA", fecha=timezone.now(), remitente="a@b.com",
                                           asunto=asunto, mensaje="Texto")

    def test_filtro_deja_constancia_una_sola_vez(self, enviar, pdf):
        c = self._correo("Oferta de soporte técnico")
        services._radicar_si_aplica(c)
        services._radicar_si_aplica(c)
        c.refresh_from_db()
        self.assertIsNone(c.responsable_id)
        self.assertEqual(c.filtro_aplicado, "oferta")
        self.assertEqual(Historial.objects.filter(comunicacion=c, accion="Delegacion omitida por filtro").count(), 1)

    def test_si_el_filtro_se_desactiva_se_delega_y_se_limpia(self, enviar, pdf):
        c = self._correo("Oferta de soporte técnico")
        services._radicar_si_aplica(c)
        self.filtro.activo = False
        self.filtro.save()
        services._radicar_si_aplica(c)
        c.refresh_from_db()
        self.assertEqual(c.filtro_aplicado, "")
        self.assertEqual(c.responsable, self.responsable)

    def test_exacta_no_delega_por_plurales(self, enviar, pdf):
        c = self._correo("Envío los soportes de la factura")
        services._radicar_si_aplica(c)
        c.refresh_from_db()
        self.assertIsNone(c.responsable_id)

    def test_exacta_en_filtro_no_bloquea_ofertas(self, enviar, pdf):
        c = self._correo("Ofertas académicas: solicitud de soporte")
        services._radicar_si_aplica(c)
        c.refresh_from_db()
        self.assertEqual(c.responsable, self.responsable)
        self.assertEqual(c.filtro_aplicado, "")


class PantallasTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("adm", password="x")
        self.admin.groups.add(Group.objects.create(name="Administrador"))
        self.client.force_login(self.admin)

    def test_cambiar_coincidencia_de_un_filtro(self):
        filtro = FiltroDelegacion.objects.create(palabra="oferta", coincidencia="INICIO")
        self.client.post(reverse("home:cambiar_coincidencia_filtro", args=[filtro.id]))
        filtro.refresh_from_db()
        self.assertEqual(filtro.coincidencia, "EXACTA")

    def test_crear_filtro_con_modo_y_ver_reglas(self):
        self.client.post(reverse("home:filtros_delegacion"), {"palabra": "publicidad", "coincidencia": "INICIO"})
        self.assertEqual(FiltroDelegacion.objects.get(palabra="publicidad").coincidencia, "INICIO")
        self.assertContains(self.client.get(reverse("home:filtros_delegacion")), "Inicio de palabra")
        self.assertContains(self.client.get(reverse("home:reglas")), "Coincidencia")
