"""Disponibilidade no site pelo saldo do insumo (disponibilidade-pelo-estoque 1.1)."""

import frappe

from imunocare_ecommerce.catalogo.apresentacoes import linhas_apresentacao


def _falha(codigos) -> dict:
	# GET faz rollback: defer_insert manda o log pela fila
	frappe.log_error(title="Disponibilidade da loja", defer_insert=True)
	return dict.fromkeys(codigos, False)


def disponibilidade(item_codes) -> dict:
	"""item_code -> bool; falha na consulta = tudo False (regra única: na dúvida, sem estoque)."""
	codes = [c for c in item_codes if c]
	try:
		return _disponibilidade(codes)
	except Exception:
		return _falha(codes)


def _disponibilidade(item_codes) -> dict:
	"""item_code -> bool: não desativado e todo insumo ligado com saldo > 0 (validade ignorada);
	item de estoque (não plano) vale o próprio saldo."""
	codes = list(dict.fromkeys(c for c in item_codes if c))
	if not codes:
		return {}
	desativados = set(frappe.get_all("Item", filters={"name": ["in", codes], "disabled": 1}, pluck="name"))

	# plano/combo -> APL de cada Therapy Type; demais itens são o próprio serviço
	servicos = {c: [c] for c in codes}
	planos = frappe.get_all("Therapy Plan Template", filters={"linked_item": ["in", codes]}, fields=["name", "linked_item"])
	if planos:
		por_plano = {p.name: p.linked_item for p in planos}
		for c in por_plano.values():
			servicos[c] = []
		linhas = frappe.get_all("Therapy Plan Template Detail", filters={"parent": ["in", list(por_plano)]},
			fields=["parent", "therapy_type"], order_by="parent, idx")
		apl = dict(frappe.get_all("Therapy Type", filters={"name": ["in", list({l.therapy_type for l in linhas})]},
			fields=["name", "item"], as_list=True))
		for l in linhas:
			servicos[por_plano[l.parent]].append(apl.get(l.therapy_type))  # None = vacina sem item

	proprios = set(frappe.get_all("Item", filters={"name": ["in", [c for c in codes if servicos[c] == [c]]], "is_stock_item": 1}, pluck="name"))

	todos = {s for lst in servicos.values() for s in lst if s}
	meds = {}  # servico -> medications que o ligam
	if todos:
		for l in frappe.get_all("Medication Linked Item", filters={"item_code": ["in", list(todos)], "parenttype": "Medication"},
			fields=["item_code", "parent"]):
			meds.setdefault(l.item_code, set()).add(l.parent)

	# insumo = 1º item por idx com is_stock_item (mesma regra da baixa em clinic_ext/medication_items.py)
	nomes_med = {m for s in meds.values() for m in s}
	insumo = {}
	if nomes_med:
		ligados = frappe.get_all("Medication Linked Item", filters={"parent": ["in", list(nomes_med)], "parenttype": "Medication"},
			fields=["parent", "item_code"], order_by="parent, idx")
		estoque = set(frappe.get_all("Item", filters={"name": ["in", list({l.item_code for l in ligados})], "is_stock_item": 1}, pluck="name"))
		for l in ligados:
			if l.item_code in estoque:
				insumo.setdefault(l.parent, l.item_code)

	saldo = {}
	if insumo or proprios:
		saldo = dict(frappe.get_all("Bin", filters={"item_code": ["in", list(set(insumo.values()) | proprios)]},
			fields=["item_code", "sum(actual_qty)"], group_by="item_code", as_list=True))

	def servico_ok(s):
		return bool(s) and bool(meds.get(s)) and all(saldo.get(insumo.get(m), 0) > 0 for m in meds[s])

	def ok(c):
		if c in proprios:
			return saldo.get(c, 0) > 0
		return bool(servicos[c]) and all(servico_ok(s) for s in servicos[c])

	return {c: c not in desativados and ok(c) for c in codes}


def disponivel(item_code) -> bool:
	return disponibilidade([item_code]).get(item_code, False)


def paginas_disponiveis(paginas: dict) -> dict:
	"""{website_item: item_code} -> {website_item: bool}; qualquer apresentação disponível, sem
	apresentações vale o próprio item. Uma única `disponibilidade()` para todas as páginas."""
	try:
		por_pagina = {}
		for l in linhas_apresentacao(website_item=list(paginas)) if paginas else []:
			por_pagina.setdefault(l.website_item, []).append(l.item_code)
		codes = {p: por_pagina.get(p) or [c] for p, c in paginas.items()}
		disp = disponibilidade([c for lst in codes.values() for c in lst])
		return {p: any(disp.get(c) for c in lst) for p, lst in codes.items()}
	except Exception:
		return _falha(paginas)


def disponivel_pagina(website_item) -> bool:
	nome = getattr(website_item, "name", website_item)
	try:
		return paginas_disponiveis({nome: frappe.db.get_value("Website Item", nome, "item_code")})[nome]
	except Exception:
		_falha([nome])
		return False
