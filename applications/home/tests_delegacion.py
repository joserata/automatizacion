"""Delegación por reglas, visibilidad del Operador y unificación de responsables."""

from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.comunicaciones.models import (
    AdjuntoConsecutivo,
    Asignacion,
    Comunicacion,
    Consecutivo,
    Historial,
    Regla,
    Responsable,
)
from applications.comunicaciones.services import _buscar_regla, _delegar_segun_regla

from .services import entradas_delegadas_a, entradas_visibles
from .tests_paquetes import _MEDIA


def _entrada(asunto, mensaje="", **extra):
    return Comunicacion.objects.create(
        tipo="ENTRADA", fecha=timezone.now(), remitente="x@t.com",
        asunto=asunto, mensaje=mensaje, **extra,
    )


class CoincidenciaDeReglasTest(TestCase):
    def setUp(self):
        self.r = Responsable.objects.create(nombre="Redes", correo="r@t.com", dependencia="D")
        # Modo "inicio de palabra": "red" también encuentra "redes".
        Regla.objects.create(palabra="red", responsable=self.r, coincidencia="INICIO")
        Regla.objects.create(palabra="mesa de ayuda", responsable=self.r, coincidencia="INICIO")

    def test_coincide_al_inicio_de_palabra(self):
        for asunto in ("Caída de la red", "Problema en las redes", "RED inalámbrica", "Solicitud a mesa de ayuda"):
            self.assertIsNotNone(_buscar_regla(_entrada(asunto)), asunto)

    def test_no_coincide_dentro_de_otra_palabra(self):
        for asunto in ("Tarjeta de crédito", "Action required", "Alert triggered", "Ordered items"):
            self.assertIsNone(_buscar_regla(_entrada(asunto)), asunto)

    def test_ignora_enlaces_y_html(self):
        html = ('<html><head><style>.red{color:red}</style></head><body>'
                '<a href="https://google.com/url?saferedirecturl=x">Ver pago</a></body></html>')
        self.assertIsNone(_buscar_regla(_entrada("Comprobante de pago", html)))
        self.assertIsNotNone(_buscar_regla(_entrada("Aviso", "<p>Falla en la <b>red</b> del piso 2</p>")))


@patch("applications.comunicaciones.services._servicio_gmail", return_value=object())
@patch("applications.comunicaciones.services._enviar_delegacion_gmail", return_value=True)
class AsignacionDeTransaccionSeRespetaTest(TestCase):
    def test_la_sincronizacion_no_pisa_lo_que_asigno_transaccion(self, enviar, gmail):
        por_regla = Responsable.objects.create(nombre="Regla", correo="a@t.com", dependencia="D")
        elegido = Responsable.objects.create(nombre="Elegido", correo="b@t.com", dependencia="D")
        Regla.objects.create(palabra="soporte", responsable=por_regla)
        entrada = _entrada("Soporte de impresora", radicado="RAD-T-1", responsable=elegido, estado="DELEGADO")
        Historial.objects.create(comunicacion=entrada, accion="Delegado a responsable", descripcion="Delegado a Elegido")
        _delegar_segun_regla(entrada, es_nuevo=False)
        entrada.refresh_from_db()
        self.assertEqual(entrada.responsable, elegido)


