"""Fixtures de disponibilidade: serviço (APL) -> Medication -> insumo de estoque com saldo."""

import frappe

_GRUPO = lambda: frappe.db.get_value("Item Group", {"is_group": 0}, "name")


def novo_item(codigo, estoque=0):
	return frappe.get_doc({"doctype": "Item", "item_code": codigo, "item_name": codigo, "item_group": _GRUPO(),
		"stock_uom": "Nos", "is_stock_item": estoque, "valuation_rate": 1 if estoque else 0}).insert(ignore_permissions=True).name


def nova_medication(nome, itens):
	"""Medication com `itens` em linked_items (ordem = idx); db_insert evita o after_insert nativo."""
	m = frappe.new_doc("Medication")
	m.generic_name = nome
	for i in itens:
		m.append("linked_items", {"item": i, "item_code": i, "stock_uom": "Nos"})
	m.set_new_name()
	m.db_insert()
	for linha in m.linked_items:
		linha.parent, linha.parenttype, linha.parentfield = m.name, "Medication", "linked_items"
		linha.set_new_name()
		linha.db_insert()
	return m.name


def dar_saldo(insumo, qtd, deposito):
	"""Saldo direto na Bin (o teste não precisa do razão de estoque)."""
	nome = frappe.db.get_value("Bin", {"item_code": insumo, "warehouse": deposito})
	if nome:
		frappe.db.set_value("Bin", nome, "actual_qty", qtd)
	else:
		frappe.get_doc({"doctype": "Bin", "item_code": insumo, "warehouse": deposito, "actual_qty": qtd}).db_insert()


def ligar_insumo(servico, qtd=1, deposito=None):
	"""Liga um serviço já existente a um insumo de estoque com saldo; devolve (insumo, medication)."""
	frappe.db.set_value("Item", servico, "is_stock_item", 0)  # Item cru nasce com estoque=1 e viraria o insumo
	insumo = novo_item(f"{servico}-INS", estoque=1)
	med = nova_medication(servico, [servico, insumo])
	if qtd:
		dar_saldo(insumo, qtd, deposito or frappe.db.get_value("Warehouse", {"is_group": 0}))
	return insumo, med


def servico_com_saldo(codigo, qtd=1, deposito=None):
	"""Cria serviço + Medication + insumo de estoque com saldo; devolve (servico, insumo, medication)."""
	servico = novo_item(codigo)
	insumo, med = ligar_insumo(servico, qtd, deposito)
	return servico, insumo, med


def website_item_publicado(servico, **extra):
	"""Website Item publicado do serviço; devolve o name."""
	return frappe.get_doc({"doctype": "Website Item", "item_code": servico, "web_item_name": servico, "item_name": servico,
		"item_group": _GRUPO(), "published": 1, **extra}).insert(ignore_permissions=True, ignore_mandatory=True).name


def apagar_insumo(servico):
	"""Apaga o insumo e a Medication que `ligar_insumo` criou (Bins saem pelo Item.on_trash)."""
	for dt, nome in (("Item", f"{servico}-INS"), ("Medication", servico)):
		if frappe.db.exists(dt, nome):
			frappe.delete_doc(dt, nome, force=True, ignore_permissions=True)
	frappe.db.commit()
