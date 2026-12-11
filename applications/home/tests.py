from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from unittest.mock import MagicMock, patch
import base64
import email
import email.policy
import shutil
import tempfile
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image

_MEDIA_PRUEBAS = tempfile.mkdtemp(prefix="media_pruebas_")


def _png(nombre="firma.png"):
    buffer = BytesIO()
    Image.new("RGBA", (120, 50), (0, 0, 0, 0)).save(buffer, format="PNG")
    return SimpleUploadedFile(nombre, buffer.getvalue(), content_type="image/png")


def _dar_firma(usuario):
    from applications.usuarios.models import FirmaUsuario
    return FirmaUsuario.objects.create(usuario=usuario, imagen=_png())


def tearDownModule():
    shutil.rmtree(_MEDIA_PRUEBAS, ignore_errors=True)

from applications.comunicaciones.models import (
    Comunicacion,
    ComunicacionObservacion,
    Consecutivo,
    Asignacion,
    FiltroDelegacion,
    Historial,
    Responsable,
)


@override_settings(MEDIA_ROOT=_MEDIA_PRUEBAS)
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
        _dar_firma(self.usuario)

    @patch("applications.comunicaciones.drive_service.subir_pdf_a_drive")
    def test_consultor_guarda_consecutivo(self, subir_pdf_a_drive):
        subir_pdf_a_drive.return_value = {
            "id": "drive-file-id",
            "webViewLink": "https://drive.google.com/file/d/drive-file-id/view",
        }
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
        self.assertEqual(consecutivo.dirigido_a, "María Pérez")
        self.assertTrue(consecutivo.consecutivo.startswith("N.1.014-"))
        self.assertIn("Contenido de prueba", consecutivo.observaciones)
        subir_pdf_a_drive.assert_called_once()
        self.assertEqual(subir_pdf_a_drive.call_args.kwargs["tipo"], "SALIDA")
        self.assertEqual(consecutivo.ubicacion, "https://drive.google.com/file/d/drive-file-id/view")
        response = self.client.get(reverse("home:consulta_consecutivos"))
        self.assertContains(response, "Abrir en Drive")

    @patch("applications.comunicaciones.drive_service.subir_pdf_a_drive")
    def test_asocia_observaciones_de_entrada_y_registra_historial(self, subir_pdf_a_drive):
        subir_pdf_a_drive.return_value = {
            "id": "drive-file-id",
            "webViewLink": "https://drive.google.com/file/d/drive-file-id/view",
        }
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
            # Así la deja el botón "Remitir a Transacción".
            remitido_transaccion=True,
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

    def test_boton_remitir_marca_y_registra_historial(self):
        self.client.force_login(self.admin_user)
        r = self.client.post(reverse("home:remitir_transaccion"), {"ids[]": [self.comunicacion_admin.id]})
        self.assertEqual(r.json()["cantidad"], 1)
        self.comunicacion_admin.refresh_from_db()
        self.assertTrue(self.comunicacion_admin.remitido_transaccion)
        self.assertIsNotNone(self.comunicacion_admin.fecha_remision)
        self.assertTrue(Historial.objects.filter(
            comunicacion=self.comunicacion_admin, accion="Remitido a Transaccion").exists())

    def test_solo_administrador_puede_remitir(self):
        for usuario, url, campo in (
            (self.operador_user, "home:remitir_transaccion", "ids[]"),
            (self.transaccion_user, "home:remitir_a_transaccion", "remitidos"),
        ):
            self.client.force_login(usuario)
            r = self.client.post(reverse(url), {campo: [self.comunicacion_admin.id]})
            self.assertEqual(r.status_code, 403)
        self.comunicacion_admin.refresh_from_db()
        self.assertFalse(self.comunicacion_admin.remitido_transaccion)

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
        # Salidas ya no lista correos de Gmail sino consecutivos (no hay ninguno aquí).
        self.assertEqual(len(list(salida_response.context["consecutivos"])), 0)

    def test_operador_ve_solo_las_entradas_delegadas_a_su_correo(self):
        comunicacion_delegada = Comunicacion.objects.create(
            tipo="ENTRADA",
            fecha=timezone.now(),
            remitente="origen3@test.com",
            asunto="Entrada delegada",
            mensaje="Mensaje delegado",
            destinatarios="destino@test.com",
            estado="DELEGADO",
        )
        otro_responsable = Responsable.objects.create(
            nombre="Responsable principal",
            correo="principal@test.com",
            dependencia="Transacción",
            activo=True,
        )
        comunicacion_delegada.responsable = otro_responsable
        comunicacion_delegada.save(update_fields=["responsable"])
        Asignacion.objects.create(
            comunicacion=comunicacion_delegada,
            responsable=self.responsable,
            usuario_asignador=self.admin_user,
        )
        responsable_ajeno = Responsable.objects.create(
            nombre="Otro funcionario",
            correo="otro@test.com",
            dependencia="Transacción",
            activo=True,
        )
        otra_delegacion = Comunicacion.objects.create(
            tipo="ENTRADA",
            fecha=timezone.now(),
            remitente="origen4@test.com",
            asunto="Delegación de otra persona",
            mensaje="Mensaje no asignado al operador",
            responsable=responsable_ajeno,
            estado="DELEGADO",
        )
        Asignacion.objects.create(
            comunicacion=otra_delegacion,
            responsable=responsable_ajeno,
            usuario_asignador=self.admin_user,
        )

        self.client.force_login(self.operador_user)
        response = self.client.get(reverse("home:entrada"))

        self.assertEqual(response.status_code, 200)
        comunicaciones = list(response.context["comunicaciones"])
        self.assertEqual(len(comunicaciones), 1)
        self.assertEqual(comunicaciones[0].id, comunicacion_delegada.id)

    def test_administrador_puede_configurar_filtros_de_delegacion(self):
        self.client.force_login(self.admin_user)
        response = self.client.get(reverse("home:filtros_delegacion"))
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            reverse("home:filtros_delegacion"),
            {"palabra": "promoción"},
        )
        self.assertRedirects(response, reverse("home:filtros_delegacion"))
        filtro = FiltroDelegacion.objects.get(palabra="promoción")

        self.client.post(
            reverse("home:cambiar_estado_filtro_delegacion", args=[filtro.id])
        )
        filtro.refresh_from_db()
        self.assertFalse(filtro.activo)

    def test_todos_los_roles_pueden_abrir_el_formulario_de_consecutivo(self):
        for usuario in (self.admin_user, self.transaccion_user, self.operador_user):
            with self.subTest(usuario=usuario.username):
                self.client.force_login(usuario)
                response = self.client.get(reverse("home:consecutivo_consultor"))
                self.assertEqual(response.status_code, 200)


