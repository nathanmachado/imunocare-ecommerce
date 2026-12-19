"""disponibilidade-pelo-estoque 1.1: regra única de disponibilidade pelo saldo do insumo."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.catalogo.disponibilidade import disponibilidade, disponivel, disponivel_pagina
from imunocare_ecommerce.tests.utils_disponibilidade import dar_saldo, nova_medication, novo_item, servico_com_saldo


class TestDisponibilidade(FrappeTestCase):
	def setUp(self):
		self.t = frappe.generate_hash(length=6).upper()
		self.dep = frappe.db.get_value("Warehouse", {"is_group": 0})
		self.dep2 = frappe.db.get_value("Warehouse", {"is_group": 0, "name": ["!=", self.dep]})
		if not (self.dep and self.dep2):
			self.skipTest("site sem 2 depósitos")

	def _apl(self, sufixo, qtd=1):
		return servico_com_saldo(f"T-{self.t}-{sufixo}", qtd, self.dep)[0]

	def test_com_saldo(self):
		self.assertTrue(disponivel(self._apl("A")))

	def test_saldo_em_dois_depositos(self):
		s, ins, _ = servico_com_saldo(f"T-{self.t}-B", 0)
		dar_saldo(ins, -2, self.dep)
		dar_saldo(ins, 5, self.dep2)
		self.assertTrue(disponivel(s))

	def test_zerado(self):
		self.assertFalse(disponivel(self._apl("C", 0)))

	def test_saldo_so_em_lote_vencido_vale(self):
		# validade é ignorada: só Bin.actual_qty conta
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		s = novo_item(f"T-{self.t}-D")
		ins = novo_item(f"T-{self.t}-D1", 1)
		frappe.db.set_value("Item", ins, {"has_batch_no": 1, "has_expiry_date": 1, "create_new_batch": 0, "shelf_life_in_days": 365})
		nova_medication(f"T-{self.t}-D", [s, ins])
		lote = frappe.get_doc({"doctype": "Batch", "batch_id": f"L-{self.t}-D", "item": ins}).insert(ignore_permissions=True).name
		make_stock_entry(item_code=ins, qty=3, to_warehouse=self.dep, rate=1, batch_no=lote)
		frappe.db.set_value("Batch", lote, "expiry_date", frappe.utils.add_days(frappe.utils.nowdate(), -1))
		self.assertTrue(disponivel(s))

	def test_sem_medication(self):
		self.assertFalse(disponivel(novo_item(f"T-{self.t}-E")))

	def test_medication_com_dois_insumos_vale_o_primeiro(self):
		s, i1 = novo_item(f"T-{self.t}-F"), novo_item(f"T-{self.t}-F1", 1)
		i2 = novo_item(f"T-{self.t}-F2", 1)
		nova_medication(f"T-{self.t}-F", [s, i1, i2])
		dar_saldo(i2, 9, self.dep)
		self.assertFalse(disponivel(s))
		dar_saldo(i1, 1, self.dep)
		self.assertTrue(disponivel(s))

	def test_item_em_duas_medications_exige_todas(self):
		s, ins, _ = servico_com_saldo(f"T-{self.t}-G", 1, self.dep)
		i2 = novo_item(f"T-{self.t}-G2", 1)
		nova_medication(f"T-{self.t}-G2", [s, i2])
		self.assertFalse(disponivel(s))
		dar_saldo(i2, 1, self.dep)
		self.assertTrue(disponivel(s))

	def test_desativado(self):
		s = self._apl("H")
		frappe.db.set_value("Item", s, "disabled", 1)
		self.assertFalse(disponivel(s))

	def _plano(self, apls):
		"""Plano com um Therapy Type por APL; o insert do Template cria o linked_item."""
		grupo = frappe.db.get_value("Item Group", {"is_group": 0})
		t = frappe.new_doc("Therapy Plan Template")
		t.plan_name = f"Plano {self.t} {len(apls)}{apls[0][-2:]}"
		t.item_code = t.plan_name.lower().replace(" ", "-")
		t.item_name = t.plan_name
		t.item_group = grupo
		for a in apls:
			# db_insert evita o after_insert nativo, que cria um Item homônimo
			if not frappe.db.exists("Therapy Type", f"TT {a}"):
				frappe.get_doc({"doctype": "Therapy Type", "name": f"TT {a}", "therapy_type": f"TT {a}", "item": a,
					"item_code": a, "item_name": a, "item_group": grupo, "rate": 1}).db_insert()
			tt = f"TT {a}"
			t.append("therapy_types", {"therapy_type": tt, "no_of_sessions": 1, "rate": 0, "amount": 0})
		t.insert(ignore_permissions=True)
		return t.linked_item

	def test_combo(self):
		a, b = self._apl("I1"), self._apl("I2")
		self.assertTrue(disponivel(self._plano([a, b])))
		a2, b2 = self._apl("J1"), self._apl("J2", 0)
		self.assertFalse(disponivel(self._plano([a2, b2])))

	def test_combo_com_vacina_sem_insumo(self):
		a, b = self._apl("K1"), novo_item(f"T-{self.t}-K2")
		self.assertFalse(disponivel(self._plano([a, b])))

	def test_pagina_com_apresentacoes(self):
		a, b = self._apl("L1", 0), self._apl("L2")
		linhas = [frappe._dict(website_item="WI", item_code=a), frappe._dict(website_item="WI", item_code=b)]
		with patch("imunocare_ecommerce.catalogo.disponibilidade.linhas_apresentacao", return_value=linhas):
			self.assertTrue(disponivel_pagina("WI"))
		with patch("imunocare_ecommerce.catalogo.disponibilidade.linhas_apresentacao", return_value=linhas[:1]):
			self.assertFalse(disponivel_pagina("WI"))

	def test_pagina_sem_apresentacoes_usa_o_proprio_item(self):
		a = self._apl("M")
		with patch("imunocare_ecommerce.catalogo.disponibilidade.linhas_apresentacao", return_value=[]), \
			patch("frappe.db.get_value", return_value=a):
			self.assertTrue(disponivel_pagina("WI"))

	def test_uma_consulta_de_bin_para_varios_itens(self):
		itens = [self._apl(f"N{i}") for i in range(4)]
		real, chamadas = frappe.get_all, []
		def espiao(doctype, *a, **k):
			chamadas.append(doctype)
			return real(doctype, *a, **k)
		with patch("frappe.get_all", espiao):
			r = disponibilidade(itens)
		self.assertTrue(all(r.values()))
		self.assertEqual(chamadas.count("Bin"), 1)


class TestFalhaNaConsulta(FrappeTestCase):
	"""arestas-da-disponibilidade 1.1: falha na consulta = sem estoque, com log pela fila."""

	def test_disponibilidade_falha_devolve_tudo_false(self):
		with patch("imunocare_ecommerce.catalogo.disponibilidade._disponibilidade", side_effect=Exception("x")), \
			patch("imunocare_ecommerce.catalogo.disponibilidade.frappe.log_error") as log:
			self.assertEqual(disponibilidade(["A", "B"]), {"A": False, "B": False})
		self.assertTrue(log.call_args.kwargs["defer_insert"])

	def test_paginas_e_pagina_com_linhas_lancando(self):
		from imunocare_ecommerce.catalogo.disponibilidade import paginas_disponiveis

		with patch("imunocare_ecommerce.catalogo.disponibilidade.linhas_apresentacao", side_effect=Exception("x")), \
			patch("imunocare_ecommerce.catalogo.disponibilidade.frappe.log_error") as log:
			self.assertEqual(paginas_disponiveis({"P": "A"}), {"P": False})
			self.assertFalse(disponivel_pagina("P"))
		self.assertTrue(log.called)

	def test_item_de_estoque_vale_o_proprio_saldo(self):
		dep = frappe.db.get_value("Warehouse", {"is_group": 0})
		t = frappe.generate_hash(length=6).upper()
		com, sem = novo_item(f"T-{t}-PC", 1), novo_item(f"T-{t}-PS", 1)
		dar_saldo(com, 2, dep)
		self.assertEqual(disponibilidade([com, sem]), {com: True, sem: False})
