"""Mapa de endereços antigos de produto → item_code (loja-pronta-para-o-dominio 3.1)."""

import frappe

# Aprovado pelo dono em 2026-12-08; cada slug vale para /product/ e /produto/.
SLUGS_DE_PRODUTO = {
	"hpv-nona": "APL-HPV9",
	"combo3-hpv": "PLANO-HPV9-TRES-DOSES",
	"combo2-hpv": "PLANO-HPV9-TRES-DOSES",
	"herpeszoster": "APL-SHING",
	"combo-herpes-zoster-2-doses": "PLANO-HERPES-ZOSTER",
	"dengue": "APL-DENGUE",
	"varicela": "APL-VARICELA",
	"rotaviruspenta": "APL-ROTA-PEN",
	"hepatiteainf": "APL-HPA-INF",
	"hepatiteaadulto": "APL-HPA-AD",
	"dtpa": "APL-DTPA",
	"tetravalente-vip": "APL-DTPA-IPV",
	"pentavalente-dtpw-hb-hip": "APL-PENTA",
	"hexavalente": "APL-HEXA",
	"febreamarela": "APL-FEB.AMA",
	"gripe-tetra": "APL-GRIPE",
	"meningo": "APL-ACWY",
	"meningob": "APL-MENGB",
	"triplice-viral-scr": "APL-TRIP-VIRAL",
	"pneumococica-15v": "APL-PNEUM15",
	"pneumo20v": "APL-PNEUM20",
	"pneumococica-23-valente": "APL-PNEUM23",
	"vsr-gestantes": "APL-ABRYSVO",
	"nirsevimabe": "APL-BEY-05ML",
	"antirhd": "APL-ROPHY",
	"linha-baby": "APL-BRINCO-INFANTIL",
	"linha-adulto": "APL-BRINCO-ADULTO",
	"vitaminab1": "APL-TIAMINA-B1-10",
	"vitamina-b2": "APL-VIT-B2",
	"vitamina-b3": "APL-VIT-B3",
	"vitamina-b5": "APL-VIT-B5",
	"vitamina-b6": "APL-VIT-B6",
	"vitamina-b12-metilcobalamina-025-copy": "APL-METILCOB-B12-025",
	"vitamina-b12": "APL-METILCOB-B12-025",
	"vitamina-c-acido-ascorbico-222": "APL-VIT-C-22",
	"vitamina-d3": "APL-VIT-D-0.25",
	"vitamina-d3-15": "APL-VIT-D-1.5",
	"vitamina-d3-k2-e-k7-0175": "APL-VIT-DK2-100",
	"vitamina-dk2-163": "APL-VIT-DK2",
	"complexo-b-com-b12": "APL-COMPLEX.B.B12",
	"complexobb12": "APL-COMPLEX.B.B1",
	"colina25": "APL-COLINA-25",
	"coq10": "APL-COENZIMA-Q10",
	"resveratrol-bioencapsulado": "APL-RESVE-1.5",
	"fertilidade-feminina": "APL-PROT-PRECONCEPCAO",
	"fibromialgia": "APL-PROT-BEM-ESTAR-MUSC",
}

# URLs finais de anúncio sem prefixo.
URLS_AVULSAS = {"hpv": "APL-HPV9"}

PREFIXOS = ("product", "produto")


def urls_antigas():
	"""URL antiga (sem barras nas pontas) → item_code."""
	urls = {f"{p}/{slug}": code for slug, code in SLUGS_DE_PRODUTO.items() for p in PREFIXOS}
	urls.update(URLS_AVULSAS)
	return urls


def resolver_destinos(urls=None):
	"""Devolve ({url antiga: "/rota"}, [item_code sem Website Item]); rota vale publicado ou não."""
	urls = urls_antigas() if urls is None else urls
	rotas, ausentes = {}, set()
	for code in set(urls.values()):
		rota = frappe.db.get_value("Website Item", {"item_code": code}, "route", order_by="creation asc")
		if rota:
			rotas[code] = "/" + rota.strip("/")
		else:
			ausentes.add(code)
	destinos = {u: rotas[c] for u, c in urls.items() if c in rotas}
	return destinos, sorted(ausentes)
