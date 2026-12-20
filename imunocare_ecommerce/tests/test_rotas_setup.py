"""loja-pronta-para-o-dominio 2.2: setup que regrava rotas sujas."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.enderecos.setup import setup_rotas


class TestRotasSetup(FrappeTestCase):
	def setUp(self):
		self.tag = frappe.generate_hash(length=5).lower()

	def tearDown(self):
		frappe.db.rollback()

	def _wi(self, nome, rota):
		item = frappe.get_doc(
			{"doctype": "Item", "item_code": f"RS-{frappe.generate_hash(length=6)}", "item_name": nome,
			 "item_group": "All Item Groups", "stock_uom": "Nos", "is_stock_item": 0}
		).insert(ignore_permissions=True)
		wi = frappe.get_doc(
			{"doctype": "Website Item", "item_code": item.name, "web_item_name": nome, "published": 1,
			 "item_group": "All Item Groups"}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Website Item", wi.name, "route", rota)
		return wi.name

	def _rota(self, dt, name):
		return frappe.db.get_value(dt, name, "route")

	def _cenario(self):
		t = self.tag
		a = self._wi(f"Vitamina Ção {t}", f"loja-imunocare/vitamina-cao-{t}-x9k2q")
		b = self._wi(f"Troca Alfa {t}", f"Troca-Beta-{t}")  # sujas (maiúscula) que trocam entre si
		c = self._wi(f"Troca Beta {t}", f"Troca-Alfa-{t}")
		g = frappe.get_doc(
			{"doctype": "Item Group", "item_group_name": f"Grupo Sujo Ção {t}",
			 "parent_item_group": "All Item Groups", "show_in_website": 1}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Item Group", g.name, "route", f"loja-imunocare/grupo-sujo-ção-{t}")
		ws = frappe.get_single("Website Settings")
		ws.append("route_redirects", {"source": f"antigo-{t}", "target": f"/loja-imunocare/vitamina-cao-{t}-x9k2q"})
		ws.save(ignore_permissions=True)
		return a, b, c, g.name

	def test_regrava_rotas_sujas_e_reaponta_regra(self):
		t = self.tag
		a, b, c, g = self._cenario()
		setup_rotas()
		self.assertEqual(self._rota("Website Item", a), f"vitamina-cao-{t}")
		self.assertEqual(self._rota("Website Item", b), f"troca-alfa-{t}")
		self.assertEqual(self._rota("Website Item", c), f"troca-beta-{t}")
		self.assertEqual(self._rota("Item Group", g), f"loja-imunocare/grupo-sujo-cao-{t}")
		ws = frappe.get_single("Website Settings")
		alvo = [r.target for r in ws.route_redirects if r.source == f"antigo-{t}"]
		self.assertEqual(alvo, [f"/vitamina-cao-{t}"])
		self.assertFalse([r for r in ws.route_redirects if r.source == f"loja-imunocare/vitamina-cao-{t}-x9k2q"])

	def test_rota_limpa_com_nome_diferente_fica_intacta(self):
		t = self.tag
		w = self._wi(f"Nome Novo {t}", f"nome-antigo-{t}")
		g = frappe.get_doc(
			{"doctype": "Item Group", "item_group_name": f"Grupo Novo {t}",
			 "parent_item_group": "All Item Groups", "show_in_website": 1}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Item Group", g.name, "route", f"grupo-antigo-{t}")
		setup_rotas()
		self.assertEqual(self._rota("Website Item", w), f"nome-antigo-{t}")
		self.assertEqual(self._rota("Item Group", g.name), f"grupo-antigo-{t}")

	def test_rota_manual_limpa_do_gestor_fica_intacta(self):
		t = self.tag
		w = self._wi(f"Qualquer Coisa {t}", f"minha-rota-{t}-2")
		setup_rotas()
		self.assertEqual(self._rota("Website Item", w), f"minha-rota-{t}-2")

	def test_categoria_filha_acompanha_pai_sujo(self):
		t = self.tag
		_, _, _, g = self._cenario()
		f = frappe.get_doc(
			{"doctype": "Item Group", "item_group_name": f"Filho {t}", "parent_item_group": g,
			 "show_in_website": 1}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Item Group", f.name, "route", f"loja-imunocare/grupo-sujo-ção-{t}/filho-{t}")
		setup_rotas()
		self.assertEqual(self._rota("Item Group", f.name), f"loja-imunocare/grupo-sujo-cao-{t}/filho-{t}")

	def test_segunda_execucao_nao_muda(self):
		self._cenario()
		setup_rotas()
		self.assertEqual(setup_rotas(), {})

	def test_depois_de_setup_catalogo_nao_desfaz(self):
		from imunocare_ecommerce.catalogo.setup import setup_catalogo
		t = self.tag
		a, *_ = self._cenario()
		setup_rotas()
		setup_catalogo()
		setup_rotas()
		self.assertEqual(self._rota("Website Item", a), f"vitamina-cao-{t}")


class TestHomeComFalhaNaConsulta(FrappeTestCase):
	def test_home_monta_com_tudo_sem_estoque(self):
		import imunocare_ecommerce.catalogo.setup as setup
		from imunocare_ecommerce.tests.utils_disponibilidade import servico_com_saldo, website_item_publicado

		grupo = frappe.get_doc({"doctype": "Item Group", "item_group_name": f"Teste Home {frappe.generate_hash(length=6)}",
			"parent_item_group": "All Item Groups", "is_group": 0}).insert(ignore_permissions=True).name
		servico = servico_com_saldo(f"TESTE-HOME-{frappe.generate_hash(length=6)}")[0]
		website_item_publicado(servico, website_item_groups=[{"item_group": grupo}])

		with patch.object(setup, "SECOES_HOME_ORDEM", [grupo]), \
			patch("imunocare_ecommerce.catalogo.disponibilidade._disponibilidade", side_effect=Exception("x")), \
			patch("imunocare_ecommerce.catalogo.disponibilidade.frappe.log_error"):
			itens = [i for s in setup.secoes_para_home() for i in s["itens"]]
		self.assertEqual([i["nome"] for i in itens], [servico])
		self.assertEqual(itens[0]["imun_disponivel"], 0)
