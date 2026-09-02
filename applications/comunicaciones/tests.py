from django.test import TestCase
from django.utils import timezone

from .models import Alerta, Comunicacion, ReglaAlerta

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