@patch("applications.home.views._servicio_gmail", return_value=object())
@patch("applications.home.views._enviar_delegacion_gmail", return_value=True)
class BandejaDelegacionTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="admin_bandeja", password="x")
        self.admin.groups.add(Group.objects.create(name="Administrador"))
        self.operador = User.objects.create_user(username="oper_bandeja", password="x")
        self.operador.groups.add(Group.objects.create(name="Operador"))
        self.r1 = Responsable.objects.create(nombre="Uno", correo="uno@test.com", dependencia="D1")
        self.r2 = Responsable.objects.create(nombre="Dos", correo="dos@test.com", dependencia="D2")

        def entrada(**extra):
            return Comunicacion.objects.create(
                tipo="ENTRADA", fecha=timezone.now(), remitente="x@test.com",
                asunto="Prueba", mensaje="Hola", **extra,
            )

        self.libre1 = entrada(radicado="RAD-T-1")
        self.libre2 = entrada(radicado="RAD-T-2")
        self.asignada = entrada(radicado="RAD-T-3", responsable=self.r1, estado="DELEGADO")
        self.url = reverse("home:delegar_bandeja")
        self.volver = reverse("home:bandeja_respuesta")

    def test_bandeja_muestra_menu_de_delegacion_al_admin(self, enviar, servicio):
        self.client.force_login(self.admin)
        r = self.client.get(self.volver + "?filtro=todas")
        self.assertContains(r, 'id="fabDelegar"')
        self.assertEqual(len(r.context["sin_asignar"]), 2)

    def test_operador_no_puede_delegar(self, enviar, servicio):
        self.client.force_login(self.operador)
        r = self.client.get(self.volver)
        self.assertNotContains(r, 'id="fabDelegar"')
        self.client.post(self.url, {"modo": "asignar", "responsable_id": self.r1.id,
                                    "comunicacion_ids": [self.libre1.id], "next": self.volver})
        self.libre1.refresh_from_db()
        self.assertIsNone(self.libre1.responsable_id)

    def test_asignar_varias_sin_responsable(self, enviar, servicio):
        self.client.force_login(self.admin)
        r = self.client.post(self.url, {
            "modo": "asignar", "responsable_id": self.r2.id, "observacion": "Urgente",
            "comunicacion_ids": [self.libre1.id, self.libre2.id, self.asignada.id],
            "next": self.volver,
        })
        self.assertRedirects(r, self.volver, fetch_redirect_response=False)
        for c in (self.libre1, self.libre2):
            c.refresh_from_db()
            self.assertEqual(c.responsable, self.r2)
            self.assertEqual(c.estado, "DELEGADO")
            self.assertTrue(Asignacion.objects.filter(comunicacion=c, responsable=self.r2, activa=True).exists())
            self.assertTrue(Historial.objects.filter(comunicacion=c, accion="Delegacion manual").exists())
        # La que ya tenía responsable no se toca desde "Asignar".
        self.asignada.refresh_from_db()
        self.assertEqual(self.asignada.responsable, self.r1)
        self.assertEqual(enviar.call_count, 2)

    def test_reasignar_reemplaza_responsable(self, enviar, servicio):
        Asignacion.objects.create(comunicacion=self.asignada, responsable=self.r1, activa=True)
        self.client.force_login(self.admin)
        self.client.post(self.url, {
            "modo": "reasignar", "comunicacion_id": self.asignada.id,
            "responsable_id": self.r2.id, "observacion": "Cambio de área", "next": self.volver,
        })
        self.asignada.refresh_from_db()
        self.assertEqual(self.asignada.responsable, self.r2)
        self.assertFalse(Asignacion.objects.filter(comunicacion=self.asignada, responsable=self.r1, activa=True).exists())
        self.assertTrue(Asignacion.objects.filter(comunicacion=self.asignada, responsable=self.r2, activa=True).exists())
        h = Historial.objects.get(comunicacion=self.asignada, accion="Reasignacion manual")
        self.assertIn("De Uno a Dos", h.descripcion)
        self.assertIn("Cambio de área", h.descripcion)

    def test_reasignar_manteniendo_actual(self, enviar, servicio):
        self.client.force_login(self.admin)
        self.client.post(self.url, {
            "modo": "reasignar", "comunicacion_id": self.asignada.id, "mantener_actual": "1",
            "responsable_id": self.r2.id, "observacion": "Apoyo", "next": self.volver,
        })
        self.asignada.refresh_from_db()
        self.assertEqual(self.asignada.responsable, self.r1)
        self.assertTrue(Asignacion.objects.filter(comunicacion=self.asignada, responsable=self.r2, activa=True).exists())

    def test_reasignar_exige_motivo(self, enviar, servicio):
        self.client.force_login(self.admin)
        self.client.post(self.url, {
            "modo": "reasignar", "comunicacion_id": self.asignada.id,
            "responsable_id": self.r2.id, "observacion": "", "next": self.volver,
        })
        self.asignada.refresh_from_db()
        self.assertEqual(self.asignada.responsable, self.r1)
        enviar.assert_not_called()

    def test_next_externo_no_se_sigue(self, enviar, servicio):
        self.client.force_login(self.admin)
        r = self.client.post(self.url, {"modo": "asignar", "responsable_id": self.r1.id,
                                        "comunicacion_ids": [self.libre1.id], "next": "https://evil.com/"})
        self.assertRedirects(r, self.volver, fetch_redirect_response=False)


