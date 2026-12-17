"""loja-pronta-para-o-dominio 3.1: mapa de URLs antigas → item_code e resolução da rota."""

import frappe
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.enderecos import mapa


class TestMapaEnderecos(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def _wi(self, publicado, nome):
		code = f"MP-{frappe.generate_hash(length=6)}"
		frappe.get_doc(
			{"doctype": "Item", "item_code": code, "item_name": nome, "item_group": "All Item Groups",
			 "stock_uom": "Nos", "is_stock_item": 0}
		).insert(ignore_permissions=True)
		wi = frappe.get_doc(
			{"doctype": "Website Item", "item_code": code, "web_item_name": nome, "published": publicado,
			 "item_group": "All Item Groups"}
		).insert(ignore_permissions=True)
		return code, wi.route

	def test_expansao_dos_prefixos(self):
		urls = mapa.urls_antigas()
		self.assertEqual(urls["product/dengue"], "APL-DENGUE")
		self.assertEqual(urls["produto/dengue"], "APL-DENGUE")
		self.assertEqual(urls["hpv"], "APL-HPV9")
		self.assertEqual(len(urls), 2 * len(mapa.SLUGS_DE_PRODUTO) + len(mapa.URLS_AVULSAS))
		self.assertFalse([u for u in urls if u.startswith("/") or u.endswith("/")])

	def test_combos_hpv_apontam_para_o_plano_de_tres_doses(self):
		self.assertEqual(mapa.SLUGS_DE_PRODUTO["combo3-hpv"], "PLANO-HPV9-TRES-DOSES")
		self.assertEqual(mapa.SLUGS_DE_PRODUTO["combo2-hpv"], "PLANO-HPV9-TRES-DOSES")

	def test_resolve_publicado_e_despublicado_e_lista_sem_website_item(self):
		pub, rota_pub = self._wi(1, f"Pub {frappe.generate_hash(length=5)}")
		desp, rota_desp = self._wi(0, f"Desp {frappe.generate_hash(length=5)}")
		urls = {"product/a": pub, "produto/a": pub, "product/b": desp, "product/c": "NAO-EXISTE-WI"}
		destinos, ausentes = mapa.resolver_destinos(urls)
		self.assertEqual(destinos["product/a"], "/" + rota_pub)
		self.assertEqual(destinos["produto/a"], "/" + rota_pub)
		self.assertEqual(destinos["product/b"], "/" + rota_desp)
		self.assertNotIn("product/c", destinos)
		self.assertEqual(ausentes, ["NAO-EXISTE-WI"])

	def test_todo_item_code_do_mapa_existe_no_catalogo(self):
		codes = set(mapa.urls_antigas().values())
		faltam = sorted(c for c in codes if not frappe.db.exists("Item", c))
		# Catálogo local de desenvolvimento usa outros códigos; a prova contra prod é o curl da 7.1.
		if len(faltam) == len(codes):
			self.skipTest("catálogo local não tem os códigos de produção")
		self.assertEqual(faltam, [], f"item_code do mapa sem Item no catálogo: {faltam}")
