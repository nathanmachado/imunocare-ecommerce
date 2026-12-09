"""Valor da reserva no retorno de ``criar_agendamento`` (evento de conversão): fatura > preço da loja > ausente.

Os dois caminhos de visitante só repassam o retorno de ``criar_agendamento``; testados para não regredir.
"""

from __future__ import annotations

import secrets
from unittest.mock import patch

import frappe

from imunocare_ecommerce.agendamento import booking
from imunocare_ecommerce.conta import codigo as mod_codigo
from imunocare_ecommerce.conta import verificacao
from imunocare_ecommerce.tests.test_booking_receita import (
	_apagar_definitivamente,
	_BaseComItemAgendavel,
	_cpf_valido,
	_identidade_unica,
)

_PRECO = "imunocare_ecommerce.catalogo.preco_jinja._preco_da_lista"


def _pdata() -> dict:
	return {"dob": "1990-01-01", "cpf": _cpf_valido(), "sex": "Male", "mobile": "51999112233"}


class TestValorReserva(_BaseComItemAgendavel):
	def _agendar(self, dia: str, **extra) -> dict:
		frappe.set_user(self._novo_website_user("valor.reserva"))
		r = booking.criar_agendamento(
			appointment_date=dia,
			appointment_time="09:00:00",
			practitioner=self._practitioner.name,
			patient_data=_pdata(),
			**extra,
		)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", r["appointment"])
		paciente = frappe.db.get_value("Patient Appointment", r["appointment"], "patient")
		self.addCleanup(_apagar_definitivamente, "Patient", paciente)
		return r

	def test_com_fatura_vale_grand_total_e_ignora_preco_da_loja(self):
		fatura = {"sales_invoice": "SINV-X", "faturado": True, "payment_url": None}
		with (
			patch.object(booking, "_tentar_faturar_e_cobrar", return_value=fatura),
			patch("frappe.db.get_value", side_effect=_gv_fatura(77.5)),
			patch(_PRECO, return_value=999) as preco,
		):
			r = self._agendar("2030-07-31", item_code=self._item_code_livre)
		self.assertEqual(r["valor"], 77.5)
		preco.assert_not_called()

	def test_sem_fatura_com_preco_da_loja(self):
		with patch(_PRECO, return_value=180):
			r = self._agendar("2030-08-01", item_code=self._item_code_livre)
		self.assertEqual(r["valor"], 180.0)
		self.assertIsInstance(r["valor"], float)

	def test_sem_preco_nao_traz_valor(self):
		with patch(_PRECO, return_value=None):
			r = self._agendar("2030-08-02", item_code=self._item_code_livre)
		self.assertNotIn("valor", r)

	def test_sem_item_code_nao_traz_valor(self):
		with patch(_PRECO) as preco:
			r = self._agendar("2030-08-03", appointment_type=self._appointment_type.name)
		self.assertNotIn("valor", r)
		preco.assert_not_called()


def _gv_fatura(total):
	orig = frappe.db.get_value

	def f(doctype, *a, **k):
		return total if doctype == "Sales Invoice" else orig(doctype, *a, **k)

	return f


class TestValorNosCaminhosDeVisitante(_BaseComItemAgendavel):
	def _dados(self, prefixo: str) -> dict:
		email, celular = _identidade_unica(prefixo)
		return {
			"nome": "Visitante Valor",
			"email": email,
			"celular": celular,
			"cpf": _cpf_valido(),
			"dob": "1990-05-10",
			"sexo": "Female",
			"canal_verificado": "email",
			"destino_verificado": email,
		}

	def test_confirmar_codigo_e_agendar_devolve_valor(self):
		sid = secrets.token_urlsafe(32)
		codigo_valor = mod_codigo.emitir(sid, self._dados("visitante.valor"))
		frappe.set_user("Guest")
		with patch(_PRECO, return_value=210):
			r = verificacao.confirmar_codigo_e_agendar(
				codigo=codigo_valor,
				appointment_date="2030-08-04",
				appointment_time="09:00:00",
				verificacao_id=sid,
				item_code=self._item_code_livre,
				practitioner=self._practitioner.name,
			)
		frappe.set_user(self._usuario_antes)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", r["appointment"])
		paciente = frappe.db.get_value("Patient Appointment", r["appointment"], "patient")
		self.addCleanup(_apagar_definitivamente, "Patient", paciente)
		self.addCleanup(_apagar_definitivamente, "User", r["usuario"])
		self.assertEqual(r["valor"], 210.0)

	def test_confirmar_codigo_e_vincular_logado_devolve_valor(self):
		cpf = _cpf_valido()
		email_o, cel_o = _identidade_unica("orfao.valor")
		orfao = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Orfao",
				"last_name": "Valor",
				"sex": "Male",
				"dob": "1985-01-01",
				"cpf": cpf,
				"mobile": cel_o,
				"email": email_o,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "Patient", orfao.name)
		frappe.set_user(self._novo_website_user("logado.valor"))
		dados = self._dados("logado.valor.dados")
		dados["cpf"] = cpf
		sid = secrets.token_urlsafe(32)
		codigo_valor = mod_codigo.emitir(sid, dados)
		with patch(_PRECO, return_value=210):
			r = verificacao.confirmar_codigo_e_vincular_logado(
				codigo=codigo_valor,
				appointment_date="2030-08-05",
				appointment_time="09:00:00",
				verificacao_id=sid,
				item_code=self._item_code_livre,
				practitioner=self._practitioner.name,
			)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", r["appointment"])
		self.assertEqual(r["valor"], 210.0)
