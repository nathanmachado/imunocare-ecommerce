import frappe
from frappe.tests.utils import FrappeTestCase
from imunocare_crm_custom.overrides.crm_deal import EM_ORCAMENTO

from imunocare_ecommerce.rastreio.funil import registrar_conversao

CELULAR = "+5511999990016"
EMAIL = "rastreio-funil@imunocare.test"


class TestRastreioFunil(FrappeTestCase):
	def setUp(self):
		frappe.db.delete("CRM Lead", {"mobile_no": CELULAR})
		frappe.db.delete("CRM Lead", {"email": EMAIL})
		if not frappe.db.exists("CRM Lead Status", "Concluído"):
			frappe.get_doc(
				{"doctype": "CRM Lead Status", "lead_status": "Concluído", "type": "Won"}
			).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.delete("CRM Lead", {"mobile_no": CELULAR})
		frappe.db.delete("CRM Lead", {"email": EMAIL})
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

	def _lead_com_negocio(self, status, **campos):
		lead = self._lead()
		# db_insert: sem hooks do crm_custom; a regra só lê lead e status do Negócio
		deal = frappe.get_doc({"doctype": "CRM Deal", "lead": lead, "status": status})
		deal.name = "TESTE-RASTREIO-DEAL"
		deal.db_insert()
		frappe.db.set_value("CRM Lead", lead, {"converted": 1, **campos})
		return lead

	def test_lead_com_negocio_aberto_e_completado_pelo_celular(self):
		lead = self._lead_com_negocio(EM_ORCAMENTO)
		self.assertEqual(registrar_conversao("lead_form_submit", phone=CELULAR, email=EMAIL), lead)
		self.assertEqual(frappe.db.get_value("CRM Lead", lead, "email"), EMAIL)

	def test_lead_com_negocio_aberto_e_completado_pelo_email(self):
		lead = self._lead_com_negocio(EM_ORCAMENTO, email=EMAIL, mobile_no="")
		self.assertEqual(registrar_conversao("lead_form_submit", email=EMAIL, phone=CELULAR), lead)
		self.assertEqual(frappe.db.get_value("CRM Lead", lead, "mobile_no"), CELULAR)

	def test_lead_com_negocio_agendado_nao_e_reusado(self):
		agendado = self._lead_com_negocio("Agendado")
		novo = registrar_conversao("lead_form_submit", phone=CELULAR)
		self.assertTrue(novo)
		self.assertNotEqual(novo, agendado)
