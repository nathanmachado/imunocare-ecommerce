"""Rotas limpas e fixas (loja-pronta-para-o-dominio D3): a rota é contrato público."""

import os
import re
import unicodedata

import frappe

from imunocare_ecommerce.enderecos.redirects import garantir_redirect  # noqa: F401 (reexport)


def _slug(texto):
	s = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
	return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _rotas_www():
	"""Rotas de páginas www/ de todos os apps instalados (arquivo ou pasta com index)."""
	rotas = set()
	for app in frappe.get_installed_apps():
		pasta = frappe.get_app_path(app, "www")
		if not os.path.isdir(pasta):
			continue
		for nome in os.listdir(pasta):
			caminho = os.path.join(pasta, nome)
			if os.path.isdir(caminho):
				if any(os.path.exists(os.path.join(caminho, f"index.{e}")) for e in ("html", "md", "py")):
					rotas.add(nome)
			else:
				stem, ext = os.path.splitext(nome)
				if ext in (".html", ".md", ".py"):
					rotas.add(stem.replace("_", "-"))
	return rotas


def _rota_ocupada(rota, doctype, name):
	if rota in _rotas_www():
		return True
	# Rota é única no site inteiro: qualquer doctype que publique caminho conta.
	for dt in ("Website Item", "Item Group", "Web Page"):
		filtros = {"route": rota}
		if dt == doctype and name:
			filtros["name"] = ["!=", name]
		if frappe.db.exists(dt, filtros):
			return True
	# redirects gravam o source escapado como regex (redirects.garantir_redirect)
	fontes = [rota, "/" + rota, re.escape(rota), "/" + re.escape(rota)]
	return bool(frappe.db.exists("Website Route Redirect", {"source": ["in", fontes]}))


def slug_unico(nome, doctype, name=None, prefixo=None):
	base = _slug(nome)
	if prefixo:
		base = f"{prefixo}/{base}"
	rota, n = base, 1
	while _rota_ocupada(rota, doctype, name):
		n += 1
		rota = f"{base}-{n}"
	return rota


def website_item_before_validate(doc, method=None):
	if not doc.route:
		doc.route = slug_unico(doc.web_item_name or doc.item_name, "Website Item", doc.name)


def rota_da_categoria(doc):
	"""Rota limpa da categoria: rota do pai + slug do nome (mesma árvore que o webshop monta)."""
	pai = frappe.db.get_value("Item Group", doc.parent_item_group, "route") if doc.parent_item_group else None
	return slug_unico(doc.item_group_name, "Item Group", doc.name, prefixo=pai or None)


def item_group_before_validate(doc, method=None):
	# rename zera route no setup; aqui a rota vazia volta como slug da categoria.
	if doc.route:
		return
	antiga = None if doc.is_new() else frappe.db.get_value("Item Group", doc.name, "route")
	doc.route = rota_da_categoria(doc)
	if antiga and antiga != doc.route:
		garantir_redirect(antiga, "/" + doc.route)