@patch("applications.comunicaciones.services.generar_pdf")
@patch("applications.comunicaciones.services._servicio_gmail", return_value=object())
@patch("applications.comunicaciones.services._enviar_delegacion_gmail", return_value=False)
class SincronizacionRespetaDelegacionManualTest(TestCase):
    def setUp(self):
        from applications.comunicaciones.models import Regla
        self.r_regla = Responsable.objects.create(nombre="Regla", correo="regla@test.com", dependencia="D")
        self.r_manual = Responsable.objects.create(nombre="Manual", correo="manual@test.com", dependencia="D")
        Regla.objects.create(palabra="soporte", responsable=self.r_regla)
        self.c = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="x@test.com",
            asunto="Solicitud de soporte", mensaje="...", radicado="RAD-T-9",
            responsable=self.r_regla, estado="DELEGADO",
        )

    def test_regla_vuelve_a_aplicar_sin_delegacion_manual(self, enviar, servicio, pdf):
        from applications.comunicaciones.services import _radicar_si_aplica
        self.c.responsable = self.r_manual
        self.c.save()
        _radicar_si_aplica(self.c)
        self.c.refresh_from_db()
        self.assertEqual(self.c.responsable, self.r_regla)

    def test_reasignacion_manual_se_conserva(self, enviar, servicio, pdf):
        from applications.comunicaciones.services import _radicar_si_aplica
        self.c.responsable = self.r_manual
        self.c.save()
        Historial.objects.create(comunicacion=self.c, accion="Reasignacion manual", descripcion="De Regla a Manual")
        _radicar_si_aplica(self.c)
        self.c.refresh_from_db()
        self.assertEqual(self.c.responsable, self.r_manual)


class NumeracionUnicaTest(TestCase):
    def test_siguiente_usa_el_mayor_entre_respuestas_y_salidas(self):
        from applications.comunicaciones.numeracion import siguiente_consecutivo
        hoy = timezone.localdate()
        sufijo = str(hoy.year)[2:]
        Consecutivo.objects.create(
            consecutivo=f"N.1.014-0020-{sufijo}", fecha=hoy, dirigido_a="X", asunto="A",
            funcionario_responsable="F", tipo_archivo="T", ubicacion="U",
        )
        Comunicacion.objects.create(
            tipo="SALIDA", fecha=timezone.now(), remitente="a@test.com", asunto="S",
            mensaje="m", consecutivo=f"N.1.014-0038-{sufijo}",
        )
        # Un número de otro año no cuenta.
        Comunicacion.objects.create(
            tipo="SALIDA", fecha=timezone.now(), remitente="a@test.com", asunto="S2",
            mensaje="m", consecutivo="N.1.014-0999-99",
        )
        self.assertEqual(siguiente_consecutivo(hoy.year), f"N.1.014-0039-{sufijo}")


@patch("applications.comunicaciones.services.generar_pdf")
class AvisoDelegacionSinConsecutivoTest(TestCase):
    def _salida(self, **extra):
        datos = dict(tipo="SALIDA", fecha=timezone.now(), remitente="yo@test.com",
                     asunto="Asunto", mensaje="Contenido normal", gmail_id="g-normal")
        datos.update(extra)
        return Comunicacion.objects.create(**datos)

    def test_aviso_por_texto_no_recibe_consecutivo(self, pdf):
        from applications.comunicaciones.services import (
            MARCA_AVISO_DELEGACION, _generar_consecutivo_salida,
        )
        c = self._salida(mensaje=f"{MARCA_AVISO_DELEGACION}\nRADICADO: X", gmail_id="g1")
        self.assertFalse(_generar_consecutivo_salida(c))
        c.refresh_from_db()
        self.assertIsNone(c.consecutivo)
        self.assertTrue(c.es_aviso_sistema)

    def test_aviso_por_gmail_id_no_recibe_consecutivo(self, pdf):
        from applications.comunicaciones.services import _generar_consecutivo_salida
        c = self._salida(gmail_id="abc123")
        Historial.objects.create(comunicacion=c, accion="Correo de delegacion enviado",
                                 descripcion="Enviado a: X <x@test.com> | Gmail ID: abc123")
        self.assertFalse(_generar_consecutivo_salida(c))
        c.refresh_from_db()
        self.assertIsNone(c.consecutivo)

    def test_salida_real_si_recibe_consecutivo(self, pdf):
        from applications.comunicaciones.services import _generar_consecutivo_salida
        c = self._salida()
        self.assertTrue(_generar_consecutivo_salida(c))
        c.refresh_from_db()
        self.assertTrue(c.consecutivo.startswith("N.1.014-0001-"))

    def test_pantalla_salidas_muestra_consecutivos_y_no_correos(self, pdf):
        admin = User.objects.create_superuser("adm_salidas", "a@test.com", "x")
        self._salida(asunto="Correo enviado desde Gmail", gmail_id="g-real")
        Consecutivo.objects.create(
            consecutivo="N.1.014-0500-99", fecha=timezone.localdate(), dirigido_a="Destino",
            asunto="Oficio oficial", funcionario_responsable="F", tipo_archivo="T", ubicacion="U",
        )
        self.client.force_login(admin)
        r = self.client.get(reverse("home:salida"))
        asuntos = [c.asunto for c in r.context["consecutivos"]]
        self.assertEqual(asuntos, ["Oficio oficial"])
        self.assertNotContains(r, "Correo enviado desde Gmail")


