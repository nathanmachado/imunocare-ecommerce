"""Preenche o contato público já aprovado, só onde o gestor ainda não escreveu."""

import frappe

DT = "Imunocare Ecommerce Settings"
_PADRAO = {"whatsapp_numero": "5534996390522", "telefone_numero": "+553432100522"}


def setup_contato():
	for campo, valor in _PADRAO.items():
		if not frappe.db.get_single_value(DT, campo):
			frappe.db.set_single_value(DT, campo, valor)
