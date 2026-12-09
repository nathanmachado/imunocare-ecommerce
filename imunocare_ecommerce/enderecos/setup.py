"""loja-pronta-para-o-dominio 2.2: regrava rotas sujas de produto e categoria (idempotente)."""

import re

import frappe

from imunocare_ecommerce.enderecos.rotas import slug_unico

_LOG_TITLE = "Setup rotas limpas"
_SEGMENTO_LIMPO = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def _produto_sujo(rota):
	# o webshop gera "<rota do grupo>/<slug>-<5 aleatórios>"; rota limpa é um segmento só
	return "/" in rota or not _SEGMENTO_LIMPO.match(rota)


def _categoria_suja(rota):
	return not all(_SEGMENTO_LIMPO.match(seg) for seg in rota.split("/"))


def _categorias_por_arvore():
	return frappe.get_all(
		"Item Group", filters={"route": ["not in", ["", None]]},
		fields=["name", "item_group_name", "parent_item_group", "route"], order_by="lft asc",
	)


def _produtos():
	return frappe.get_all(
		"Website Item", filters={"route": ["not in", ["", None]]},
		fields=["name", "web_item_name", "item_name", "route"], order_by="creation asc, name asc",
	)


def _gravar(doctype, name, rota):
	frappe.db.set_value(doctype, name, "route", rota, update_modified=False)


def _reapontar_redirects(mudancas):
	ws = frappe.get_single("Website Settings")
	alterou = False
	for r in ws.route_redirects:
		alvo = (r.target or "").strip("/")
		if alvo in mudancas:
			r.target = ("/" if r.target.startswith("/") else "") + mudancas[alvo]
			alterou = True
	if alterou:
		ws.save(ignore_permissions=True)


def setup_rotas(dry_run=False):
	"""Devolve {rota_antiga: rota_nova}. Sem 301 da rota antiga (a loja ainda não está no domínio)."""
	grupos, produtos = _categorias_por_arvore(), [p for p in _produtos() if _produto_sujo(p.route)]
	if not (grupos or produtos):
		return {}
	ponto = "setup_rotas"
	frappe.db.savepoint(ponto)
	mudancas = {}
	try:
		# libera só as sujas antes: duas que trocam de rota não geram "-2" à toa
		for g in grupos:
			if _categoria_suja(g.route):
				_gravar("Item Group", g.name, None)
		for p in produtos:
			_gravar("Website Item", p.name, None)
		for g in grupos:
			# mantém o prefixo que a categoria já usa (o do pai, se o pai mudou de rota)
			prefixo = g.route.rpartition("/")[0]
			novo_prefixo = mudancas.get(prefixo, prefixo)
			if not _categoria_suja(g.route) and novo_prefixo == prefixo:
				continue
			nova = slug_unico(g.item_group_name, "Item Group", g.name, prefixo=novo_prefixo or None)
			_gravar("Item Group", g.name, nova)
			if nova != g.route:
				mudancas[g.route] = nova
		for p in produtos:
			nova = slug_unico(p.web_item_name or p.item_name, "Website Item", p.name)
			_gravar("Website Item", p.name, nova)
			if nova != p.route:
				mudancas[p.route] = nova
		if mudancas:
			_reapontar_redirects(mudancas)
	except Exception:
		frappe.db.rollback(save_point=ponto)
		frappe.log_error(frappe.get_traceback(), _LOG_TITLE)
		return {}
	if dry_run:
		frappe.db.rollback(save_point=ponto)
	elif mudancas:
		from frappe.website.utils import clear_cache
		clear_cache()
	return mudancas


def setup_redirects():
	"""301 de cada URL antiga de anúncio para a rota atual do produto (idempotente)."""
	from frappe.website.utils import clear_cache

	from imunocare_ecommerce.enderecos.mapa import resolver_destinos, urls_antigas
	from imunocare_ecommerce.enderecos.redirects import garantir_redirect

	urls = urls_antigas()
	urls["contact"] = None  # rota fixa, sem item
	destinos, ausentes = resolver_destinos({u: c for u, c in urls.items() if c})
	destinos["contact"] = "/contato"
	for url, rota in destinos.items():
		garantir_redirect(url, rota)
	if ausentes:
		frappe.log_error(title="Setup redirects: item sem Website Item", message=", ".join(ausentes))
	clear_cache()