class SincronizacionSoloEntradasTest(TestCase):
    @patch("applications.comunicaciones.services._servicio_gmail", return_value=object())
    @patch("applications.comunicaciones.services._mensajes", return_value=[])
    def test_no_lee_enviados(self, mensajes, servicio):
        from applications.comunicaciones.services import sincronizar_gmail
        sincronizar_gmail()
        etiquetas = [llamada.args[1] for llamada in mensajes.call_args_list]
        self.assertEqual(etiquetas, ["INBOX"])



def _correo_enviado(servicio):
    """Decodifica el mensaje que se pasó a Gmail (mock)."""
    envio = servicio.return_value.users.return_value.messages.return_value.send
    raw = envio.call_args.kwargs["body"]["raw"]
    return email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=email.policy.default)


@override_settings(MEDIA_ROOT=_MEDIA_PRUEBAS)
@patch("applications.comunicaciones.drive_service.subir_pdf_a_drive",
       return_value={"id": "d1", "webViewLink": "https://drive.google.com/file/d/d1/view"})
@patch("applications.home.views._servicio_gmail")
class FirmaYEnvioTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("admin_firma", password="x", first_name="Ada", last_name="Admin")
        self.admin.groups.add(Group.objects.create(name="Administrador"))
        self.consultor = User.objects.create_user("cons_firma", password="x")
        self.consultor.groups.add(Group.objects.create(name="Consultor"))
        self.operador = User.objects.create_user("oper_firma", password="x")
        self.operador.groups.add(Group.objects.create(name="Operador"))
        self.url = reverse("home:consecutivo_consultor")
        self.entrada = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), radicado="RAD-T-77",
            remitente='"Pedro Pérez" <pedro@externo.com>', asunto="Solicitud", mensaje="Hola",
        )

    def _datos(self, **extra):
        datos = {"dirigido_a": "Pedro Pérez", "asunto": "Respuesta", "mensaje": "Contenido",
                 "enviar_correo": "SI", "correo_destinatario": "pedro@externo.com"}
        datos.update(extra)
        return datos

    def test_admin_firma_desde_cero_y_envia_con_pdf(self, gmail, drive):
        _dar_firma(self.admin)
        self.client.force_login(self.admin)
        self.client.post(self.url, self._datos(copia="jefe@unal.edu.co"))
        c = Consecutivo.objects.get()
        self.assertEqual(c.estado_flujo, "AUTORIZADO")
        self.assertEqual(c.firmado_por, self.admin)
        self.assertTrue(c.documento)
        self.assertEqual(c.fecha_envio, timezone.localdate())
        msg = _correo_enviado(gmail)
        self.assertEqual(msg["To"], "pedro@externo.com")
        self.assertEqual(msg["Cc"], "jefe@unal.edu.co")
        self.assertIn(c.consecutivo, msg["Subject"])
        adjuntos = [p.get_filename() for p in msg.iter_attachments()]
        self.assertEqual(adjuntos, [f"{c.consecutivo}.pdf"])

    def test_respuesta_prellenada_y_registrada_en_historial(self, gmail, drive):
        _dar_firma(self.consultor)
        self.client.force_login(self.consultor)
        r = self.client.get(f"{self.url}?entrada_id={self.entrada.id}")
        self.assertContains(r, 'value="pedro@externo.com"')
        self.client.post(self.url, self._datos(entrada_id=self.entrada.id))
        c = Consecutivo.objects.get()
        self.assertIn("RAD-T-77", _correo_enviado(gmail)["Subject"])
        self.assertTrue(Historial.objects.filter(comunicacion=self.entrada, accion="Respuesta enviada").exists())

    def test_sin_envio_no_manda_correo(self, gmail, drive):
        _dar_firma(self.admin)
        self.client.force_login(self.admin)
        self.client.post(self.url, self._datos(enviar_correo="NO"))
        self.assertEqual(Consecutivo.objects.get().estado_flujo, "AUTORIZADO")
        gmail.assert_not_called()

    def test_enviar_sin_correo_no_crea_nada(self, gmail, drive):
        _dar_firma(self.admin)
        self.client.force_login(self.admin)
        self.client.post(self.url, self._datos(correo_destinatario=""))
        self.assertFalse(Consecutivo.objects.exists())

    def test_autorizador_sin_firma_queda_en_borrador(self, gmail, drive):
        self.client.force_login(self.admin)
        self.client.post(self.url, self._datos())
        c = Consecutivo.objects.get()
        self.assertEqual(c.estado_flujo, "BORRADOR")
        gmail.assert_not_called()
        r = self.client.post(reverse("home:firmar_consecutivo", args=[c.id]))
        self.assertTrue(r["Location"].startswith(reverse("mi_firma")))
        c.refresh_from_db()
        self.assertEqual(c.estado_flujo, "BORRADOR")

    def test_borrador_de_operador_se_envia_al_firmar(self, gmail, drive):
        self.client.force_login(self.operador)
        self.client.post(self.url, self._datos())
        c = Consecutivo.objects.get()
        self.assertEqual(c.estado_flujo, "BORRADOR")
        self.assertTrue(c.enviar_correo)
        gmail.assert_not_called()

        _dar_firma(self.consultor)
        self.client.force_login(self.consultor)
        self.client.post(reverse("home:firmar_consecutivo", args=[c.id]))
        c.refresh_from_db()
        self.assertEqual(c.estado_flujo, "AUTORIZADO")
        self.assertEqual(c.firmado_por, self.consultor)
        self.assertEqual(c.fecha_envio, timezone.localdate())
        self.assertEqual(_correo_enviado(gmail)["To"], "pedro@externo.com")

    def test_fallo_de_gmail_no_revierte_la_firma(self, gmail, drive):
        gmail.side_effect = RuntimeError("sin conexion")
        _dar_firma(self.admin)
        self.client.force_login(self.admin)
        self.client.post(self.url, self._datos())
        c = Consecutivo.objects.get()
        self.assertEqual(c.estado_flujo, "AUTORIZADO")
        self.assertIsNone(c.fecha_envio)

    def test_pdf_usa_la_firma_de_quien_firma(self, gmail, drive):
        _dar_firma(self.admin)
        self.client.force_login(self.admin)
        with patch("reportlab.pdfgen.canvas.Canvas.drawImage") as dibujar:
            self.client.post(self.url, self._datos(enviar_correo="NO"))
        rutas = [str(llamada.args[0]) for llamada in dibujar.call_args_list]
        self.assertTrue(any("firmas" in r for r in rutas), rutas)


