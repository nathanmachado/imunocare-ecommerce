"""loja-pronta-para-o-dominio 1.1: o 301 do Website Route Redirect devolve só os parâmetros de anúncio."""

import frappe
from frappe.tests.utils import FrappeTestCase
from werkzeug.test import Client
from werkzeug.wrappers import Response

from frappe.app import application


class TestParametrosDeAnuncio(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._tag = frappe.generate_hash(length=6)
		cls._fontes = [f"teste-{cls._tag}-{n}" for n in ("x", "ext", "proprio")]
		ws = frappe.get_single("Website Settings")
		for fonte, alvo in zip(cls._fontes, ("/destino", "https://outro.example/d", "/d?a=1")):
			ws.append("route_redirects", {"source": fonte, "target": alvo})
		ws.save(ignore_permissions=True)
		frappe.db.commit()
		frappe.website.utils.clear_cache()

	@classmethod
	def tearDownClass(cls):
		ws = frappe.get_single("Website Settings")
		ws.route_redirects = [r for r in ws.route_redirects if r.source not in cls._fontes]
		ws.save(ignore_permissions=True)
		frappe.db.commit()
		frappe.website.utils.clear_cache()
		super().tearDownClass()

	def _req(self, nome, qs="", method="GET", prefixo=""):
		c = Client(application, Response)
		return c.open(f"{prefixo}/teste-{self._tag}-{nome}{qs}", method=method,
			headers={"Host": frappe.local.site})

	def test_so_parametros_de_anuncio(self):
		r = self._req("x", "?gclid=abc&utm_source=g&foo=1")
		self.assertEqual(r.status_code, 301)
		self.assertEqual(r.headers["Location"], "/destino?gclid=abc&utm_source=g")

	def test_sem_parametros_nao_mexe(self):
		r = self._req("x", "?foo=1")
		self.assertEqual(r.headers["Location"], "/destino")
		self.assertEqual(self._req("x").headers["Location"], "/destino")

	def test_destino_externo_intacto(self):
		r = self._req("ext", "?gclid=abc")
		self.assertEqual(r.headers["Location"], "https://outro.example/d")

	def test_destino_com_query_intacto(self):
		r = self._req("proprio", "?gclid=abc")
		self.assertEqual(r.headers["Location"], "/d?a=1")

	def test_post_nao_mexe(self):
		r = self._req("x", "?gclid=abc", method="POST")
		self.assertNotIn("gclid", r.headers.get("Location", ""))

	def test_api_nao_mexe(self):
		from imunocare_ecommerce.enderecos.parametros_de_anuncio import acrescentar_parametros_de_anuncio
		from types import SimpleNamespace
		req = SimpleNamespace(method="GET", path="/api/method/x", query_string=b"gclid=abc")
		resp = Response(status=301, headers={"Location": "/destino"})
		acrescentar_parametros_de_anuncio(response=resp, request=req)
		self.assertEqual(resp.headers["Location"], "/destino")
