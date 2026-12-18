"""loja-pronta-para-o-dominio 1.2: 301 de endereços antigos gravados em Website Settings."""

import re

import frappe
import frappe.website.utils
from frappe.tests.utils import FrappeTestCase
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request
from frappe.website.serve import get_response

from imunocare_ecommerce.enderecos import mapa
from imunocare_ecommerce.enderecos.redirects import garantir_redirect
from imunocare_ecommerce.enderecos.setup import setup_redirects


class TestRedirects(FrappeTestCase):
	def setUp(self):
		self.t = frappe.generate_hash(length=6).lower()
		self.code = f"RD-{self.t}"
		frappe.get_doc(
			{"doctype": "Item", "item_code": self.code, "item_name": f"Redir {self.t}",
			 "item_group": "All Item Groups", "stock_uom": "Nos", "is_stock_item": 0}
		).insert(ignore_permissions=True)
		self.wi = frappe.get_doc(
			{"doctype": "Website Item", "item_code": self.code, "web_item_name": f"Redir {self.t}",
			 "published": 1, "item_group": "All Item Groups"}
		).insert(ignore_permissions=True)
		self.orig = mapa.urls_antigas
		mapa.urls_antigas = lambda: {f"produto/x-{self.t}": self.code}

	def tearDown(self):
		mapa.urls_antigas = self.orig
		frappe.db.rollback()
		# get_response deixa sessão de Guest e login_manager no frappe.local; limpar para os módulos seguintes.
		for attr in ("login_manager", "request", "session_obj"):
			if hasattr(frappe.local, attr):
				delattr(frappe.local, attr)
		frappe.set_user("Administrator")

	def _linhas(self, fonte):
		ws = frappe.get_single("Website Settings")
		return [r for r in ws.route_redirects if r.source == re.escape(fonte)]

	def _resp(self, path):
		frappe.local.request = Request(EnvironBuilder(path="/" + path).get_environ())
		return get_response(path)

	def test_idempotente_e_linha_manual_sobrevive(self):
		ws = frappe.get_single("Website Settings")
		ws.append("route_redirects", {"source": f"manual-{self.t}", "target": "/m"})
		ws.save(ignore_permissions=True)
		setup_redirects()
		setup_redirects()
		self.assertEqual(len(self._linhas(f"produto/x-{self.t}")), 1)
		self.assertEqual(len(self._linhas("contact")), 1)
		ws = frappe.get_single("Website Settings")
		self.assertEqual(len([r for r in ws.route_redirects if r.source == f"manual-{self.t}"]), 1)

	def test_muitos_ausentes_nao_quebram_o_setup(self):
		# Título do Error Log tem 140 caracteres; a lista de ausentes vai na mensagem.
		mapa.urls_antigas = lambda: {f"produto/aus-{i}-{self.t}": f"AUSENTE-{i:03d}-{self.t}" for i in range(40)}
		setup_redirects()
		self.assertEqual(self._linhas(f"produto/aus-0-{self.t}"), [])

	def test_corrige_alvo(self):
		garantir_redirect(f"produto/x-{self.t}", "/velho")
		setup_redirects()
		self.assertEqual(self._linhas(f"produto/x-{self.t}")[0].target, "/" + self.wi.route)

	def test_contact_vai_para_contato(self):
		setup_redirects()
		r = self._resp("contact")
		self.assertEqual(r.status_code, 301)
		self.assertTrue(r.headers["Location"].endswith("/contato"))

	def test_about_e_shop_by_category_vao_para_home(self):
		for path in ("about", "shop-by-category"):
			r = self._resp(path)
			self.assertEqual(r.status_code, 301, path)
			self.assertTrue(r.headers["Location"].endswith("/"), r.headers["Location"])

	def test_barra_final_mesmo_301(self):
		setup_redirects()
		alvo = "/" + self.wi.route
		for path in (f"produto/x-{self.t}", f"produto/x-{self.t}/"):
			r = self._resp(path)
			self.assertEqual(r.status_code, 301)
			self.assertTrue(r.headers["Location"].endswith(alvo), r.headers["Location"])

	def test_desativado_404_e_reativado_200_sem_setup(self):
		setup_redirects()
		rota = self.wi.route
		frappe.db.set_value("Website Item", self.wi.name, "published", 0)
		frappe.website.utils.clear_cache()
		self.assertEqual(self._resp(f"produto/x-{self.t}").status_code, 301)
		self.assertEqual(self._resp(rota).status_code, 404)
		frappe.db.set_value("Website Item", self.wi.name, "published", 1)
		frappe.website.utils.clear_cache()
		self.assertEqual(self._resp(rota).status_code, 200)