@override_settings(MEDIA_ROOT=_MEDIA_PRUEBAS)
class MiFirmaTest(TestCase):
    def setUp(self):
        self.consultor = User.objects.create_user("cons_mf", password="x")
        self.consultor.groups.add(Group.objects.create(name="Consultor"))
        self.operador = User.objects.create_user("oper_mf", password="x")
        self.operador.groups.add(Group.objects.create(name="Operador"))

    def test_carga_y_reemplazo(self):
        from applications.usuarios.models import FirmaUsuario
        self.client.force_login(self.consultor)
        self.client.post(reverse("mi_firma"), {"imagen": _png()})
        primera = FirmaUsuario.objects.get(usuario=self.consultor).imagen.name
        self.client.post(reverse("mi_firma"), {"imagen": _png("otra.png")})
        segunda = FirmaUsuario.objects.get(usuario=self.consultor).imagen.name
        self.assertNotEqual(primera, segunda)
        self.assertEqual(self.client.get(reverse("ver_mi_firma")).status_code, 200)

    def test_rechaza_archivo_que_no_es_imagen(self):
        from applications.usuarios.models import FirmaUsuario
        self.client.force_login(self.consultor)
        falso = SimpleUploadedFile("firma.png", b"no soy imagen", content_type="image/png")
        self.client.post(reverse("mi_firma"), {"imagen": falso})
        self.assertFalse(FirmaUsuario.objects.exists())

    def test_operador_no_tiene_acceso(self):
        self.client.force_login(self.operador)
        self.assertEqual(self.client.get(reverse("mi_firma")).status_code, 403)



class ColumnaEnvioSalidasTest(TestCase):
    def test_estados_de_envio(self):
        admin = User.objects.create_superuser("adm_envio", "a@test.com", "x")
        base = dict(fecha=timezone.localdate(), dirigido_a="D", funcionario_responsable="F",
                    tipo_archivo="T", ubicacion="U")
        Consecutivo.objects.create(consecutivo="N.1.014-0901-99", asunto="A1", estado_flujo="AUTORIZADO",
                                   enviar_correo=True, correo_destinatario="uno@x.com",
                                   fecha_envio=timezone.localdate(), **base)
        Consecutivo.objects.create(consecutivo="N.1.014-0902-99", asunto="A2", estado_flujo="BORRADOR",
                                   enviar_correo=True, correo_destinatario="dos@x.com", **base)
        Consecutivo.objects.create(consecutivo="N.1.014-0903-99", asunto="A3", estado_flujo="AUTORIZADO",
                                   enviar_correo=True, correo_destinatario="tres@x.com", **base)
        Consecutivo.objects.create(consecutivo="N.1.014-0904-99", asunto="A4", estado_flujo="AUTORIZADO",
                                   enviar_correo=False, **base)
        self.client.force_login(admin)
        r = self.client.get(reverse("home:salida"))
        self.assertContains(r, "Enviado")
        self.assertContains(r, "uno@x.com")
        self.assertContains(r, "Se enviará al firmar")
        self.assertContains(r, "No se pudo enviar")
        self.assertContains(r, "No se envía")



@patch("applications.comunicaciones.services.generar_pdf")
@patch("applications.comunicaciones.services._servicio_gmail", return_value=object())
@patch("applications.comunicaciones.services._enviar_delegacion_gmail", return_value=True)
class TodaEntradaSeRadicaTest(TestCase):
    def setUp(self):
        from applications.comunicaciones.models import Regla
        self.r = Responsable.objects.create(nombre="R", correo="r@test.com", dependencia="D")
        Regla.objects.create(palabra="soporte", responsable=self.r)

    def _entrada(self, asunto):
        return Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="x@test.com",
            asunto=asunto, mensaje="...",
        )

    def test_sin_regla_se_radica_y_queda_sin_asignar(self, enviar, servicio, pdf):
        from applications.comunicaciones.services import _radicar_si_aplica
        c = self._entrada("Cambio de clave")
        self.assertTrue(_radicar_si_aplica(c))
        c.refresh_from_db()
        self.assertTrue(c.radicado.startswith(f"RAD-{c.fecha.year}-"))
        self.assertEqual(c.estado, "RADICADO")
        self.assertIsNone(c.responsable_id)
        pdf.assert_called_once_with(c)
        enviar.assert_not_called()

    def test_con_regla_se_radica_y_delega(self, enviar, servicio, pdf):
        from applications.comunicaciones.services import _radicar_si_aplica
        c = self._entrada("Solicitud de soporte")
        _radicar_si_aplica(c)
        c.refresh_from_db()
        self.assertIsNotNone(c.radicado)
        self.assertEqual(c.responsable, self.r)
        self.assertEqual(c.estado, "DELEGADO")
        enviar.assert_called_once()
        pdf.assert_called_once()

    def test_filtro_impide_delegar_pero_no_radicar(self, enviar, servicio, pdf):
        from applications.comunicaciones.services import _radicar_si_aplica
        FiltroDelegacion.objects.create(palabra="promoción")
        c = self._entrada("Promoción de soporte")
        _radicar_si_aplica(c)
        c.refresh_from_db()
        self.assertIsNotNone(c.radicado)
        self.assertIsNone(c.responsable_id)
        pdf.assert_called_once()

    def test_numeracion_consecutiva_y_sin_renumerar(self, enviar, servicio, pdf):
        from applications.comunicaciones.services import _radicar_si_aplica
        anio = timezone.now().year
        Comunicacion.objects.create(tipo="ENTRADA", fecha=timezone.now(), remitente="a@test.com",
                                    asunto="vieja", mensaje="m", radicado=f"RAD-{anio}-000041")
        c = self._entrada("Nueva")
        _radicar_si_aplica(c)
        c.refresh_from_db()
        self.assertEqual(c.radicado, f"RAD-{anio}-000042")
        # Volver a procesarla no cambia su número.
        self.assertFalse(_radicar_si_aplica(c))
        c.refresh_from_db()
        self.assertEqual(c.radicado, f"RAD-{anio}-000042")


