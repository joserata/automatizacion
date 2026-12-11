"""Delegación y reasignación a una o varias personas y/o áreas."""

from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from applications.comunicaciones.models import Area, Asignacion, Comunicacion, Historial, Regla, Responsable
from applications.comunicaciones.services import _delegar_segun_regla

from .services import entradas_visibles, sin_delegar


@patch("applications.home.views._servicio_gmail", return_value=object())
@patch("applications.home.views._enviar_delegacion_gmail", return_value=True)
class DelegacionAPersonasYAreasTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("adm_area", "adm@t.com", "x")
        grupo = Group.objects.create(name="Operador")

        def operador(nombre):
            u = User.objects.create_user(nombre, f"{nombre}@unal.edu.co", "x")
            u.groups.add(grupo)
            return u

        self.op_ana, self.op_beto, self.op_caro = operador("ana"), operador("beto"), operador("caro")
        self.ana = Responsable.objects.create(nombre="Ana", correo="ana@g.com", dependencia="D", usuario=self.op_ana)
        self.beto = Responsable.objects.create(nombre="Beto", correo="beto@g.com", dependencia="D", usuario=self.op_beto)
        self.caro = Responsable.objects.create(nombre="Caro", correo="caro@g.com", dependencia="D", usuario=self.op_caro)
        self.redes = Area.objects.create(nombre="Redes")
        self.redes.miembros.set([self.beto, self.caro])
        self.web = Area.objects.create(nombre="Web")
        self.web.miembros.set([self.ana])

        def entrada(radicado, **extra):
            return Comunicacion.objects.create(
                tipo="ENTRADA", fecha=timezone.now(), remitente="x@t.com",
                asunto="Prueba", mensaje="m", radicado=radicado, **extra,
            )

        self.libre = entrada("RAD-A-1")
        self.automatica = entrada("RAD-A-2", responsable=self.ana, estado="DELEGADO")
        self.url = reverse("home:delegar_bandeja")
        self.volver = reverse("home:bandeja_respuesta")
        self.client.force_login(self.admin)

    def _ve(self, usuario):
        return set(entradas_visibles(usuario).values_list("radicado", flat=True))

    def test_asignar_a_varias_personas_y_un_area(self, enviar, gmail):
        self.client.post(self.url, {
            "modo": "asignar", "comunicacion_ids": [self.libre.id],
            "responsable_ids": [self.ana.id, self.beto.id], "area_ids": [self.redes.id],
            "next": self.volver,
        })
        self.libre.refresh_from_db()
        self.assertEqual(self.libre.estado, "DELEGADO")
        self.assertEqual(self.libre.responsable, self.ana)
        self.assertEqual(self.libre.area, self.redes)
        self.assertEqual(self.libre.delegado_a_texto(), "Ana, Beto, Área Redes")
        for usuario in (self.op_ana, self.op_beto, self.op_caro):
            self.assertIn("RAD-A-1", self._ve(usuario), usuario.username)
        # Correo a Ana, Beto y Caro (Beto no se repite por estar también en Redes).
        self.assertEqual(sorted(c.args[2].nombre for c in enviar.call_args_list), ["Ana", "Beto", "Caro"])
        self.assertFalse(sin_delegar(Comunicacion.objects.filter(pk=self.libre.pk)).exists())

    def test_reasignar_de_persona_a_un_area(self, enviar, gmail):
        self.client.post(self.url, {
            "modo": "reasignar", "comunicacion_id": self.automatica.id, "mantener_actual": "0",
            "area_ids": [self.redes.id], "observacion": "Es de redes", "next": self.volver,
        })
        self.automatica.refresh_from_db()
        self.assertIsNone(self.automatica.responsable)
        self.assertEqual(self.automatica.area, self.redes)
        self.assertNotIn("RAD-A-2", self._ve(self.op_ana))
        self.assertIn("RAD-A-2", self._ve(self.op_beto))
        self.assertIn("RAD-A-2", self._ve(self.op_caro))
        h = Historial.objects.get(comunicacion=self.automatica, accion="Reasignacion manual")
        self.assertIn("De Ana a Área Redes", h.descripcion)

    def test_reasignar_agregando_personas_y_areas(self, enviar, gmail):
        self.client.post(self.url, {
            "modo": "reasignar", "comunicacion_id": self.automatica.id, "mantener_actual": "1",
            "responsable_ids": [self.beto.id], "area_ids": [self.web.id],
            "observacion": "Apoyo", "next": self.volver,
        })
        self.automatica.refresh_from_db()
        self.assertEqual(self.automatica.responsable, self.ana)
        self.assertEqual(self.automatica.delegado_a_texto(), "Ana, Beto, Área Web")
        self.assertIn("RAD-A-2", self._ve(self.op_beto))
        self.assertNotIn("RAD-A-2", self._ve(self.op_caro))

    def test_agregar_lo_que_ya_estaba_no_cambia_nada(self, enviar, gmail):
        self.client.post(self.url, {
            "modo": "reasignar", "comunicacion_id": self.automatica.id, "mantener_actual": "1",
            "responsable_ids": [self.ana.id], "observacion": "x", "next": self.volver,
        })
        self.assertFalse(Asignacion.objects.filter(comunicacion=self.automatica).exists())
        enviar.assert_not_called()

    def test_sin_destino_no_hace_nada(self, enviar, gmail):
        self.client.post(self.url, {
            "modo": "asignar", "comunicacion_ids": [self.libre.id], "next": self.volver,
        })
        self.libre.refresh_from_db()
        self.assertFalse(self.libre.tiene_delegacion)

    def test_area_inactiva_deja_de_mostrarse(self, enviar, gmail):
        self.client.post(self.url, {
            "modo": "asignar", "comunicacion_ids": [self.libre.id],
            "area_ids": [self.redes.id], "next": self.volver,
        })
        self.assertIn("RAD-A-1", self._ve(self.op_caro))
        self.redes.activa = False
        self.redes.save()
        self.assertNotIn("RAD-A-1", self._ve(self.op_caro))

    def test_bandeja_muestra_personas_y_areas(self, enviar, gmail):
        r = self.client.get(self.volver + "?filtro=todas")
        self.assertContains(r, 'name="area_ids"')
        self.assertContains(r, 'name="responsable_ids"')
        self.assertContains(r, "Redes")


