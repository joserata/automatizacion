from unittest.mock import patch
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    Alerta,
    Comunicacion,
    Consecutivo,
    ComunicacionObservacion,
    FiltroDelegacion,
    Regla,
    ReglaAlerta,
    Responsable,
)
from .services import _radicar_si_aplica


class AlertasAutomaticasTest(TestCase):
    def setUp(self):
        self.regla = ReglaAlerta.objects.create(
            nombre="Tutelas de prueba",
            palabras_clave="tutela",
            plazo_dias=10,
            dias_alerta=3,
        )
        # Las reglas iniciales (migración 0009) también incluyen "tutela";
        # se desactivan para que la prueba evalúe solo su propia regla.
        ReglaAlerta.objects.exclude(pk=self.regla.pk).update(activa=False)

    def test_crea_alerta_cuando_el_asunto_coincide(self):
        comunicacion = Comunicacion.objects.create(
            tipo="ENTRADA",
            fecha=timezone.now(),
            remitente="remitente@example.com",
            asunto="Notificación de tutela",
            mensaje="Contenido",
        )

        alerta = Alerta.objects.get(comunicacion=comunicacion, regla=self.regla)
        self.assertEqual(alerta.dias_restantes, 10)
        self.assertEqual(alerta.color_semaforo, "VERDE")

    def test_plazo_se_cuenta_en_hora_de_colombia(self):
        from datetime import date, datetime, timezone as tz
        self.regla.tipo_dias = "CALENDARIO"
        self.regla.save()
        # 1 de diciembre, 10:00 p. m. en Bogotá = 2 de diciembre 03:00 UTC.
        recibido = datetime(2026, 12, 2, 3, 0, tzinfo=tz.utc)
        with patch("django.utils.timezone.now", return_value=recibido):
            comunicacion = Comunicacion.objects.create(
                tipo="ENTRADA", fecha=recibido, remitente="a@ejemplo.com",
                asunto="Acción de tutela", mensaje="Contenido",
            )
        alerta = Alerta.objects.get(comunicacion=comunicacion, regla=self.regla)
        self.assertEqual(alerta.fecha_vencimiento, date(2026, 12, 11))

    def test_no_duplica_alerta_al_actualizar_comunicacion(self):
        comunicacion = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="a@ejemplo.com",
            asunto="Tutela", mensaje="Contenido",
        )
        comunicacion.mensaje = "Contenido actualizado"
        comunicacion.save()
        self.assertEqual(Alerta.objects.filter(comunicacion=comunicacion).count(), 1)


class FiltroDelegacionTest(TestCase):
    def test_filtro_activo_impide_delegar_aunque_coincida_una_regla(self):
        responsable = Responsable.objects.create(
            nombre="Operadora",
            correo="operadora@example.com",
            dependencia="Prueba",
        )
        Regla.objects.create(palabra="servicios", responsable=responsable)
        FiltroDelegacion.objects.create(palabra="promoción")
        comunicacion = Comunicacion.objects.create(
            tipo="ENTRADA",
            fecha=timezone.now(),
            remitente="remitente@example.com",
            asunto="Promoción de servicios",
            mensaje="Información comercial",
        )

        with patch("applications.comunicaciones.services.generar_pdf"):
            resultado = _radicar_si_aplica(comunicacion)

        comunicacion.refresh_from_db()
        # Toda entrada se radica; el filtro solo impide la delegación.
        self.assertTrue(resultado)
        self.assertIsNotNone(comunicacion.radicado)
        self.assertEqual(comunicacion.estado, "RADICADO")
        self.assertIsNone(comunicacion.responsable_id)
        self.assertFalse(
            comunicacion.historial_set.filter(accion="Delegacion automatica").exists()
        )


class ComunicacionObservacionTest(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_user(username="admin", password="12345")
        self.usuario.is_staff = True
        self.usuario.save()

    def test_crea_observacion_y_consecutivo_asociado(self):
        comunicacion = Comunicacion.objects.create(
            tipo="ENTRADA",
            fecha=timezone.now(),
            remitente="origen@example.com",
            asunto="Solicitud de información",
            mensaje="Necesitamos respuesta",
        )

        consecutivo = Consecutivo.objects.create(
            fecha=timezone.now().date(),
            dirigido_a="Secretaría",
            asunto=comunicacion.asunto,
            funcionario_responsable=self.usuario.get_full_name() or self.usuario.username,
            tipo_archivo="Respuesta",
            ubicacion="Archivo",
            consecutivo="N.1.014-0001-26",
        )

        observacion = ComunicacionObservacion.objects.create(
            comunicacion=comunicacion,
            usuario=self.usuario,
            texto="Se responde con el consecutivo N.1.014-0001-26",
            consecutivo=consecutivo,
        )

        self.assertEqual(observacion.consecutivo, consecutivo)
        self.assertTrue(ComunicacionObservacion.objects.filter(comunicacion=comunicacion).exists())

    def test_vista_crea_consecutivo_y_lo_asocia_a_entrada(self):
        self.client.login(username="admin", password="12345")
        comunicacion = Comunicacion.objects.create(
            tipo="ENTRADA",
            fecha=timezone.now(),
            remitente="origen@example.com",
            asunto="Solicitud de información",
            mensaje="Necesitamos respuesta",
        )

        # La ruta antigua "crear_consecutivo_entrada" se reemplazó por el
        # formulario de consecutivo con ?entrada_id= (bandeja de respuesta).
        response = self.client.post(
            reverse("home:consecutivo_consultor"),
            {
                "entrada_id": comunicacion.id,
                "dirigido_a": "Origen",
                "asunto": "Respuesta a la solicitud",
                "mensaje": "Contenido de la respuesta",
                "enviar_correo": "NO",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        comunicacion.refresh_from_db()
        self.assertTrue(comunicacion.consecutivo)
        consecutivo = Consecutivo.objects.get(consecutivo=comunicacion.consecutivo)
        self.assertEqual(consecutivo.comunicacion, comunicacion)
        self.assertTrue(
            ComunicacionObservacion.objects.filter(
                comunicacion=comunicacion,
                consecutivo__isnull=False,
            ).exists()
        )


class ComandoSincronizarGmailTest(TestCase):
    @patch("applications.comunicaciones.management.commands.sincronizar_gmail.sincronizar_gmail",
           return_value=(2, 0))
    def test_una_pasada(self, sincronizar):
        from io import StringIO
        from django.core.management import call_command
        salida = StringIO()
        call_command("sincronizar_gmail", stdout=salida)
        sincronizar.assert_called_once()
        self.assertIn("2 nuevos", salida.getvalue())

    @patch("applications.comunicaciones.management.commands.sincronizar_gmail.time.sleep",
           side_effect=[None, KeyboardInterrupt])
    @patch("applications.comunicaciones.management.commands.sincronizar_gmail.sincronizar_gmail")
    def test_continuo_sigue_aunque_falle_una_pasada(self, sincronizar, dormir):
        from io import StringIO
        from django.core.management import call_command
        from .services import GmailSyncError
        sincronizar.side_effect = [GmailSyncError("token vencido"), (1, 0)]
        salida, errores = StringIO(), StringIO()
        call_command("sincronizar_gmail", "--continuo", "--intervalo", "60", stdout=salida, stderr=errores)
        self.assertEqual(sincronizar.call_count, 2)
        self.assertIn("token vencido", errores.getvalue())
        self.assertIn("1 nuevos", salida.getvalue())
        dormir.assert_called_with(60)
