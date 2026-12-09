import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.website.serve import get_response_content

DT = "Imunocare Ecommerce Settings"
CAMPOS = ("whatsapp_numero", "whatsapp_mensagem_inicial", "telefone_numero",
	"endereco_clinica", "horario_atendimento")


class TestContatoPagina(FrappeTestCase):
	def setUp(self):
		self._orig = {c: frappe.db.get_single_value(DT, c) for c in CAMPOS}
		frappe.set_user("Guest")

	def tearDown(self):
		frappe.set_user("Administrator")
		for c, v in self._orig.items():
			frappe.db.set_single_value(DT, c, v)
		frappe.clear_document_cache(DT, DT)
		frappe.db.rollback()

	def _render(self, **kw):
		for c in CAMPOS:
			frappe.db.set_single_value(DT, c, kw.get(c) or "")
		frappe.clear_document_cache(DT, DT)
		return get_response_content("/contato")

	def test_com_endereco(self):
		html = self._render(whatsapp_numero="5534996390522", telefone_numero="+553432100522",
			endereco_clinica="Rua X, 1 <b>", horario_atendimento="Seg a Sex")
		self.assertIn("https://wa.me/5534996390522", html)
		self.assertIn("tel:+553432100522", html)
		self.assertIn("imun-contato-endereco", html)
		self.assertIn("Rua X, 1 &lt;b&gt;", html)
		self.assertIn("imun-contato-horario", html)
		self.assertIn("imun-flutuantes", html)

	def test_sem_endereco(self):
		html = self._render(whatsapp_numero="5534996390522", telefone_numero="+553432100522")
		self.assertIn("https://wa.me/5534996390522", html)
		self.assertNotIn("imun-contato-endereco", html)
		self.assertNotIn("imun-contato-horario", html)

	def test_sem_nada_nao_mostra_flutuantes(self):
		html = self._render()
		self.assertNotIn('class="imun-flutuantes"', html)
