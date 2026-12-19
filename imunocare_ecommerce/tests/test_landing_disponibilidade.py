"""disponibilidade-pelo-estoque 3.1: JSON-LD com InStock/OutOfStock pela regra da página."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.landing.api import _build
from imunocare_ecommerce.tests.utils_disponibilidade import servico_com_saldo, website_item_publicado


class TestJsonLdDisponibilidade(FrappeTestCase):
	def test_availability_pelo_saldo(self):
		t = frappe.generate_hash(length=6).upper()
		for sufixo, qtd, esperado in (("COM", 1, "InStock"), ("SEM", 0, "OutOfStock")):
			s = servico_com_saldo(f"T-LD-{t}-{sufixo}", qtd)[0]
			wi = website_item_publicado(s, route=f"t-ld-{t.lower()}-{sufixo.lower()}")
			with patch("imunocare_ecommerce.landing.api._preco", return_value=10.0):
				ld = _build(frappe.db.get_value("Website Item", wi, "route"))
			grafo = ld.get("@graph", [ld])[0]
			self.assertEqual(grafo["offers"]["availability"], f"https://schema.org/{esperado}")


class TestHomeSemEstoque(FrappeTestCase):
	def test_card_zerado_mostra_tarja_no_lugar_do_agendar(self):
		def card(nome, disp):
			return {"nome": nome, "route": "x", "imagem": None, "preco": 10, "descricao": "", "imun_disponivel": disp}

		secoes = [{"nome": "Vacinas", "route": "vacinas", "itens": [card("Zerada", 0), card("Com saldo", 1)]}]
		# sem o extends: renderiza só o corpo da home, sem a página-base do Frappe
		fonte = frappe.get_app_path("imunocare_ecommerce", "www", "index.html")
		corpo = open(fonte, encoding="utf-8").read().split("\n", 1)[1]
		html = frappe.render_template(corpo, {"secoes": secoes, "nav_categorias": [], "medicos": []})
		bloco = html.split("Zerada", 1)[1].split("Com saldo", 1)
		self.assertIn("imun-sem-estoque", bloco[0])
		self.assertNotIn("imun-card-go", bloco[0])
		self.assertIn("imun-card-go", bloco[1])


class TestJsonLdFalhaNaConsulta(FrappeTestCase):
	def test_falha_vira_out_of_stock(self):
		s = servico_com_saldo(f"T-LDF-{frappe.generate_hash(length=6).upper()}", 1)[0]
		wi = website_item_publicado(s, route=f"t-ldf-{frappe.generate_hash(length=6).lower()}")
		with patch("imunocare_ecommerce.landing.api._preco", return_value=10.0), \
			patch("imunocare_ecommerce.catalogo.disponibilidade._disponibilidade", side_effect=Exception("x")), \
			patch("imunocare_ecommerce.catalogo.disponibilidade.frappe.log_error"):
			ld = _build(frappe.db.get_value("Website Item", wi, "route"))
		self.assertEqual(ld.get("@graph", [ld])[0]["offers"]["availability"], "https://schema.org/OutOfStock")