@patch("applications.comunicaciones.services._servicio_gmail", return_value=object())
@patch("applications.comunicaciones.services._enviar_delegacion_gmail", return_value=True)
class ReglaNoPisaDelegacionManualTest(TestCase):
    def test_sincronizar_conserva_la_reasignacion_a_un_area(self, enviar, gmail):
        persona = Responsable.objects.create(nombre="Regla", correo="r@t.com", dependencia="D")
        Regla.objects.create(palabra="soporte", responsable=persona)
        area = Area.objects.create(nombre="Seguridad")
        c = Comunicacion.objects.create(
            tipo="ENTRADA", fecha=timezone.now(), remitente="x@t.com", asunto="Soporte urgente",
            mensaje="m", radicado="RAD-A-9", estado="DELEGADO", area=area,
        )
        Historial.objects.create(comunicacion=c, accion="Reasignacion manual", descripcion="De Regla a Área Seguridad")
        _delegar_segun_regla(c, es_nuevo=False)
        c.refresh_from_db()
        self.assertIsNone(c.responsable)
        self.assertEqual(c.area, area)


class AdministrarAreasTest(TestCase):
    def test_crear_area_con_miembros(self):
        admin = User.objects.create_superuser("adm_ar", "a@t.com", "x")
        r = Responsable.objects.create(nombre="Ana", correo="ana@g.com", dependencia="D")
        self.client.force_login(admin)
        self.client.post(reverse("home:nueva_area"), {"nombre": "Redes", "miembros": [r.id], "activa": "on"})
        area = Area.objects.get(nombre="Redes")
        self.assertEqual(list(area.miembros.all()), [r])
        pagina = self.client.get(reverse("home:reglas"))
        self.assertContains(pagina, "Redes")
        self.assertContains(pagina, "Sin enlazar")
