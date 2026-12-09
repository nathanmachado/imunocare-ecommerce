"""Task 5.1 — GTM com Consent Mode: default denied -> update se aceito -> GTM, só em página pública."""

from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.catalogo.jinja_utils import injetar_gtm_consent, snippet_gtm
from imunocare_ecommerce.rastreio.api import config

_CID = "GTM-TEST123"


def _ctx(path="/", head=""):
	return frappe._dict(path=path, head_html=head, boot={})


class TestGtmConsent(FrappeTestCase):
	def setUp(self):
		frappe.reload_doc("imunocare_ecommerce", "doctype", "imunocare_ecommerce_settings")
		self.orig = frappe.db.get_single_value("Imunocare Ecommerce Settings", "gtm_container_id")
		self.user = frappe.session.user
		frappe.set_user("Guest")

	def tearDown(self):
		frappe.set_user(self.user)
		frappe.db.set_single_value("Imunocare Ecommerce Settings", "gtm_container_id", self.orig)

	def _set(self, v):
		frappe.db.set_single_value("Imunocare Ecommerce Settings", "gtm_container_id", v)

	def test_ordem_default_update_gtm(self):
		self._set(_CID)
		c = _ctx(head="<meta x>")
		injetar_gtm_consent(c)
		h = c.head_html
		self.assertTrue(h.startswith("<meta x>"))
		i_def, i_upd, i_gtm = h.index("'consent','default'"), h.index("'consent','update'"), h.index("gtm.js")
		self.assertTrue(i_def < i_upd < i_gtm)
		self.assertIn("ad_storage:'denied'", h)
		self.assertIn("c==='granted'||c==='aceito'", h)
		self.assertIn(_CID, h)

	def test_sem_conteiner_nada(self):
		self._set("")
		c = _ctx()
		injetar_gtm_consent(c)
		self.assertEqual(c.head_html, "")

	def test_id_invalido_nao_injeta(self):
		self.assertEqual(snippet_gtm("GTM-X');alert(1);//"), "")
		self.assertEqual(snippet_gtm("gtm-abc"), "")

	def test_rotas_privadas(self):
		self._set(_CID)
		for p in ("/me", "/orders", "/area-do-medico", "/orders/SO-1"):
			c = _ctx(path=p)
			injetar_gtm_consent(c)
			self.assertEqual(c.head_html, "", p)

	def test_pagina_de_erro_de_rota_privada(self):
		# Visitante em /me recebe a página 403 (path "message"); vale a URL pedida.
		self._set(_CID)
		orig = getattr(frappe.local, "request", None)
		frappe.local.request = frappe._dict(path="/me")
		try:
			c = _ctx(path="message")
			injetar_gtm_consent(c)
			self.assertEqual(c.head_html, "")
		finally:
			if orig is None:
				del frappe.local.request
			else:
				frappe.local.request = orig

	def _website_user(self):
		email = "gtm.website.user@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "Gtm", "user_type": "Website User", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		return email

	def test_system_user_nao_injeta(self):
		self._set(_CID)
		frappe.set_user("Administrator")
		c = _ctx()
		injetar_gtm_consent(c)
		self.assertEqual(c.head_html, "")

	def test_website_user_em_pagina_publica_injeta(self):
		self._set(_CID)
		frappe.set_user(self._website_user())
		c = _ctx(path="/contato")
		injetar_gtm_consent(c)
		self.assertIn("gtm.js", c.head_html)

	def test_website_user_em_rotas_restritas_nao_injeta(self):
		self._set(_CID)
		frappe.set_user(self._website_user())
		for p in ("/me", "/orders/x", "/area-do-medico", "/invoices", "/addresses", "/update-password", "/app/home"):
			c = _ctx(path=p)
			injetar_gtm_consent(c)
			self.assertEqual(c.head_html, "", p)

	def test_segmento_diferente_injeta(self):
		self._set(_CID)
		c = _ctx(path="/mesa-hipotetica")
		injetar_gtm_consent(c)
		self.assertIn("gtm.js", c.head_html)

	def test_desk_nao_injeta(self):
		self._set(_CID)
		c = _ctx()
		c.boot = {"__messages": {"a": "b"}}
		injetar_gtm_consent(c)
		self.assertEqual(c.head_html, "")

	def test_config_devolve_gtm(self):
		self._set(_CID)
		self.assertEqual(config()["gtm_container_id"], _CID)
		self._set("")
		self.assertEqual(config()["gtm_container_id"], "")

	def test_pagina_renderizada(self):
		from frappe.website.serve import get_response_content
		from frappe.website.utils import clear_cache

		self._set(_CID)
		clear_cache()
		html = get_response_content("/contato")
		self.assertTrue(html.index("'consent','default'") < html.index("'consent','update'") < html.index("gtm.js"))
		self._set("")
		clear_cache()
		self.assertNotIn("googletagmanager", get_response_content("/contato"))
