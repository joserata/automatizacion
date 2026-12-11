from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from applications.comunicaciones.models import Comunicacion, Consecutivo


class BuscarContactosTest(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_user(username="u1", password="x")
        self.url = reverse("home:buscar_contactos")

    def _consecutivo(self, numero, dirigido_a, correo="", cargo="", entidad=""):
        return Consecutivo.objects.create(
            consecutivo=numero, fecha=timezone.localdate(), dirigido_a=dirigido_a,
            asunto="A", funcionario_responsable="F", tipo_archivo="T", ubicacion="U",
            correo_destinatario=correo,
            observaciones=(
                f"Cargo destinatario: {cargo}\nEntidad destinatario: {entidad}\n\nMensaje:\nHola"
            ),
        )

    def _buscar(self, q):
        self.client.force_login(self.usuario)
        return self.client.get(self.url, {"q": q}).json()["resultados"]

    def test_requiere_sesion(self):
        respuesta = self.client.get(self.url, {"q": "ma"})
        self.assertEqual(respuesta.status_code, 302)

    def test_menos_de_dos_letras_no_busca(self):
        self._consecutivo("N.1.014-9001-99", "María Pérez")
        self.assertEqual(self._buscar("m"), [])

    def test_trae_cargo_entidad_y_correo_del_consecutivo(self):
        self._consecutivo("N.1.014-9001-99", "María Pérez", "maria@x.com", "Directora", "Entidad X")
        resultados = self._buscar("maría")
        self.assertEqual(len(resultados), 1)
        self.assertEqual(resultados[0]["cargo"], "Directora")
        self.assertEqual(resultados[0]["entidad"], "Entidad X")
        self.assertEqual(resultados[0]["correo"], "maria@x.com")

    def test_no_repite_y_gana_el_mas_reciente(self):
        self._consecutivo("N.1.014-9001-99", "María Pérez", cargo="Antiguo")
        self._consecutivo("N.1.014-9002-99", "maría  pérez", cargo="Nuevo")
        resultados = self._buscar("pérez")
        self.assertEqual(len(resultados), 1)
        self.assertEqual(resultados[0]["cargo"], "Nuevo")

    def test_incluye_remitentes_de_radicados_sin_duplicar_correo(self):
        self._consecutivo("N.1.014-9001-99", "Pedro Gómez", "pedro@x.com")
        base = dict(tipo="ENTRADA", fecha=timezone.now(), asunto="S", mensaje="M")
        Comunicacion.objects.create(remitente='"Pedro G." <pedro@x.com>', **base)
        Comunicacion.objects.create(remitente="Laura Ruiz <laura@y.org>", **base)
        Comunicacion.objects.create(remitente="Pedro Ruiz <otro@y.org>", tipo="SALIDA",
                                    fecha=timezone.now(), asunto="S", mensaje="M")

        nombres = {r["nombre"] for r in self._buscar("pedro")}
        self.assertEqual(nombres, {"Pedro Gómez"})

        laura = self._buscar("laura")
        self.assertEqual(laura, [{
            "nombre": "Laura Ruiz", "cargo": "", "entidad": "",
            "correo": "laura@y.org", "origen": "Radicado",
        }])

    def test_formulario_incluye_el_buscador(self):
        self.client.force_login(self.usuario)
        html = self.client.get(reverse("home:consecutivo_consultor")).content.decode()
        self.assertIn(self.url, html)
        self.assertIn('id="sugerenciasContacto"', html)
