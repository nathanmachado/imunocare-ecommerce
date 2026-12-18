from urllib.parse import quote

import frappe
from frappe.utils import get_url, nowdate

from imunocare_ecommerce.catalogo.jinja_utils import contagem_produtos_publicados

no_cache = 1
base_template_path = "www/sitemap.xml"


def get_context(context):
	"""Só o que o site oferece; sem cache para o produto despublicado sair no pedido seguinte."""
	hoje = nowdate()
	links = [("", hoje), ("contato", hoje), ("protocolo-de-emagrecimento", hoje)]
	for g in frappe.get_all("Item Group", filters={"show_in_website": 1, "route": ["!=", ""]}, fields=["name", "route"], order_by="name"):
		if contagem_produtos_publicados(g.name) > 0:
			links.append((g.route, hoje))
	for w in frappe.get_all("Website Item", filters={"published": 1, "route": ["!=", ""]}, fields=["route", "modified"], order_by="route"):
		links.append((w.route, f"{w.modified:%Y-%m-%d}"))
	return {"links": [{"loc": get_url(quote(f"/{r}".encode("utf-8"))), "lastmod": m} for r, m in links]}
