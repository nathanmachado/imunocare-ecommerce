"""loja-pronta-para-o-dominio 2.1: rota limpa e fixa para produto e categoria."""

import re

import frappe
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.enderecos.rotas import slug_unico, garantir_redirect


class TestRotasLimpas(FrappeTestCase):
	def setUp(self):
		self.tag = frappe.generate_hash(length=5).lower()
		self.criados = []

	def tearDown(self):
		frappe.db.rollback()

	def _item(self, nome):
		code = f"RL-{frappe.generate_hash(length=6)}"
		item = frappe.get_doc(
			{"doctype": "Item", "item_code": code, "item_name": nome, "item_group": "All Item Groups",
			 "stock_uom": "Nos", "is_stock_item": 0}
		).insert(ignore_permissions=True)
		return item

	def _wi(self, item, nome):
		return frappe.get_doc(
			{"doctype": "Website Item", "item_code": item.name, "web_item_name": nome, "published": 1,
			 "item_group": "All Item Groups"}
		).insert(ignore_permissions=True)

	def test_rota_de_pagina_www_conta_como_ocupada(self):
		self.assertEqual(slug_unico("Contato", "Website Item"), "contato-2")

	def test_slug_sem_acento_minusculo(self):
		self.assertEqual(slug_unico("Vitamina B12 Açaí", "Website Item"), f"vitamina-b12-acai")

	def test_item_novo_rota_limpa_e_fixa(self):
		nome = f"Vitamina Ção {self.tag}"
		wi = self._wi(self._item(nome), nome)
		self.assertEqual(wi.route, f"vitamina-cao-{self.tag}")
		wi.web_item_name = "Outro Nome"
		wi.save(ignore_permissions=True)
		self.assertEqual(wi.route, f"vitamina-cao-{self.tag}")

	def test_mesmo_nome_gera_sufixo(self):
		nome = f"Produto Igual {self.tag}"
		a = self._wi(self._item(nome), nome)
		b = self._wi(self._item(nome), nome)
		self.assertEqual(a.route, f"produto-igual-{self.tag}")
		self.assertEqual(b.route, f"produto-igual-{self.tag}-2")

	def test_colisao_com_web_page(self):
		nome = f"Pagina Colide {self.tag}"
		frappe.get_doc(
			{"doctype": "Web Page", "title": nome, "route": f"pagina-colide-{self.tag}", "published": 1,
			 "content_type": "Rich Text", "main_section": "x"}
		).insert(ignore_permissions=True)
		wi = self._wi(self._item(nome), nome)
		self.assertEqual(wi.route, f"pagina-colide-{self.tag}-2")

	def test_colisao_com_redirect(self):
		garantir_redirect(f"redir-{self.tag}", "/x")
		garantir_redirect(f"redir-{self.tag}", "/x")
		ws = frappe.get_single("Website Settings")
		self.assertEqual(len([r for r in ws.route_redirects if r.source == re.escape(f"redir-{self.tag}")]), 1)
		self.assertEqual(slug_unico(f"Redir {self.tag}", "Website Item"), f"redir-{self.tag}-2")

	def test_item_group_slug_e_rename_301(self):
		pai = frappe.get_doc(
			{"doctype": "Item Group", "item_group_name": f"Pai {self.tag}", "is_group": 1,
			 "parent_item_group": "All Item Groups", "show_in_website": 1}
		).insert(ignore_permissions=True)
		nome = f"Grupo Novo {self.tag}"
		g = frappe.get_doc(
			{"doctype": "Item Group", "item_group_name": nome, "parent_item_group": pai.name,
			 "show_in_website": 1}
		).insert(ignore_permissions=True)
		antiga = f"{pai.route}/grupo-novo-{self.tag}"
		self.assertEqual(g.route, antiga)
		novo = f"Grupo Renomeado {self.tag}"
		frappe.rename_doc("Item Group", g.name, novo, force=True)
		g = frappe.get_doc("Item Group", novo)
		self.assertEqual(g.route, antiga)  # rota gravada é respeitada
		g.route = None  # o setup zera a rota no rename; o hook regrava e registra o 301
		g.save(ignore_permissions=True)
		self.assertEqual(g.route, f"{pai.route}/grupo-renomeado-{self.tag}")
		ws = frappe.get_single("Website Settings")
		self.assertIn((re.escape(antiga), "/" + g.route), [(r.source, r.target) for r in ws.route_redirects])
