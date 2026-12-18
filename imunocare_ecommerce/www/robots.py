import re

import frappe
from frappe.utils import get_url

base_template_path = "www/robots.txt"


def get_context(context):
	robots_txt = (
		frappe.db.get_single_value("Website Settings", "robots_txt")
		or (frappe.local.conf.robots_txt and frappe.read_file(frappe.local.conf.robots_txt))
		or ""
	)
	# Linha montada no pedido: o domínio sai do host, não de valor gravado.
	if not re.search(r"^\s*sitemap:", robots_txt, re.I | re.M):
		robots_txt = f"{robots_txt.rstrip()}\nSitemap: {get_url('/sitemap.xml')}".lstrip()
	return {"robots_txt": robots_txt}
