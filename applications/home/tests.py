from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from applications.comunicaciones.models import (
    Comunicacion,
    ComunicacionObservacion,
    Consecutivo,
    Historial,
    Responsable,
)


class ConsecutivoConsultorTest(TestCase):
    def setUp(self):
        consultor = Group.objects.create(name="Consultor")
        self.usuario = User.objects.create_user(
            username="consultor1",
            password="123456",
            first_name="Ana",
            last_name="Consultora",
        )
        self.usuario.groups.add(consultor)

    def test_consultor_guarda_consecutivo(self):
        self.client.force_login(self.usuario)

        response = self.client.post(
            reverse("home:consecutivo_consultor"),
            {
                "dirigido_a": "María Pérez",
                "cargo_destinatario": "Directora",
                "entidad_destinatario": "Entidad de prueba",
                "asunto": "Asunto de prueba",
                "referencia": "REF-001",
                "copia": "copia@ejemplo.com",
                "mensaje": "Contenido de prueba",
                "prioridad": "ALTA",
                "tipo": "SALIDA",
                "enviar_correo": "NO",
            },
        )

        self.assertRedirects(response, reverse("home:consulta_consecutivos"))
        consecutivo = Consecutivo.objects.get()
        self.assertEqual(consecutivo.usuario, self.usuario)
        self.assertEqual(consecutivo.dirigido_a, "MarÃ­a PÃ©rez")
        self.assertTrue(consecutivo.consecutivo.startswith("N.1.014-"))
        self.assertIn("Contenido de prueba", consecutivo.observaciones)

    def test_asocia_observaciones_de_entrada_y_registra_historial(self):
        self.client.force_login(self.usuario)
        entrada = Comunicacion.objects.create(
            tipo="ENTRADA",
            fecha=timezone.now(),
            remitente="origen@example.com",
            asunto="Solicitud de prueba",
            mensaje="Mensaje recibido",
        )
        observacion_1 = ComunicacionObservacion.objects.create(
            comunicacion=entrada,
            usuario=self.usuario,
            texto="Primera observación",
        )
        observacion_2 = ComunicacionObservacion.objects.create(
            comunicacion=entrada,
            usuario=self.usuario,
            texto="Segunda observación",
        )

        response = self.client.post(
            reverse("home:consecutivo_consultor"),
            {
                "entrada_id": entrada.id,
                "dirigido_a": "María Pérez",
                "asunto": "Respuesta a solicitud",
                "mensaje": "Contenido de la respuesta",
                "observacion_ids": [observacion_1.id, observacion_2.id],
            },
        )

        self.assertRedirects(response, reverse("home:consulta_consecutivos"))
        consecutivo = Consecutivo.objects.get()
        self.assertEqual(consecutivo.comunicacion, entrada)
        self.assertEqual(consecutivo.observaciones_registro.count(), 3)
        self.assertTrue(Historial.objects.filter(
            comunicacion=entrada,
            accion="Respuesta generada",
            descripcion__contains=consecutivo.consecutivo,
        ).exists())

        response = self.client.get(reverse("home:consulta_consecutivos"))
        self.assertContains(response, "Solicitud de prueba")
        self.assertContains(response, "Primera observación")

    def test_modal_crea_varias_observaciones_para_consecutivo(self):
        self.client.force_login(self.usuario)
        consecutivo = Consecutivo.objects.create(
            consecutivo="N.1.014-0001-26",
            fecha=timezone.localdate(),
            dirigido_a="Destinatario",
            asunto="Asunto",
            funcionario_responsable="Ana Consultora",
            tipo_archivo="Comunicación oficial",
            ubicacion="Archivo",
            usuario=self.usuario,
        )

        response = self.client.post(
            reverse("home:crear_observaciones_consecutivo", args=[consecutivo.id]),
            {"observaciones": ["Primera", "Segunda"]},
        )

        self.assertRedirects(response, reverse("home:consulta_consecutivos"))
        self.assertEqual(consecutivo.observaciones_registro.count(), 2)


