"""301 de endereço antigo/renomeado (loja-pronta-para-o-dominio D2)."""

import re

import frappe


def garantir_redirect(source, target):
	"""Upsert de source→target em Website Settings; nunca apaga linha existente."""
	# o resolvedor do Frappe trata source como regex terminada em $; sem barras nas pontas
	# ele casa /x e /x/ no mesmo salto
	chave = re.escape(source.strip("/ "))
	ws = frappe.get_single("Website Settings")
	for r in ws.route_redirects:
		if r.source == chave:
			if r.target == target:
				return
			r.target = target
			break
	else:
		ws.append("route_redirects", {"source": chave, "target": target})
	ws.save(ignore_permissions=True)
