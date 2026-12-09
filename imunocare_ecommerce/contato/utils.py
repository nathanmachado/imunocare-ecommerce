"""Contato público da clínica: lugar único (Settings) lido pelo rodapé, /contato e flutuantes."""

import re
from urllib.parse import quote

import frappe

DT = "Imunocare Ecommerce Settings"


def _fmt_telefone(numero: str) -> str:
	d = re.sub(r"\D", "", numero)
	# 55 + DDD + 8/9 dígitos; fora disso devolve como cadastrado
	if d.startswith("55") and len(d) in (12, 13):
		ddd, resto = d[2:4], d[4:]
		return f"+55 ({ddd}) {resto[:-4]}-{resto[-4:]}"
	return numero


def contato_loja() -> dict:
	"""Campo vazio -> chave ausente, para o bloco sumir no template."""
	s = frappe.get_cached_doc(DT)
	out = {}
	wa = re.sub(r"\D", "", s.whatsapp_numero or "")
	if wa:
		link = f"https://wa.me/{wa}"
		msg = (s.whatsapp_mensagem_inicial or "").strip()
		if msg:
			link += f"?text={quote(msg, safe='')}"
		out["whatsapp_link"] = link
	tel = (s.telefone_numero or "").strip()
	if re.sub(r"\D", "", tel):
		out["telefone_link"] = "tel:+" + re.sub(r"\D", "", tel)
		out["telefone_exibicao"] = _fmt_telefone(tel)
	if (s.endereco_clinica or "").strip():
		out["endereco"] = s.endereco_clinica.strip()
	if (s.horario_atendimento or "").strip():
		out["horario"] = s.horario_atendimento.strip()
	return out