class NovedadesEntradasTest(TestCase):
    def test_firma_cambia_al_llegar_un_correo(self):
        admin = User.objects.create_superuser("adm_nov", "a@test.com", "x")
        self.client.force_login(admin)
        url = reverse("home:novedades_entradas")
        antes = self.client.get(url).json()["firma"]
        self.assertContains(self.client.get(reverse("home:entrada")), f'"{antes}"')
        Comunicacion.objects.create(tipo="ENTRADA", fecha=timezone.now(), remitente="x@test.com",
                                    asunto="Nuevo", mensaje="m")
        despues = self.client.get(url).json()["firma"]
        self.assertNotEqual(antes, despues)

    def test_requiere_sesion(self):
        r = self.client.get(reverse("home:novedades_entradas"))
        self.assertEqual(r.status_code, 302)


class CicloRespuestaEnBandejaTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("adm_ciclo", "a@test.com", "x")
        self.entrada = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), radicado="RAD-T-88",
            remitente="p@externo.com", asunto="Pregunta", mensaje="m",
        )
        self.borrador = Consecutivo.objects.create(
            consecutivo="N.1.014-0800-99", fecha=timezone.localdate(), dirigido_a="P", asunto="Resp",
            funcionario_responsable="F", tipo_archivo="T", ubicacion="U", comunicacion=self.entrada,
            usuario=self.admin, estado_flujo="EN_TRAMITE", enviar_correo=True,
            correo_destinatario="malo@externo.com",
        )

    def test_bandeja_muestra_respuesta_en_curso_y_pliega_formulario(self):
        self.client.force_login(self.admin)
        r = self.client.get(f"{reverse('home:bandeja_respuesta')}?filtro=todas&entrada_id={self.entrada.id}")
        self.assertContains(r, "N.1.014-0800-99")
        self.assertContains(r, "Con observaciones")
        self.assertContains(r, reverse("home:editar_consecutivo", args=[self.borrador.id]))
        self.assertTrue(r.context["respuesta_en_curso"])
        self.assertContains(r, 'id="bloqueNuevaRespuesta" hidden')

    def test_editar_corrige_correo_y_envio(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("home:editar_consecutivo", args=[self.borrador.id]), {
            "dirigido_a": "P", "asunto": "Resp", "mensaje": "Corregido",
            "correo_destinatario": "bueno@externo.com", "enviar_correo": "SI",
        })
        self.borrador.refresh_from_db()
        self.assertEqual(self.borrador.correo_destinatario, "bueno@externo.com")
        self.assertTrue(self.borrador.enviar_correo)
        self.assertEqual(self.borrador.estado_flujo, "BORRADOR")


@override_settings(MEDIA_ROOT=_MEDIA_PRUEBAS)
@patch("applications.comunicaciones.drive_service.subir_pdf_a_drive", return_value=None)
@patch("applications.comunicaciones.services._servicio_gmail")
class AvisosEntreUsuariosTest(TestCase):
    def setUp(self):
        self.consultor = User.objects.create_user("cons_av", "cons@unal.edu.co", "x")
        self.consultor.groups.add(Group.objects.create(name="Consultor"))
        _dar_firma(self.consultor)
        self.operador = User.objects.create_user("oper_av", "oper@unal.edu.co", "x")
        self.operador.groups.add(Group.objects.create(name="Operador"))

    def _destinatarios(self, gmail):
        envio = gmail.return_value.users.return_value.messages.return_value.send
        salida = []
        for llamada in envio.call_args_list:
            msg = email.message_from_bytes(base64.urlsafe_b64decode(llamada.kwargs["body"]["raw"]),
                                           policy=email.policy.default)
            salida.append((msg["To"], msg["Subject"]))
        return salida

    def _crear_borrador(self):
        self.client.force_login(self.operador)
        self.client.post(reverse("home:consecutivo_consultor"), {
            "dirigido_a": "P", "asunto": "Oficio", "mensaje": "Texto", "enviar_correo": "NO",
        })
        return Consecutivo.objects.get()

    def test_campana_muestra_pendientes_por_rol(self, gmail, drive):
        c = self._crear_borrador()
        self.client.force_login(self.consultor)
        r = self.client.get(reverse("home:salida"))
        self.assertEqual(r.context["avisos_total"], 1)
        self.assertContains(r, "1 consecutivo por revisar y firmar")

        c.estado_flujo = "EN_TRAMITE"
        c.save()
        self.client.force_login(self.operador)
        r = self.client.get(reverse("home:salida"))
        self.assertContains(r, "1 consecutivo con observaciones por corregir")

    def test_operador_ve_radicados_por_responder(self, gmail, drive):
        r_op = Responsable.objects.create(nombre="Op", correo="oper@unal.edu.co", dependencia="D")
        Comunicacion.objects.create(tipo="ENTRADA", fecha=timezone.now(), remitente="x@t.com",
                                    asunto="A", mensaje="m", radicado="RAD-T-1", estado="DELEGADO",
                                    responsable=r_op)
        self.client.force_login(self.operador)
        r = self.client.get(reverse("home:salida"))
        self.assertContains(r, "1 radicado asignado por responder")

    def test_sin_activar_no_se_envian_correos(self, gmail, drive):
        self._crear_borrador()
        gmail.assert_not_called()

    @override_settings(AVISOS_POR_CORREO=True)
    def test_correos_en_cada_paso_del_tramite(self, gmail, drive):
        c = self._crear_borrador()
        self.assertEqual(self._destinatarios(gmail)[-1][0], "cons@unal.edu.co")

        self.client.force_login(self.consultor)
        self.client.post(reverse("home:crear_observaciones_consecutivo", args=[c.id]),
                         {"observaciones": ["Corregir el asunto"]})
        para, asunto = self._destinatarios(gmail)[-1]
        self.assertEqual(para, "oper@unal.edu.co")
        self.assertIn("Observaciones", asunto)

        self.client.force_login(self.operador)
        self.client.post(reverse("home:editar_consecutivo", args=[c.id]),
                         {"dirigido_a": "P", "asunto": "Oficio corregido", "mensaje": "Texto",
                          "enviar_correo": "NO"})
        para, asunto = self._destinatarios(gmail)[-1]
        self.assertEqual(para, "cons@unal.edu.co")
        self.assertIn("corregido", asunto)

        self.client.force_login(self.consultor)
        self.client.post(reverse("home:firmar_consecutivo", args=[c.id]))
        para, asunto = self._destinatarios(gmail)[-1]
        self.assertEqual(para, "oper@unal.edu.co")
        self.assertIn("firmado", asunto)



