import frappe
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.contato.setup import setup_contato
from imunocare_ecommerce.contato.utils import contato_loja

DT = "Imunocare Ecommerce Settings"
CAMPOS = ("whatsapp_numero", "whatsapp_mensagem_inicial", "telefone_numero",
	"endereco_clinica", "horario_atendimento")


class TestContato(FrappeTestCase):
	def setUp(self):
		self._orig = {c: frappe.db.get_single_value(DT, c) for c in CAMPOS}

	def tearDown(self):
		for c, v in self._orig.items():
			frappe.db.set_single_value(DT, c, v)
		frappe.db.rollback()

	def _set(self, **kw):
		for c in CAMPOS:
			frappe.db.set_single_value(DT, c, kw.get(c) or "")

	def test_cheio(self):
		self._set(whatsapp_numero="5534996390522", whatsapp_mensagem_inicial="Olá, quero agendar",
			telefone_numero="+553432100522", endereco_clinica="Rua X, 1", horario_atendimento="Seg a Sex")
		d = contato_loja()
		self.assertEqual(d["whatsapp_link"], "https://wa.me/5534996390522?text=Ol%C3%A1%2C%20quero%20agendar")
		self.assertEqual(d["telefone_link"], "tel:+553432100522")
		self.assertEqual(d["telefone_exibicao"], "+55 (34) 3210-0522")
		self.assertEqual(d["endereco"], "Rua X, 1")
		self.assertEqual(d["horario"], "Seg a Sex")

	def test_vazio(self):
		self._set()
		self.assertEqual(contato_loja(), {})

	def test_whatsapp_sem_mensagem(self):
		self._set(whatsapp_numero="5534996390522")
		d = contato_loja()
		self.assertEqual(d["whatsapp_link"], "https://wa.me/5534996390522")
		self.assertNotIn("telefone_link", d)

	def test_setup_so_se_vazio(self):
		self._set(whatsapp_numero="5511999999999")
		setup_contato()
		self.assertEqual(frappe.db.get_single_value(DT, "whatsapp_numero"), "5511999999999")
		self.assertEqual(frappe.db.get_single_value(DT, "telefone_numero"), "+553432100522")
		self._set()
		setup_contato()
		self.assertEqual(frappe.db.get_single_value(DT, "whatsapp_numero"), "5534996390522")
		self.assertFalse(frappe.db.get_single_value(DT, "endereco_clinica"))