class RolDeComunicacionesTest(TestCase):
    def setUp(self):
        self.admin_group = Group.objects.create(name="Administrador")
        self.transaccion_group = Group.objects.create(name="Transaccion")
        self.operador_group = Group.objects.create(name="Operador")

        self.admin_user = User.objects.create_user(username="admin1", password="123456", email="admin@test.com")
        self.transaccion_user = User.objects.create_user(username="trans1", password="123456", email="transaccion@test.com")
        self.operador_user = User.objects.create_user(username="oper1", password="123456", email="funcionario@test.com")

        self.admin_user.groups.add(self.admin_group)
        self.transaccion_user.groups.add(self.transaccion_group)
        self.operador_user.groups.add(self.operador_group)

        self.responsable = Responsable.objects.create(
            nombre="Funcionario",
            correo=self.operador_user.email,
            cargo="Analista",
            dependencia="Transacción",
            activo=True,
        )

        self.comunicacion_admin = Comunicacion.objects.create(
            tipo="ENTRADA",
            fecha=timezone.now(),
            remitente="origen@test.com",
            asunto="Asunto de prueba",
            mensaje="Mensaje de prueba",
            destinatarios="destino@test.com",
        )

        self.comunicacion_remitida = Comunicacion.objects.create(
            tipo="ENTRADA",
            fecha=timezone.now(),
            remitente="origen2@test.com",
            asunto="Asunto remitido",
            mensaje="Mensaje remitido",
            destinatarios="destino@test.com",
        )

        self.comunicacion_delegada = Comunicacion.objects.create(
            tipo="SALIDA",
            fecha=timezone.now(),
            remitente="origen3@test.com",
            asunto="Asunto delegado",
            mensaje="Mensaje delegado",
            destinatarios="destino@test.com",
            responsable=self.responsable,
            estado="DELEGADO",
        )

        Historial.objects.create(
            comunicacion=self.comunicacion_remitida,
            usuario=self.admin_user,
            accion="Remitido a Transaccion",
            descripcion="Remitido por administrador",
        )

    def test_admin_puede_remitir_comunicaciones_a_transaccion(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse("home:remitir_a_transaccion"),
            {"remitidos": [str(self.comunicacion_remitida.id)]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Historial.objects.filter(
            comunicacion=self.comunicacion_remitida,
            accion="Remitido a Transaccion",
        ).exists())

    def test_transaccion_ve_solo_los_correos_remitidos_por_admin(self):
        self.client.force_login(self.transaccion_user)
        response = self.client.get(reverse("home:entrada"))

        self.assertEqual(response.status_code, 200)
        comunicaciones = list(response.context["comunicaciones"])
        self.assertEqual(len(comunicaciones), 1)
        self.assertEqual(comunicaciones[0].id, self.comunicacion_remitida.id)

    def test_admin_ve_toda_la_sincronizacion_de_entradas_y_salidas(self):
        self.client.force_login(self.admin_user)

        entrada_response = self.client.get(reverse("home:entrada"))
        salida_response = self.client.get(reverse("home:salida"))

        self.assertEqual(entrada_response.status_code, 200)
        self.assertEqual(salida_response.status_code, 200)
        self.assertEqual(len(list(entrada_response.context["comunicaciones"])), 2)
        self.assertEqual(len(list(salida_response.context["comunicaciones"])), 1)

    def test_operador_ve_solo_los_correos_delegados_a_su_correo(self):
        self.client.force_login(self.operador_user)
        response = self.client.get(reverse("home:salida"))

        self.assertEqual(response.status_code, 200)
        comunicaciones = list(response.context["comunicaciones"])
        self.assertEqual(len(comunicaciones), 1)
        self.assertEqual(comunicaciones[0].id, self.comunicacion_delegada.id)

    def test_todos_los_roles_pueden_abrir_el_formulario_de_consecutivo(self):
        for usuario in (self.admin_user, self.transaccion_user, self.operador_user):
            with self.subTest(usuario=usuario.username):
                self.client.force_login(usuario)
                response = self.client.get(reverse("home:consecutivo_consultor"))
                self.assertEqual(response.status_code, 200)