@override_settings(MEDIA_ROOT=_MEDIA_PRUEBAS)
class VerAdjuntoTest(TestCase):
    def test_solo_quien_ve_la_comunicacion_descarga_el_adjunto(self):
        from applications.comunicaciones.models import Adjunto
        admin = User.objects.create_superuser("adm_adj", "a@test.com", "x")
        operador = User.objects.create_user("oper_adj", "o@test.com", "x")
        operador.groups.add(Group.objects.create(name="Operador"))
        c = Comunicacion.objects.create(tipo="ENTRADA", fecha=timezone.now(), remitente="x@t.com",
                                        asunto="Con adjunto", mensaje="m")
        adj = Adjunto.objects.create(comunicacion=c, nombre="anexo.pdf", tamano=4, tipo="application/pdf",
                                     archivo=SimpleUploadedFile("anexo.pdf", b"%PDF"))
        url = reverse("home:ver_adjunto", args=[adj.id])
        self.assertEqual(self.client.get(url).status_code, 302)  # sin sesión -> login
        self.client.force_login(operador)
        self.assertEqual(self.client.get(url).status_code, 404)  # no le fue delegada
        self.client.force_login(admin)
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b"".join(r.streaming_content), b"%PDF")


class DashboardYMenuPorRolTest(TestCase):
    def setUp(self):
        grupos = {n: Group.objects.create(name=n) for n in ("Administrador", "Consultor", "Operador", "Transaccion")}
        def usuario(nombre, grupo):
            u = User.objects.create_user(nombre, f"{nombre}@unal.edu.co", "x")
            u.groups.add(grupos[grupo])
            return u
        self.admin = usuario("adm_d", "Administrador")
        self.consultor = usuario("cons_d", "Consultor")
        self.operador = usuario("oper_d", "Operador")
        self.transaccion = usuario("tran_d", "Transaccion")
        r_op = Responsable.objects.create(nombre="Oper", correo="oper_d@unal.edu.co", dependencia="D")
        self.asignada = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="x@t.com", asunto="Asignada al operador",
            mensaje="m", radicado="RAD-T-201", estado="DELEGADO", responsable=r_op)
        Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="y@t.com", asunto="Sin dueño",
            mensaje="m", radicado="RAD-T-202", estado="RADICADO")
        base = dict(fecha=timezone.localdate(), dirigido_a="D", funcionario_responsable="F",
                    tipo_archivo="T", ubicacion="U")
        Consecutivo.objects.create(consecutivo="N.1.014-0700-99", asunto="Borrador del operador",
                                   estado_flujo="BORRADOR", usuario=self.operador, **base)
        Consecutivo.objects.create(consecutivo="N.1.014-0701-99", asunto="Corregir esto",
                                   estado_flujo="EN_TRAMITE", usuario=self.operador, **base)

    def test_consultor_tiene_su_panel(self):
        self.client.force_login(self.consultor)
        r = self.client.get(reverse("home:dashboard"))
        self.assertTemplateUsed(r, "home/dashboard_rol.html")
        self.assertEqual(r.context["c_por_firmar"], 1)
        self.assertEqual(r.context["c_en_tramite"], 1)
        self.assertEqual(r.context["c_sin_asignar"], 1)
        self.assertContains(r, "Borrador del operador")

    def test_operador_tiene_su_panel(self):
        self.client.force_login(self.operador)
        r = self.client.get(reverse("home:dashboard"))
        self.assertTemplateUsed(r, "home/dashboard_rol.html")
        self.assertEqual(r.context["o_por_responder"], 1)
        self.assertEqual(r.context["o_por_corregir"], 1)
        self.assertEqual(r.context["o_en_borrador"], 1)
        self.assertContains(r, "Asignada al operador")
        self.assertNotContains(r, "Sin dueño")
        self.assertContains(r, reverse("home:editar_consecutivo", args=[Consecutivo.objects.get(estado_flujo="EN_TRAMITE").id]))

    def test_admin_y_transaccion_ven_el_dashboard_global(self):
        for u in (self.admin, self.transaccion):
            self.client.force_login(u)
            self.assertTemplateUsed(self.client.get(reverse("home:dashboard")), "home/dashboard.html")

    def test_enlace_entradas_segun_rol(self):
        casos = {self.consultor: "home:entrada", self.operador: "home:entrada",
                 self.admin: "home:entrada", self.transaccion: "home:entrada_tran"}
        for usuario, destino in casos.items():
            self.client.force_login(usuario)
            r = self.client.get(reverse("home:salida"))
            self.assertContains(r, f'href="{reverse(destino)}" class="item-link"', msg_prefix=usuario.username)
            self.assertEqual(self.client.get(reverse(destino)).status_code, 200, usuario.username)

    def test_reglas_solo_administrador(self):
        for u, esperado in ((self.consultor, 403), (self.operador, 403), (self.admin, 200)):
            self.client.force_login(u)
            self.assertEqual(self.client.get(reverse("home:reglas")).status_code, esperado, u.username)


