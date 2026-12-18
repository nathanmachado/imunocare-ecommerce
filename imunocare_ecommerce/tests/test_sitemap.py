"""Sitemap só com o que o site oferece e robots.txt apontando para ele."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.website.page_renderers.template_page import TemplatePage
from frappe.website.serve import get_response
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from imunocare_ecommerce.www import robots, sitemap


class TestSitemap(FrappeTestCase):
	def setUp(self):
		self.t = frappe.generate_hash(length=6).lower()
		self.grupo = self._grupo(f"SM-G-{self.t}")

	def tearDown(self):
		frappe.db.rollback()
		for attr in ("login_manager", "request", "session_obj"):
			if hasattr(frappe.local, attr):
				delattr(frappe.local, attr)
		frappe.set_user("Administrator")

	def _grupo(self, nome, show=1):
		return frappe.get_doc(
			{"doctype": "Item Group", "item_group_name": nome, "parent_item_group": "All Item Groups",
			 "show_in_website": show, "route": f"cat-{nome.lower()}"}
		).insert(ignore_permissions=True)

	def _wi(self, n, published=1, grupo=None):
		code = f"SM-{n}-{self.t}"
		frappe.get_doc(
			{"doctype": "Item", "item_code": code, "item_name": code, "item_group": grupo or "All Item Groups",
			 "stock_uom": "Nos", "is_stock_item": 0}
		).insert(ignore_permissions=True)
		return frappe.get_doc(
			{"doctype": "Website Item", "item_code": code, "web_item_name": code, "published": published,
			 "item_group": grupo or "All Item Groups"}
		).insert(ignore_permissions=True)

	def _tem(self, rota):
		return any(l["loc"].endswith("/" + rota) for l in sitemap.get_context({})["links"])

	def test_produto_publicado_entra_sem_olhar_estoque(self):
		self.assertTrue(self._tem(self._wi("a").route))  # sem Bin

	def test_despublicado_e_desativado_saem(self):
		self.assertFalse(self._tem(self._wi("b", published=0).route))
		wi = self._wi("c")
		item = frappe.get_doc("Item", wi.item_code)
		item.disabled = 1
		item.save(ignore_permissions=True)  # o webshop despublica ao desativar
		self.assertFalse(self._tem(wi.route))

	def test_categoria(self):
		self.assertFalse(self._tem(self.grupo.route))  # vazia
		self._wi("d", grupo=self.grupo.name)
		self.assertTrue(self._tem(self.grupo.route))
		oculta = self._grupo(f"SM-H-{self.t}", show=0)
		self._wi("e", grupo=oculta.name)
		self.assertFalse(self._tem(oculta.route))

	def test_paginas_fixas(self):
		locs = [l["loc"] for l in sitemap.get_context({})["links"]]
		self.assertIn(frappe.utils.get_url("/"), locs)
		for r in ("contato", "protocolo-de-emagrecimento"):
			self.assertTrue(self._tem(r), r)
		for r in ("contact", "about", "shop-by-category", "all-products", "parceria-com-medicos"):
			self.assertFalse(self._tem(r), r)

	def test_pagina_servida_e_a_do_app(self):
		self.assertEqual(TemplatePage("sitemap.xml").app, "imunocare_ecommerce")
		frappe.local.request = Request(EnvironBuilder(path="/sitemap.xml").get_environ())
		corpo = get_response("sitemap.xml").get_data(as_text=True)
		self.assertNotIn("/about", corpo)

	def _robots(self, texto):
		frappe.db.set_single_value("Website Settings", "robots_txt", texto)
		return robots.get_context({})["robots_txt"]

	def test_robots(self):
		linha = f"Sitemap: {frappe.utils.get_url('/sitemap.xml')}"
		self.assertEqual(self._robots(""), linha)
		self.assertEqual(self._robots("User-agent: *"), "User-agent: *\n" + linha)
		self.assertEqual(self._robots("sitemap: https://x/y.xml"), "sitemap: https://x/y.xml")
		self.assertEqual(TemplatePage("robots.txt").app, "imunocare_ecommerce")
