# -*- coding: utf-8 -*-
"""Imunocare Ecommerce Settings — Single DocType (Feature 55 / A1.4).

Configuração do disclaimer de conformidade de saúde e de textos usados nos
dados estruturados (SEO) das páginas de produto/serviço da loja. Nenhum
segredo/API key vive aqui (Google Ads/Gemini/Meta são configuração de outra
atividade, B/C/D) — só texto editorial.
"""

from __future__ import annotations

import frappe
import frappe.website.utils
from frappe.model.document import Document


class ImunocareEcommerceSettings(Document):
	def on_update(self):
		# O GTM entra no head_html cacheado das páginas públicas.
		frappe.website.utils.clear_cache()
		from imunocare_ecommerce.agendamento.domiciliar import setup_domiciliar

		# Garante o Item da taxa e o preço sem nunca barrar o save das Settings.
		setup_domiciliar()