class AvisosEscritorioPorRolTest(TestCase):
    def setUp(self):
        g = {n: Group.objects.create(name=n) for n in ("Administrador", "Consultor", "Operador", "Transaccion")}
        def usuario(nombre, grupo):
            u = User.objects.create_user(nombre, f"{nombre}@unal.edu.co", "x")
            u.groups.add(g[grupo])
            return u
        self.admin = usuario("adm_e", "Administrador")
        self.consultor = usuario("cons_e", "Consultor")
        self.operador = usuario("oper_e", "Operador")
        self.transaccion = usuario("tran_e", "Transaccion")
        self.r_op = Responsable.objects.create(nombre="Oper", correo="oper_e@unal.edu.co", dependencia="D")
        self.r_otro = Responsable.objects.create(nombre="Otro", correo="otro@unal.edu.co", dependencia="D")
        self.asignada = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="x@t.com", asunto="Para el operador",
            mensaje="m", radicado="RAD-T-301", estado="DELEGADO", responsable=self.r_op)
        self.libre = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="y@t.com", asunto="Sin dueño",
            mensaje="m", radicado="RAD-T-302", estado="RADICADO", remitido_transaccion=True)
        base = dict(fecha=timezone.localdate(), dirigido_a="D", funcionario_responsable="F",
                    tipo_archivo="T", ubicacion="U")
        self.borrador = Consecutivo.objects.create(consecutivo="N.1.014-0750-99", asunto="Para firmar",
                                                   estado_flujo="BORRADOR", usuario=self.operador, **base)

    def _estado(self, usuario):
        self.client.force_login(usuario)
        return self.client.get(reverse("home:avisos_estado")).json()

    def _claves(self, usuario):
        return {e["clave"].rsplit(":", 1)[0] if e["clave"].startswith(("firmar", "observaciones")) else e["clave"]
                for e in self._estado(usuario)["eventos"]}

    def test_operador_recibe_sus_radicados_asignados(self):
        claves = self._claves(self.operador)
        self.assertIn(f"asignado:{self.asignada.id}:{self.r_op.id}", claves)
        self.assertNotIn(f"sin_asignar:{self.libre.id}", claves)

    def test_reasignacion_vuelve_a_avisar(self):
        antes = self._claves(self.operador)
        self.asignada.responsable = self.r_otro
        self.asignada.save()
        Asignacion.objects.create(comunicacion=self.asignada, responsable=self.r_op, activa=True)
        despues = self._claves(self.operador)
        self.assertNotEqual(antes, despues)

    def test_consultor_recibe_correos_radicados_y_por_firmar(self):
        claves = self._claves(self.consultor)
        self.assertIn(f"radicado:{self.asignada.id}", claves)
        self.assertIn(f"radicado:{self.libre.id}", claves)
        self.assertIn(f"firmar:{self.borrador.id}", claves)

    def test_administrador_recibe_sin_asignar(self):
        datos = self._estado(self.admin)
        self.assertIn(f"sin_asignar:{self.libre.id}", {e["clave"] for e in datos["eventos"]})
        self.assertTrue(any("sin asignar" in a["texto"] for a in datos["avisos"]))

    def test_transaccion_recibe_remitidos(self):
        datos = self._estado(self.transaccion)
        self.assertEqual({e["clave"] for e in datos["eventos"]}, {f"remitido:{self.libre.id}"})
        self.assertEqual(datos["total"], 1)

    def test_correccion_vuelve_a_avisar_al_firmante(self):
        primera = {e["clave"] for e in self._estado(self.consultor)["eventos"]}
        Consecutivo.objects.filter(pk=self.borrador.pk).update(
            fecha_actualizacion=timezone.now() + timezone.timedelta(minutes=5))
        segunda = {e["clave"] for e in self._estado(self.consultor)["eventos"]}
        self.assertNotEqual(primera, segunda)

    def test_elaborador_recibe_observaciones_y_firma(self):
        self.borrador.estado_flujo = "EN_TRAMITE"
        self.borrador.save()
        self.assertIn(f"observaciones:{self.borrador.id}", self._claves(self.operador))
        self.borrador.estado_flujo = "AUTORIZADO"
        self.borrador.firmado_por = self.consultor
        self.borrador.fecha_firma = timezone.now()
        self.borrador.save()
        self.assertIn(f"firmado:{self.borrador.id}", self._claves(self.operador))

    def test_plazo_vencido_avisa_al_consultor(self):
        from applications.comunicaciones.models import Alerta, ReglaAlerta
        regla = ReglaAlerta.objects.create(nombre="Prueba plazo", palabras_clave="zzz", plazo_dias=1)
        alerta = Alerta.objects.create(comunicacion=self.libre, regla=regla,
                                       fecha_vencimiento=timezone.localdate())
        self.assertIn(f"plazo:{alerta.id}:rojo", self._claves(self.consultor))

    def test_pagina_carga_el_script_de_escritorio(self):
        self.client.force_login(self.operador)
        r = self.client.get(reverse("home:salida"))
        self.assertContains(r, 'id="avisosConfig"')
        self.assertContains(r, "js/avisos_escritorio.js")
        self.assertContains(r, 'id="btnActivarAvisos"')