class VisibilidadUnicaTest(TestCase):
    def setUp(self):
        self.operador = User.objects.create_user("op_vis", "op@unal.edu.co", "x")
        self.operador.groups.add(Group.objects.create(name="Operador"))
        self.mio = Responsable.objects.create(nombre="Mío", correo="otro@gmail.com", dependencia="D",
                                              usuario=self.operador)
        self.ajeno = Responsable.objects.create(nombre="Ajeno", correo="aj@t.com", dependencia="D")
        self.por_principal = _entrada("Principal", radicado="RAD-V-1", estado="DELEGADO", responsable=self.mio)
        self.por_asignacion = _entrada("Adicional", radicado="RAD-V-2", estado="DELEGADO", responsable=self.ajeno)
        Asignacion.objects.create(comunicacion=self.por_asignacion, responsable=self.mio, activa=True)
        self.de_otro = _entrada("Ajena", radicado="RAD-V-3", estado="DELEGADO", responsable=self.ajeno)
        self.sin_delegar = _entrada("Radicada", radicado="RAD-V-4", estado="RADICADO")

    def test_operador_ve_lo_delegado_en_todas_las_pantallas(self):
        esperadas = {self.por_principal.id, self.por_asignacion.id}
        self.assertEqual(set(entradas_visibles(self.operador).values_list("id", flat=True)), esperadas)
        self.assertEqual(set(entradas_delegadas_a(self.operador).values_list("id", flat=True)), esperadas)

        self.client.force_login(self.operador)
        en_entradas = {c.id for c in self.client.get(reverse("home:entrada")).context["comunicaciones"]}
        self.assertEqual(en_entradas, esperadas)
        en_bandeja = {c.id for c in self.client.get(
            reverse("home:bandeja_respuesta") + "?filtro=todas").context["entradas"]}
        self.assertEqual(en_bandeja, esperadas)

    def test_responsable_inactivo_deja_de_mostrarse(self):
        self.mio.activo = False
        self.mio.save()
        self.assertFalse(entradas_visibles(self.operador).exists())


class UnificarResponsablesTest(TestCase):
    def test_pasa_todo_al_que_se_conserva(self):
        usuario = User.objects.create_user("jose_u", password="x")
        uno = Responsable.objects.create(nombre="Jose", correo="j@t.com", dependencia="D")
        dos = Responsable.objects.create(nombre="Jose", correo="j@t.com", dependencia="D", usuario=usuario)
        regla = Regla.objects.create(palabra="web", responsable=dos)
        e1 = _entrada("A", responsable=dos)
        e2 = _entrada("B")
        Asignacion.objects.create(comunicacion=e2, responsable=uno, activa=True)
        Asignacion.objects.create(comunicacion=e2, responsable=dos, activa=True)

        call_command("unificar_responsables", conservar=uno.id, eliminar=dos.id, stdout=StringIO())

        self.assertFalse(Responsable.objects.filter(pk=dos.id).exists())
        e1.refresh_from_db()
        regla.refresh_from_db()
        uno.refresh_from_db()
        self.assertEqual(e1.responsable, uno)
        self.assertEqual(regla.responsable, uno)
        self.assertEqual(uno.usuario, usuario)
        self.assertEqual(Asignacion.objects.filter(comunicacion=e2, activa=True).count(), 1)

    def test_simular_no_cambia_nada(self):
        uno = Responsable.objects.create(nombre="A", correo="a@t.com", dependencia="D")
        dos = Responsable.objects.create(nombre="A", correo="a@t.com", dependencia="D")
        call_command("unificar_responsables", conservar=uno.id, eliminar=dos.id, simular=True, stdout=StringIO())
        self.assertTrue(Responsable.objects.filter(pk=dos.id).exists())


@override_settings(MEDIA_ROOT=_MEDIA)
class AnexosVisiblesParaQuienFirmaTest(TestCase):
    def test_mis_consecutivos_y_bandeja_enlazan_cada_anexo(self):
        consultor = User.objects.create_user("cons_anx", password="x")
        consultor.groups.add(Group.objects.create(name="Consultor"))
        entrada = _entrada("Con respuesta", radicado="RAD-A-1")
        c = Consecutivo.objects.create(
            consecutivo="N.1.014-0901-99", comunicacion=entrada, fecha=timezone.localdate(),
            dirigido_a="D", asunto="Resp", funcionario_responsable="F", tipo_archivo="T", ubicacion="U",
        )
        anexo = AdjuntoConsecutivo.objects.create(
            consecutivo=c, nombre="soporte.pdf", tamano=3, archivo=ContentFile(b"abc", name="soporte.pdf"),
        )
        enlace = reverse("home:ver_anexo_consecutivo", args=[anexo.id])
        self.client.force_login(consultor)
        self.assertContains(self.client.get(reverse("home:consulta_consecutivos")), enlace)
        self.assertContains(
            self.client.get(reverse("home:bandeja_respuesta") + f"?filtro=todas&entrada_id={entrada.id}"), enlace,
        )
