import frappe
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.rastreio.funil import registrar_conversao

CELULAR = "+5511999990016"


class TestRastreioFunil(FrappeTestCase):
	def setUp(self):
		frappe.db.delete("CRM Lead", {"mobile_no": CELULAR})
		if not frappe.db.exists("CRM Lead Status", "Concluído"):
			frappe.get_doc(
				{"doctype": "CRM Lead Status", "lead_status": "Concluído", "type": "Won"}
			).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.delete("CRM Lead", {"mobile_no": CELULAR})
		frappe.db.rollback()

	def _lead(self, status=None):
		lead = frappe.get_doc(
			{"doctype": "CRM Lead", "first_name": "Teste", "mobile_no": CELULAR, "source": "Direto"}
		).insert(ignore_permissions=True)
		if status:
			# set_value evita hooks do crm_custom na gravação do status
			frappe.db.set_value("CRM Lead", lead.name, "status", status)
		return lead.name

	def test_lead_concluido_nao_e_reusado(self):
		concluido = self._lead("Concluído")
		novo = registrar_conversao("lead_form_submit", phone=CELULAR)
		self.assertTrue(novo)
		self.assertNotEqual(novo, concluido)
		self.assertEqual(frappe.db.get_value("CRM Lead", concluido, "status"), "Concluído")

	def test_lead_aberto_e_reusado(self):
		aberto = self._lead()
		self.assertEqual(registrar_conversao("lead_form_submit", phone=CELULAR), aberto)
