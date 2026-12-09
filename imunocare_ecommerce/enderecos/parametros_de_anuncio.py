from urllib.parse import parse_qsl, urlencode

_FIXOS = ("gclid", "gbraid", "wbraid")


def _de_anuncio(chave):
	return chave in _FIXOS or chave.startswith("utm_")


def acrescentar_parametros_de_anuncio(response, request):
	# O redirect nativo descarta a query; sem gclid/utm o anúncio perde a atribuição.
	if request.method != "GET" or request.path.startswith("/api/"):
		return
	if response.status_code not in (301, 302):
		return
	destino = response.headers.get("Location") or ""
	if not destino.startswith("/") or destino.startswith("//") or "?" in destino:
		return
	qs = request.query_string
	qs = qs.decode("utf-8", "replace") if isinstance(qs, bytes) else (qs or "")
	manter = [(k, v) for k, v in parse_qsl(qs, keep_blank_values=True) if _de_anuncio(k)]
	if manter:
		response.headers["Location"] = f"{destino}?{urlencode(manter)}"
