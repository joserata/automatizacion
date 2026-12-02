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

        response = self.client.post(
            reverse("home:crear_consecutivo_entrada", args=[comunicacion.id]),
            {},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        comunicacion.refresh_from_db()
        self.assertTrue(comunicacion.consecutivo)
        self.assertTrue(
            ComunicacionObservacion.objects.filter(
                comunicacion=comunicacion,
                consecutivo__isnull=False,
            ).exists()
        )
