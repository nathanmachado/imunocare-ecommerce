"""Agendamento de serviço/consulta pela loja -> Patient Appointment (Feature 55 / A1.3).

Reuso primeiro — o que este módulo NÃO reimplementa:

  - Disponibilidade de horário: ``healthcare...patient_appointment.get_availability_data``
    (mesma função usada pelo diálogo nativo do Desk). Nós só filtramos os
    slots livres a partir do ``slot_details`` que ela retorna (ver
    ``_slots_livres`` — versão simplificada da lógica de
    ``patient_appointment.js:get_slots`` para o storefront: sem grupos/
    videoconferência, só "livre x ocupado x passado").
  - Regras de status/duração/appointment_for do Patient Appointment: o
    próprio ``validate()`` do Healthcare (fetch_from de Appointment Type).
  - Cobrança: quando há item de cobrança/valor configurado no profissional
    ou no Appointment Type, reaproveitamos ``create_sales_invoice`` do
    próprio Healthcare (mesma função do botão "Invoice Appointment" do
    Desk) e então ``erpnext...make_payment_request`` com
    ``order_type="Shopping Cart"`` — o MESMO caminho que o webshop já usa
    para o carrinho (A3/pagamento/setup.py), porque o override
    ``webshop...override_doctype.payment_request.PaymentRequest.get_gateway_details``
    ignora o gateway explícito e usa sempre ``Webshop Settings.payment_gateway_account``
    quando ``order_type == "Shopping Cart"``. Não criamos nenhum código de
    gateway/checkout novo.
  - Paciente: se o usuário logado já tem um ``Patient`` (por ``user_id`` ou
    ``email``), reusa. Senão cria um Patient novo (padrão "PF sob demanda" já
    usado em ``imunocare_clinic_ext.recebimento_agendamento``), delegando a
    validação de campos obrigatórios ao próprio DocType (não replicamos a
    lista de campos obrigatórios do Patient, que é customizada pelo
    imunocare_clinic_ext e pode mudar).

Guardas: qualquer falta de configuração (Appointment Type ausente, sem
profissional, sem Practitioner Schedule, sem item de cobrança) resulta em
mensagem clara ao cliente — nunca em erro 500 "cru".
"""

from __future__ import annotations

import json
import re

import frappe
from frappe import _
from frappe.utils import flt, get_system_timezone, get_time, getdate, now_datetime

_LOG_TITLE = "imunocare_ecommerce.agendamento.booking"


class ColisaoCPFOrfao(Exception):
	"""Levantada quando o CPF digitado por um usuário LOGADO já pertence a um
	``Patient`` ÓRFÃO (``user_id`` vazio) — Tarefa B do spec
	2026-09-03-cadastro-paciente-portal-e-colisao-cpf.md.

	Causa raiz que esta exceção substitui: ``Patient.insert()``/``save()``
	batendo na trava ``unique`` do campo ``cpf`` e deixando
	``frappe.exceptions.UniqueValidationError`` (subclasse de
	``ValidationError`` — ver ``_completar_paciente_existente``, que só tratava
	``MandatoryError`` explicitamente e deixava o resto vazar) chegar cru ao
	cliente. Em vez de inserir/gravar um CPF que já é de outro registro, o
	fluxo levanta isto e ``criar_agendamento`` converte para um retorno
	estruturado (``{"precisa_verificacao": True, ...}``) que o storefront usa
	para pedir prova de posse via OTP (reuso de
	``imunocare_ecommerce.conta.verificacao`` — ver
	``confirmar_codigo_e_vincular_logado``) ANTES de vincular o Patient à
	conta logada. Nunca é levantada quando o Patient já pertence a OUTRA
	conta — esse caso é uma recusa definitiva (``frappe.throw``), nunca uma
	oferta de verificação (trava anti-takeover, mesmo princípio do CRÍTICO 1
	de ``conta.verificacao``)."""

	def __init__(self, patient: str, cpf: str):
		self.patient = patient
		self.cpf = cpf
		super().__init__(patient)


def _patient_com_mesmo_cpf(cpf: str, excluir: str | None = None) -> str | None:
	"""Nome do ``Patient`` dono deste CPF (dígitos), exceto ``excluir`` (o
	próprio registro, quando o chamador já sabe qual é) — ``None`` se ninguém
	mais tiver esse CPF. Não faz nenhuma suposição sobre formatação (quem
	chama já normalizou para dígitos)."""
	if not cpf:
		return None
	nome = frappe.db.get_value("Patient", {"cpf": cpf}, "name")
	if nome and nome != excluir:
		return nome
	return None


def _checar_colisao_cpf(cpf: str, user: str, excluir: str | None = None) -> None:
	"""Nunca deixa um CPF colidido chegar a ``insert()``/``save()`` (que
	bateria na trava ``unique`` e vazaria ``UniqueValidationError`` cru — a
	causa raiz do spec 2026-09-03).

	- CPF livre (ninguém mais tem): não faz nada, segue normalmente.
	- CPF de um ``Patient`` de OUTRA conta (``user_id`` de terceiro): recusa
	  DE VEZ (``frappe.throw``) — nunca um takeover, com ou sem código (mesma
	  trava CRÍTICO 1 de ``conta.verificacao``: quem digita o CPF de outra
	  pessoa não prova posse nenhuma do contato daquele cadastro).
	- CPF de um ``Patient`` ÓRFÃO (``user_id`` vazio): levanta
	  ``ColisaoCPFOrfao`` — o chamador (``criar_agendamento``) converte isso
	  num pedido de verificação por OTP em vez de inserir/gravar."""
	outro = _patient_com_mesmo_cpf(cpf, excluir=excluir)
	if not outro:
		return
	dono_atual = frappe.db.get_value("Patient", outro, "user_id")
	if dono_atual and dono_atual != user:
		frappe.throw(
			_(
				"Este CPF já está cadastrado em outra conta. Fale com a clínica "
				"para regularizar seu acesso."
			),
			title=_("CPF já cadastrado"),
		)
	raise ColisaoCPFOrfao(outro, cpf)


def _boot_datas() -> dict:
	"""Fuso/formato de data-hora que o controle ``Date`` do Desk (``frappe.ui.Dialog``
	com ``fieldtype: "Date"``) precisa para montar sem quebrar.

	Bug real (bench e produção, visitante e logado): nosso diálogo de
	agendamento é montado numa página da LOJA (storefront), não no Desk. Lá
	``frappe.boot`` existe (o site injeta), mas ``frappe.boot.time_zone`` e
	``frappe.boot.sysdefaults``/``frappe.sys_defaults`` vêm ausentes —
	``frappe.sys_defaults`` só é preenchido a partir de ``frappe.boot.sysdefaults``
	no bootstrap do Desk (``frappe/public/js/frappe/desk.js:321``). O controle
	Date (``frappe/public/js/frappe/form/controls/date.js:make_picker`` →
	``get_now_date`` → ``frappe.datetime.now_date`` → ``_date``,
	``frappe/public/js/frappe/utils/datetime.js:237``) lê
	``frappe.boot.time_zone?.system || frappe.sys_defaults.time_zone`` — com os
	dois ausentes, estoura ``Cannot read properties of undefined (reading
	'time_zone')`` e o diálogo nunca abre. Por isso devolvemos aqui o que o JS
	da loja (``imun_garantir_boot_datas``, agendamento.js) usa para PREENCHER
	(nunca sobrescrever) o boot antes de montar qualquer diálogo com campo Date.

	Mesmo formato que ``frappe.website.utils.get_boot_data`` já usa para
	``time_zone`` (system/user) — não inventamos um shape novo."""
	time_zone_usuario = None
	if frappe.session.user != "Guest":
		time_zone_usuario = frappe.db.get_value("User", frappe.session.user, "time_zone")

	sistema = get_system_timezone()
	return {
		"time_zone": {"system": sistema, "user": time_zone_usuario or sistema},
		"date_format": frappe.get_system_settings("date_format") or "yyyy-mm-dd",
		"time_format": frappe.get_system_settings("time_format") or "HH:mm:ss",
	}


# ---------------------------------------------------------------------------
# Resolução do item agendável
# ---------------------------------------------------------------------------


def _website_item(item_code: str) -> "frappe._dict | None":
	"""Website Item pelo item_code ou pelo próprio nome do Website Item.

	Item que é apresentação configurada de uma página única resolve pela página (que carrega
	tipo de agendamento e profissional) e mantém o item escolhido, que decide a receita."""
	from imunocare_ecommerce.catalogo.apresentacoes import pagina_da_apresentacao

	fields = ["name", "item_code", "published", "web_item_name", "imun_appointment_type", "imun_practitioner"]
	pagina = pagina_da_apresentacao(item_code)
	if pagina:
		wi = frappe.db.get_value("Website Item", pagina, fields, as_dict=True)
		if wi:
			wi.item_code = item_code
			return wi
	wi = frappe.db.get_value("Website Item", {"item_code": item_code}, fields, as_dict=True)
	if not wi:
		wi = frappe.db.get_value("Website Item", item_code, fields, as_dict=True)
	return wi


def _item_agendavel(item_code: str) -> tuple["frappe._dict", str]:
	"""Retorna (website_item, appointment_type) ou lança erro claro."""
	wi = _website_item(item_code)
	if not wi or not wi.published:
		frappe.throw(_("Item não encontrado ou não publicado na loja."))
	if not wi.imun_appointment_type:
		frappe.throw(
			_("Este item ainda não está configurado para agendamento online. Fale com a clínica.")
		)
	if not frappe.db.exists("Appointment Type", wi.imun_appointment_type):
		frappe.throw(
			_("O Tipo de Agendamento configurado ({0}) não existe mais.").format(wi.imun_appointment_type)
		)
	allow_booking_for = frappe.db.get_value(
		"Appointment Type", wi.imun_appointment_type, "allow_booking_for"
	)
	if allow_booking_for and allow_booking_for != "Practitioner":
		frappe.throw(
			_("Este serviço não é agendado por profissional; contate a clínica para agendar.")
		)
	from imunocare_ecommerce.catalogo.disponibilidade import disponivel

	if not disponivel(wi.item_code):
		frappe.throw(_("Este produto está sem estoque no momento."))
	return wi, wi.imun_appointment_type


def _tipo_agendavel_direto(appointment_type: str) -> tuple["frappe._dict", str]:
	"""Mesma validação de ``_item_agendavel``, mas para agendamento SEM
	Website Item (F9 — landing "Protocolo de Emagrecimento": "Fora do
	catálogo de produtos, sem Website Item de medicamento"). Usada quando o
	agendamento vem de ``Imunocare Ecommerce Settings.<...>_appointment_type``
	em vez do campo ``imun_appointment_type`` de um Website Item."""
	if not frappe.db.exists("Appointment Type", appointment_type):
		frappe.throw(_("O Tipo de Agendamento configurado ({0}) não existe mais.").format(appointment_type))
	# tipo de produto publicado só agenda pelo produto (estoque e profissional do produto)
	if frappe.db.exists("Website Item", {"imun_appointment_type": appointment_type, "published": 1}):
		frappe.throw(_("Escolha o produto na loja para agendar."))
	allow_booking_for = frappe.db.get_value("Appointment Type", appointment_type, "allow_booking_for")
	if allow_booking_for and allow_booking_for != "Practitioner":
		frappe.throw(_("Este serviço não é agendado por profissional; contate a clínica para agendar."))
	# _dict "vazio" no formato esperado por _resolver_practitioner — sem
	# profissional padrão fixo (a landing pode ter 1 ou nenhum configurado).
	return frappe._dict({"imun_practitioner": None}), appointment_type


def _resolver_agendavel(item_code: str | None, appointment_type: str | None) -> tuple["frappe._dict", str]:
	"""Ponto único de resolução (item da loja OU tipo direto — F9). Reusado
	por ``get_horarios``/``info_agendamento``/``criar_agendamento`` para não
	duplicar a lógica de validação em cada endpoint."""
	if appointment_type:
		return _tipo_agendavel_direto(appointment_type)
	if item_code:
		return _item_agendavel(item_code)
	frappe.throw(_("Informe o item ou o tipo de agendamento."))


def _resolver_practitioner(wi: "frappe._dict", informado: str | None = None) -> str:
	if wi.imun_practitioner:
		if informado and informado != wi.imun_practitioner:
			frappe.throw(_("Profissional inválido para este serviço."))
		return wi.imun_practitioner

	# Médico parceiro (Healthcare Practitioner com practitioner_type="External",
	# change pontuacao-medico-parceiro/D2) nunca vira profissional da loja "por
	# acaso": as escolhas automáticas abaixo filtram ``!= "External"``. O
	# ``ifnull(practitioner_type,'') != 'External'`` automático (que faz um
	# profissional antigo com o Select vazio/NULL continuar elegível — pegadinha
	# "filtro '' pega NULL") só existe no ``DatabaseQuery`` por trás de
	# ``frappe.get_all``/``get_list`` — ``frappe.db.exists``/``get_value`` usam
	# o query builder (``frappe.qb``), que NÃO envolve o filtro em ``ifnull`` e
	# recusaria erroneamente o NULL. Por isso usamos ``get_all`` nos dois
	# ramos (mesma consulta, só limitando por ``name``), nunca ``db.exists``
	# aqui.
	if informado:
		if not frappe.get_all(
			"Healthcare Practitioner",
			filters={"name": informado, "status": "Active", "practitioner_type": ["!=", "External"]},
			limit=1,
		):
			frappe.throw(_("Profissional indisponível."))
		return informado

	ativos = frappe.get_all(
		"Healthcare Practitioner",
		filters={"status": "Active", "practitioner_type": ["!=", "External"]},
		pluck="name",
	)
	if len(ativos) == 1:
		return ativos[0]
	frappe.throw(
		_("Não foi possível determinar automaticamente o profissional deste serviço. Fale com a clínica.")
	)


# ---------------------------------------------------------------------------
# Venda sob receita (change ``venda-sob-receita``, task 4.1) — confirmação de
# posse da receita ao agendar. Fonte única: ``Item.imun_exige_receita``
# (custom field criado por ``imunocare_clinic_ext``). ``imunocare_ecommerce``
# NÃO está em ``required_apps`` de ``imunocare_clinic_ext`` (ver
# ``hooks.py``) — mesmo padrão de import defensivo já usado neste app
# (``imunocare_clinic_ext.patient_hooks.is_valid_cpf``), aqui aplicado à
# leitura de metadado em vez de import: ``frappe.get_meta("Item").has_field``
# garante ``False`` (nenhuma exigência) em vez de erro quando o campo ainda
# não existe (clinic_ext não instalado/migrado neste site).
# ---------------------------------------------------------------------------


def _item_exige_receita(item_code: str | None) -> bool:
	"""``True`` só quando o Item de serviço resolvido está marcado
	``imun_exige_receita=1``. Sem ``item_code`` (ex.: F9 — agendamento por
	``appointment_type`` direto, sem Website Item/Item nenhum envolvido),
	``False`` — não há o que exigir."""
	if not item_code:
		return False
	if not frappe.get_meta("Item").has_field("imun_exige_receita"):
		return False
	return bool(frappe.get_cached_value("Item", item_code, "imun_exige_receita"))


# ---------------------------------------------------------------------------
# Disponibilidade de horários (thin wrapper sobre o nativo)
# ---------------------------------------------------------------------------


def _slots_livres(slot_details: list[dict], data, duracao: int) -> list[dict]:
	"""Discretiza os ``avail_slot`` (janelas) em horários de ``duracao`` minutos,
	removendo os que colidem com agendamentos existentes ou já passaram (se a
	data for hoje). Versão simplificada de ``patient_appointment.js:get_slots``
	(sem capacidade de grupo / opção de videoconferência — fora do escopo da
	loja online nesta 1ª versão).
	"""
	livres: list[dict] = []
	agora = now_datetime()
	e_hoje = agora.date() == data
	minutos_agora = agora.hour * 60 + agora.minute

	for info in slot_details:
		ocupados = []
		for ap in info.get("appointments") or []:
			t = get_time(ap.get("appointment_time"))
			inicio = t.hour * 60 + t.minute
			fim = inicio + int(ap.get("duration") or duracao or 0)
			ocupados.append((inicio, fim))

		for slot in info.get("avail_slot") or []:
			t_ini = get_time(slot.get("from_time"))
			t_fim = get_time(slot.get("to_time"))
			ini = t_ini.hour * 60 + t_ini.minute
			fim = t_fim.hour * 60 + t_fim.minute
			cursor = ini
			while cursor + duracao <= fim:
				fim_slot = cursor + duracao
				colide = any(cursor < fo and fim_slot > fi for (fi, fo) in ocupados)
				passado = e_hoje and cursor <= minutos_agora
				if not colide and not passado:
					livres.append(
						{
							"hora": f"{cursor // 60:02d}:{cursor % 60:02d}:00",
							"service_unit": info.get("service_unit"),
						}
					)
				cursor += duracao
	return livres


@frappe.whitelist(allow_guest=True)
def get_horarios(
	data: str,
	item_code: str | None = None,
	practitioner: str | None = None,
	appointment_type: str | None = None,
) -> dict:
	"""Horários livres de um item agendável (ou de um ``appointment_type``
	direto — F9) em uma data. Nunca lança 500 — falhas de configuração viram
	``{"horarios": [], "aviso": "..."}``."""
	wi, appointment_type = _resolver_agendavel(item_code, appointment_type)
	prof = _resolver_practitioner(wi, practitioner)
	duracao = frappe.db.get_value("Appointment Type", appointment_type, "default_duration") or 30

	try:
		from healthcare.healthcare.doctype.patient_appointment.patient_appointment import (
			get_availability_data,
		)

		resultado = get_availability_data(
			data, prof, json.dumps({"doctype": "Patient Appointment"})
		)
	except frappe.exceptions.ValidationError as e:
		return {"practitioner": prof, "duracao": duracao, "horarios": [], "aviso": str(e)}
	except Exception:
		frappe.log_error(frappe.get_traceback(), _LOG_TITLE)
		return {
			"practitioner": prof,
			"duracao": duracao,
			"horarios": [],
			"aviso": _("Não foi possível consultar horários agora. Tente novamente mais tarde."),
		}

	livres = _slots_livres(resultado.get("slot_details") or [], getdate(data), int(duracao))
	return {"practitioner": prof, "duracao": duracao, "horarios": livres}


@frappe.whitelist(allow_guest=True)
def info_agendamento(item_code: str) -> dict:
	"""Info leve para o storefront decidir se mostra o botão "Agendar"."""
	wi = _website_item(item_code)
	if not wi or not wi.published or not wi.imun_appointment_type:
		return {"agendavel": False}
	try:
		_wi, appointment_type = _item_agendavel(item_code)
		practitioner = _resolver_practitioner(wi)
	except frappe.exceptions.ValidationError:
		from imunocare_ecommerce.catalogo.disponibilidade import disponivel

		return {"agendavel": False, **({} if disponivel(wi.item_code) else {"sem_estoque": True})}

	resultado = {
		"agendavel": True,
		"appointment_type": appointment_type,
		"practitioner": practitioner,
		"logged_in": frappe.session.user != "Guest",
		# Change venda-sob-receita, task 4.1: o modal decide se mostra o aviso
		# + a caixa de confirmação a partir deste sinal (D7).
		"exige_receita": _item_exige_receita(wi.item_code),
	}
	resultado.update(_boot_datas())
	# Item B do spec 2026-09-02-loja-mitigacao-fluxos.md: {} para Guest (o
	# passo de identificação do visitante já coleta tudo); para logado,
	# {tem_patient, campos_faltantes} — agendamento.js só pede os campos que
	# realmente faltam, e só quando faltam.
	resultado["cadastro_paciente"] = _status_cadastro_paciente_logado()
	return resultado


@frappe.whitelist(allow_guest=True)
def info_agendamento_tipo(appointment_type: str) -> dict:
	"""Equivalente a ``info_agendamento``, mas para agendamento SEM Website
	Item (F9 — landing "Protocolo de Emagrecimento"). O chamador passa o
	``appointment_type`` diretamente (ex.: vindo de
	``Imunocare Ecommerce Settings``)."""
	if not appointment_type or not frappe.db.exists("Appointment Type", appointment_type):
		return {"agendavel": False}
	try:
		wi, appointment_type = _tipo_agendavel_direto(appointment_type)
		practitioner = _resolver_practitioner(wi)
	except frappe.exceptions.ValidationError:
		return {"agendavel": False}

	resultado = {
		"agendavel": True,
		"appointment_type": appointment_type,
		"practitioner": practitioner,
		"logged_in": frappe.session.user != "Guest",
	}
	resultado.update(_boot_datas())
	# Item B do spec 2026-09-02-loja-mitigacao-fluxos.md: {} para Guest (o
	# passo de identificação do visitante já coleta tudo); para logado,
	# {tem_patient, campos_faltantes} — agendamento.js só pede os campos que
	# realmente faltam, e só quando faltam.
	resultado["cadastro_paciente"] = _status_cadastro_paciente_logado()
	return resultado


# ---------------------------------------------------------------------------
# Paciente — "PF sob demanda" (mesmo padrão do imunocare_clinic_ext)
# ---------------------------------------------------------------------------


def _reqd_fields_patient() -> list[str]:
	"""Campos obrigatórios do Patient, lidos DINAMICAMENTE do meta (nunca uma
	lista fixa hardcoded) — o Healthcare core + os custom fields do
	imunocare_clinic_ext (cpf, pais_nascimento) podem mudar sem este módulo
	saber. Base do item B do spec 2026-09-02-loja-mitigacao-fluxos.md:
	"descubra dinamicamente os reqd do Patient que _resolver_paciente não
	consegue preencher a partir do User"."""
	return [f.fieldname for f in frappe.get_meta("Patient").fields if f.reqd]


def _rotulos_amigaveis_campos_paciente(campos: list[str]) -> list[str]:
	"""Rótulos amigáveis (label do próprio DocType, nunca o nome técnico do
	fieldname) para uma lista de campos faltantes — usado tanto na mensagem
	de erro (nunca mais o ``MandatoryError`` cru, que vaza o nome interno do
	doc, ex. "[Patient, Nathan Jorge Machado - 1]: dob, cpf") quanto,
	potencialmente, por quem consome ``info_agendamento`` no client. first_name
	e last_name viram um único "Nome completo" (é assim que o cliente pensa
	no próprio nome, não em "nome" x "sobrenome")."""
	meta = frappe.get_meta("Patient")
	rotulos: list[str] = []
	if "first_name" in campos or "last_name" in campos:
		rotulos.append(_("Nome completo"))
	for campo in campos:
		if campo in ("first_name", "last_name"):
			continue
		rotulos.append(_(meta.get_label(campo)) if meta.has_field(campo) else campo)
	return rotulos


def _montar_patient_doc(dados: "frappe._dict", usr) -> "frappe.model.document.Document":
	"""Monta (SEM inserir) o Patient "PF sob demanda" a partir do usuário
	logado + ``patient_data`` complementar. Fatorado de ``_resolver_paciente``
	(que só insere) para ser reusado por ``_campos_faltantes_paciente_novo``
	— checagem ANTES de tentar inserir, para nunca deixar vazar
	``frappe.MandatoryError`` cru (item B do spec
	2026-09-02-loja-mitigacao-fluxos.md)."""
	partes_nome = (dados.get("nome_completo") or usr.full_name or "").split()

	p = frappe.new_doc("Patient")
	p.first_name = dados.get("first_name") or (partes_nome[0] if partes_nome else usr.first_name)
	p.last_name = dados.get("last_name") or (partes_nome[-1] if len(partes_nome) > 1 else usr.last_name or "")
	if len(partes_nome) > 2:
		p.middle_name = dados.get("middle_name") or " ".join(partes_nome[1:-1])
	elif dados.get("middle_name"):
		p.middle_name = dados.get("middle_name")
	p.email = dados.get("email") or usr.email or usr.name
	p.mobile = dados.get("mobile") or usr.get("mobile_no")
	sexo = dados.get("sex") or usr.get("gender")
	if sexo:
		p.sex = sexo
	if dados.get("dob"):
		p.dob = getdate(dados.get("dob"))
	# Campos customizados do imunocare_clinic_ext (cpf/país/cidade de nascimento):
	# só setamos se o DocType os tiver (não assumimos a lista de reqd, que pode mudar).
	meta = frappe.get_meta("Patient")
	for campo in ("cpf", "pais_nascimento", "cidade_nascimento"):
		if dados.get(campo) and meta.has_field(campo):
			p.set(campo, dados.get(campo))
	p.user_id = usr.name
	p.invite_user = 0
	return p


def _campos_faltantes_paciente_novo(patient_data: dict | str | None = None) -> list[str]:
	"""``[]`` quando o usuário logado ATUAL já tem, entre ``User`` +
	``patient_data`` informado, tudo que o Patient exige — ou a lista de
	fieldnames que ainda faltariam se criássemos agora. Nunca insere nada."""
	if isinstance(patient_data, str):
		patient_data = json.loads(patient_data) if patient_data else {}
	dados = frappe._dict(patient_data or {})
	usr = frappe.get_doc("User", frappe.session.user)
	p = _montar_patient_doc(dados, usr)
	return [f for f in _reqd_fields_patient() if not p.get(f)]


def _campos_faltantes_paciente_existente(patient_name: str) -> list[str]:
	reqd = _reqd_fields_patient()
	valores = frappe.db.get_value("Patient", patient_name, reqd, as_dict=True) or {}
	return [f for f in reqd if not valores.get(f)]


def _completar_paciente_existente(patient_name: str, patient_data: dict | str | None) -> None:
	"""Preenche no Patient EXISTENTE só os campos reqd que ainda estiverem
	VAZIOS, a partir de ``patient_data`` — nunca sobrescreve o que já está
	preenchido.

	Fix da revisão 2026-09-03 (regra fechada pela metade, de novo):
	``_resolver_paciente`` retornava cedo no ramo "Patient já existe" e
	DESCARTAVA ``patient_data`` por completo — ``_status_cadastro_paciente_logado``
	já pedia dob/cpf no diálogo para um Patient existente incompleto (ver
	``_campos_faltantes_paciente_existente``), o cliente preenchia, nada era
	salvo, e TODO agendamento seguinte pedia os mesmos campos de novo.

	Usa ``get_doc`` + ``save`` (nunca ``db.set_value`` cru) para as validações
	do ``imunocare_clinic_ext`` (formato de CPF etc. — ``patient_hooks.py``)
	rodarem normalmente; essas validações já são amigáveis (``frappe.throw``
	com mensagem em pt-BR, ex. "CPF inválido: {0}"), então deixamos propagar
	sem embrulhar de novo."""
	if not patient_data:
		return
	if isinstance(patient_data, str):
		patient_data = json.loads(patient_data) if patient_data else {}
	dados = frappe._dict(patient_data or {})
	if not dados:
		return

	doc = frappe.get_doc("Patient", patient_name)
	mudou = False

	if not doc.get("first_name"):
		partes_nome = (dados.get("nome_completo") or "").split()
		primeiro = dados.get("first_name") or (partes_nome[0] if partes_nome else None)
		if primeiro:
			doc.first_name = primeiro
			if not doc.get("last_name"):
				ultimo = dados.get("last_name") or (partes_nome[-1] if len(partes_nome) > 1 else None)
				if ultimo:
					doc.last_name = ultimo
			if not doc.get("middle_name") and len(partes_nome) > 2:
				doc.middle_name = " ".join(partes_nome[1:-1])
			mudou = True
	elif not doc.get("last_name") and dados.get("last_name"):
		doc.last_name = dados.get("last_name")
		mudou = True

	meta = frappe.get_meta("Patient")
	for campo in _reqd_fields_patient():
		if campo in ("first_name", "last_name"):
			continue
		if doc.get(campo):
			# NUNCA sobrescreve o que já está preenchido.
			continue
		valor = dados.get(campo)
		if not valor:
			continue
		if campo == "dob":
			valor = getdate(valor)
		if meta.has_field(campo):
			doc.set(campo, valor)
			mudou = True

	if not mudou:
		return

	# Descoberta da revisão 2026-09-03: o validate() do Patient
	# (imunocare_clinic_ext.patient_hooks) também exige Address vinculado em
	# QUALQUER save de um doc EXISTENTE (_validate_address — "pulado no 1º
	# insert, obrigatório depois"), regra ORTOGONAL ao que este diálogo pede.
	# Confirmado no bench: a maioria dos Patients criados pela loja (guest ou
	# logado) não tem endereço nenhum (nem embutido nem Address vinculado) —
	# sem a pré-checagem de CPF abaixo, um erro de DIGITAÇÃO de CPF ficaria
	# indistinguível do erro de endereço (ambos ValidationError no mesmo
	# save()), e o cliente nunca saberia qual dos dois é o problema real.
	# Reusa o validador PÚBLICO do clinic_ext (mesma regra/mensagem que
	# ``patient_hooks._validate_and_normalize_cpf`` usaria) — nunca reimplementa
	# o algoritmo do dígito verificador aqui.
	if doc.get("cpf"):
		try:
			from imunocare_clinic_ext.patient_hooks import is_valid_cpf
		except ImportError:
			is_valid_cpf = None
		if is_valid_cpf is not None:
			digitos = re.sub(r"\D", "", doc.cpf)
			if not is_valid_cpf(digitos):
				frappe.throw(_("CPF inválido: {0}").format(doc.cpf))
			doc.cpf = digitos

			# Colisão de CPF (spec 2026-09-03, Tarefa C — mesma bifurcação do
			# ramo "Patient novo" abaixo, só que aqui o Patient JÁ EXISTE e
			# incompleto): sem esta checagem, ``doc.save()`` bateria na trava
			# ``unique`` e o ``except frappe.ValidationError`` genérico logo
			# abaixo ENGOLIRIA a colisão de CPF junto com o caso "sem
			# endereço" (ortogonal) — o cliente nunca saberia que o problema
			# era o CPF, e o Patient continuaria incompleto para sempre.
			_checar_colisao_cpf(digitos, frappe.session.user, excluir=doc.name)

	try:
		doc.save(ignore_permissions=True)
	except frappe.MandatoryError:
		# Rede de segurança (mesmo padrão do ramo "Patient novo" em
		# _resolver_paciente): nunca deixa a exceção crua vazar.
		frappe.log_error(frappe.get_traceback(), _LOG_TITLE)
		frappe.throw(
			_(
				"Não foi possível concluir seu cadastro de paciente. Fale com a clínica "
				"para continuar."
			),
			title=_("Cadastro incompleto"),
		)
	except frappe.ValidationError:
		# CPF já foi conferido acima — o que sobrar aqui é uma regra ORTOGONAL
		# ao que este diálogo pede (ex.: Address obrigatório — ver comentário
		# acima). NUNCA bloqueia o AGENDAMENTO por causa disso: o cliente
		# completa esse requisito depois (recepção/portal); o diálogo volta a
		# pedir os mesmos campos no próximo agendamento (persistência não
		# confirmada desta vez) — preferível a travar a reserva por um
		# requisito que este fluxo nunca pediu.
		frappe.log_error(frappe.get_traceback(), _LOG_TITLE)


def _status_cadastro_paciente_logado() -> dict:
	"""Devolve ``{}`` para Guest (o passo de identificação do visitante — ver
	``imunocare_ecommerce.conta.verificacao`` — já coleta tudo). Para usuário
	logado: ``{"tem_patient": bool, "campos_faltantes": [...]}`` —
	``campos_faltantes`` vazio significa que ``criar_agendamento`` conclui sem
	precisar de ``patient_data`` nenhum. Consumido por ``info_agendamento``/
	``info_agendamento_tipo`` (item B do spec 2026-09-02-loja-mitigacao-fluxos.md)
	para o storefront (``public/js/agendamento.js``) decidir se pede
	dob/cpf/etc. ANTES de chamar ``criar_agendamento``."""
	if frappe.session.user == "Guest":
		return {}
	existente = frappe.db.get_value("Patient", {"user_id": frappe.session.user}, "name") or frappe.db.get_value(
		"Patient", {"email": frappe.session.user}, "name"
	)
	if existente:
		return {"tem_patient": True, "campos_faltantes": _campos_faltantes_paciente_existente(existente)}
	return {"tem_patient": False, "campos_faltantes": _campos_faltantes_paciente_novo()}


def _resolver_paciente(patient: str | None, patient_data: dict | str | None) -> str:
	user = frappe.session.user

	if patient:
		pac = frappe.db.get_value("Patient", patient, ["name", "user_id"], as_dict=True)
		if not pac:
			frappe.throw(_("Paciente informado não encontrado."))
		if pac.user_id != user:
			# CRÍTICO 2 da revisão 2026-09-02: nunca adota um Patient órfão
			# (``user_id`` vazio) só porque o cliente informou o nome — o
			# nome (``HLC-PAT-AAAA-#####``) é enumerável, e "sem user_id" não
			# é prova de posse nenhuma. Um ``patient`` explícito só é aceito
			# aqui se JÁ pertencer à sessão atual. Quem precisa vincular um
			# Patient órfão a uma conta (ex.: verificação por CPF na reserva
			# como visitante) faz isso ANTES de chegar aqui, com a prova de
			# posse que aquele fluxo exige — ver
			# imunocare_ecommerce.conta.verificacao.confirmar_codigo_e_agendar,
			# que grava ``user_id`` diretamente e só então chama
			# ``criar_agendamento`` (o ``pac.user_id == user`` acima já bate
			# nesse caminho legítimo).
			frappe.throw(_("Este paciente não pertence à sua conta."))
		return pac.name

	existente = frappe.db.get_value("Patient", {"user_id": user}, "name") or frappe.db.get_value(
		"Patient", {"email": user}, "name"
	)
	if existente:
		if not frappe.db.get_value("Patient", existente, "user_id"):
			frappe.db.set_value("Patient", existente, "user_id", user, update_modified=False)
		# Fix 2026-09-03: Patient existente mas INCOMPLETO (ver
		# _status_cadastro_paciente_logado/_campos_faltantes_paciente_existente)
		# não pode mais descartar o patient_data que o cliente acabou de
		# preencher no diálogo — senão todo agendamento seguinte pede os
		# mesmos campos de novo.
		_completar_paciente_existente(existente, patient_data)
		return existente

	if isinstance(patient_data, str):
		patient_data = json.loads(patient_data) if patient_data else {}
	dados = frappe._dict(patient_data or {})

	usr = frappe.get_doc("User", user)
	p = _montar_patient_doc(dados, usr)

	# Colisão de CPF (spec 2026-09-03-cadastro-paciente-portal-e-colisao-cpf.md,
	# Tarefa B) — a causa raiz relatada pelo dono: usuário logado (ex.:
	# Administrator) sem Patient vinculado por user_id/email digita o CPF real,
	# que já é de um Patient ÓRFÃO (criado por outra origem, ex. clínica) — sem
	# esta checagem, ``p.insert()`` abaixo bateria na trava ``unique`` de
	# ``cpf`` e ``frappe.exceptions.UniqueValidationError`` (só ``MandatoryError``
	# era tratado) vazaria cru para o cliente. Roda ANTES da checagem de
	# ``faltando``: se o CPF colide, o caminho certo é vincular o Patient
	# EXISTENTE por OTP (ver ``ColisaoCPFOrfao``/``criar_agendamento``), não
	# pedir mais campos para um Patient que nunca vai ser inserido.
	cpf_digitado = re.sub(r"\D", "", str(p.get("cpf") or ""))
	if cpf_digitado:
		_checar_colisao_cpf(cpf_digitado, user)

	# Item B do spec 2026-09-02-loja-mitigacao-fluxos.md: NUNCA mais deixa o
	# ``frappe.MandatoryError`` cru (que embute o nome interno do doc, ex.
	# "[Patient, Nathan Jorge Machado - 1]: dob, cpf") chegar ao cliente —
	# checa os reqd ANTES de inserir e, se algo ainda faltar (usuário logado
	# sem ``patient_data``, ou ``patient_data`` incompleto), avisa com os
	# RÓTULOS amigáveis dos campos. O caminho normal da loja (agendamento.js)
	# já evita cair aqui: consulta ``info_agendamento``/``_status_cadastro_paciente_logado``
	# antes de abrir o passo de Confirmar e só pede esses mesmos campos.
	faltando = [f for f in _reqd_fields_patient() if not p.get(f)]
	if faltando:
		frappe.throw(
			_(
				"Para concluir seu primeiro agendamento online precisamos completar seu "
				"cadastro de paciente. Informe: {0}."
			).format(", ".join(_rotulos_amigaveis_campos_paciente(faltando))),
			title=_("Cadastro incompleto"),
		)

	try:
		p.insert(ignore_permissions=True)
	except frappe.MandatoryError:
		# Rede de segurança: em tese inalcançável (já validamos os reqd acima),
		# mas nunca deixa a exceção crua vazar se um campo reqd NOVO for
		# adicionado ao Patient sem este módulo saber (ver _reqd_fields_patient,
		# que é dinâmico mas só é chamado por NÓS, não pelo controller nativo).
		frappe.log_error(frappe.get_traceback(), _LOG_TITLE)
		frappe.throw(
			_(
				"Não foi possível concluir seu cadastro de paciente. Fale com a clínica "
				"para continuar."
			),
			title=_("Cadastro incompleto"),
		)
	return p.name


# ---------------------------------------------------------------------------
# Faturamento opcional (reuso do Healthcare + do Payment Request/maxiPago já
# wireado em imunocare_ecommerce.pagamento.setup) — nunca bloqueia o
# agendamento se a cobrança não estiver configurada.
# ---------------------------------------------------------------------------


def _tentar_faturar_e_cobrar(appointment_doc) -> dict | None:
	from imunocare_ecommerce.pagamento.setup import resolver_conta_gateway_maxipago

	if not resolver_conta_gateway_maxipago():
		# Sem gateway configurado ainda (pendência do CTO/A3) — o agendamento fica
		# confirmado e sem cobrança online; a recepção cobra pelo fluxo normal
		# (imunocare_clinic_ext.recebimento_agendamento) quando o cliente chegar.
		return None

	try:
		from healthcare.healthcare.doctype.patient_appointment.patient_appointment import (
			create_sales_invoice,
		)

		create_sales_invoice(appointment_doc)
	except Exception:
		# Sem item de cobrança/tarifa configurada no profissional ou no
		# Appointment Type — degrada sem quebrar o agendamento.
		frappe.log_error(frappe.get_traceback(), _LOG_TITLE)
		return None

	appointment_doc.reload()
	si_name = appointment_doc.get("ref_sales_invoice")
	if not si_name:
		return None

	try:
		from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

		pr = make_payment_request(
			dt="Sales Invoice",
			dn=si_name,
			order_type="Shopping Cart",  # reusa o gateway do Webshop Settings (mesmo caminho do A3)
			submit_doc=1,
			mute_email=1,
			return_doc=1,
		)
		return {
			"faturado": True,
			"sales_invoice": si_name,
			"payment_request": pr.name,
			"payment_url": pr.get_payment_url(),
		}
	except Exception:
		frappe.log_error(frappe.get_traceback(), _LOG_TITLE)
		return {"faturado": True, "sales_invoice": si_name, "payment_url": None}


def _empresa_padrao() -> str:
	company = frappe.defaults.get_global_default("company")
	if not company:
		companies = frappe.get_all("Company", pluck="name", limit=2)
		if len(companies) == 1:
			company = companies[0]
	if not company:
		frappe.throw(
			_("Configure a empresa padrão (Global Defaults) para permitir agendamento pela loja.")
		)
	return company


# ---------------------------------------------------------------------------
# Entry-point principal
# ---------------------------------------------------------------------------


@frappe.whitelist()
def criar_agendamento(
	appointment_date: str,
	appointment_time: str,
	item_code: str | None = None,
	practitioner: str | None = None,
	patient: str | None = None,
	patient_data: dict | str | None = None,
	session_id: str | None = None,
	modalidade: str | None = None,
	appointment_type: str | None = None,
	receita_confirmada: bool = False,
) -> dict:
	"""Cria o Patient Appointment a partir da loja. Requer login (portal user) —
	mesmo requisito do Web Form nativo ``patient-appointments`` do Healthcare.

	Aceita ``item_code`` (fluxo normal — Website Item com
	``imun_appointment_type``) OU ``appointment_type`` direto (F9 — landing
	"Protocolo de Emagrecimento", sem Website Item de medicamento).

	``receita_confirmada`` — change ``venda-sob-receita``, task 4.1 (D7):
	quando o item resolvido exige receita médica (``Item.imun_exige_receita``),
	a confirmação é obrigatória e é conferida AQUI, no servidor — nunca
	confiando no que o modal do storefront checou (mesmo princípio de
	ADR-0011/0012/0015). Cobre também chamada direta à API, sem passar pelo
	modal."""
	if frappe.session.user == "Guest":
		frappe.throw(
			_("Faça login para agendar sua consulta."), frappe.PermissionError, title=_("Login necessário")
		)

	wi, appointment_type = _resolver_agendavel(item_code, appointment_type)
	from imunocare_ecommerce.agendamento.domiciliar import _validar_modalidade, modalidade_normalizada

	_validar_modalidade(wi.get("item_code"), modalidade)
	exige_receita = _item_exige_receita(wi.item_code)
	if exige_receita and not frappe.utils.sbool(receita_confirmada):
		frappe.throw(
			_(
				"Este serviço exige receita médica. Confirme que você tem a receita e vai "
				"apresentá-la no atendimento para concluir o agendamento."
			),
			title=_("Receita médica necessária"),
		)
	prof = _resolver_practitioner(wi, practitioner)

	try:
		patient_name = _resolver_paciente(patient, patient_data)
	except ColisaoCPFOrfao as colisao:
		# Tarefa B do spec 2026-09-03: em vez de inserir (e bater na trava
		# ``unique`` de ``cpf``) ou vazar o erro cru, devolve um estado
		# estruturado que o storefront (agendamento.bundle.js) reconhece e
		# trata pedindo um código de verificação — reuso do MESMO fluxo OTP
		# do guest (``imunocare_ecommerce.conta.verificacao``), só que aqui
		# o usuário já está logado: ``confirmar_codigo_e_vincular_logado``
		# vincula o Patient ÓRFÃO encontrado à conta atual (nunca cria conta
		# nova, nunca reloga) e só então conclui ESTE MESMO agendamento.
		# Nenhum dado é persistido/inserido até o código ser confirmado.
		return {
			"precisa_verificacao": True,
			"mensagem": _(
				"Este CPF já está cadastrado. Para concluir o agendamento, confirme sua "
				"identidade com um código de verificação."
			),
		}
	company = _empresa_padrao()

	pa = frappe.new_doc("Patient Appointment")
	pa.patient = patient_name
	pa.appointment_type = appointment_type
	pa.practitioner = prof
	pa.appointment_date = appointment_date
	pa.appointment_time = appointment_time
	pa.company = company
	pa.imun_origem_loja = 1

	# F1 (inventário 2026-08-02): get_meta("Patient Appointment") chamado 1x só
	# (antes era chamado 2x na mesma função) e reaproveitado nas duas checagens.
	meta_pa = frappe.get_meta("Patient Appointment")
	if session_id and meta_pa.has_field("imun_session_id"):
		pa.imun_session_id = session_id

	modalidade_domiciliar = modalidade_normalizada(modalidade) == "Domiciliar"
	if meta_pa.has_field("imun_modalidade"):
		# O Select imun_modalidade (imunocare_clinic_ext) só aceita
		# "Clínica"/"Domiciliar" (MODALIDADE_OPTIONS). Gravar "Na Clínica" aqui
		# fazia todo agendamento NÃO-domiciliar quebrar em pa.insert() com
		# ValidationError (Feature 72, achado do dev-clinic 2026-08-11).
		pa.imun_modalidade = "Domiciliar" if modalidade_domiciliar else "Clínica"

	# Change venda-sob-receita, task 4.1 (D7): a declaração só é gravada
	# quando o item de fato exige receita (nunca para item comum, mesmo que
	# receita_confirmada tenha chegado True por engano/sobra do formulário).
	if exige_receita and meta_pa.has_field("imun_receita_declarada"):
		pa.imun_receita_declarada = 1

	pa.insert(ignore_permissions=True)

	resultado = {
		"appointment": pa.name,
		"status": pa.status,
		"faturado": False,
		"payment_url": None,
		"modalidade": "Domiciliar" if modalidade_domiciliar else "Clínica",
	}
	# A fatura do Healthcare aceita 1 item só; o domiciliar (produto + taxa) é cobrado no balcão.
	if not modalidade_domiciliar:
		cobranca = _tentar_faturar_e_cobrar(pa)
		if cobranca:
			resultado.update(cobranca)

	valor = _valor_da_reserva(resultado.get("sales_invoice"), wi.get("item_code"))
	if valor is not None:
		if modalidade_domiciliar:
			from imunocare_ecommerce.agendamento.domiciliar import info_domiciliar

			valor = flt(valor + flt(info_domiciliar()["taxa"]), 2)
		resultado["valor"] = valor

	_registrar_conversao_funil(pa, session_id)

	return resultado


def _valor_da_reserva(sales_invoice: str | None, item_code: str | None) -> float | None:
	"""Valor do evento de conversão: fatura se houver, senão o preço da lista da loja (o da página do produto)."""
	if sales_invoice:
		return flt(frappe.db.get_value("Sales Invoice", sales_invoice, "grand_total"))
	if not item_code:
		return None
	from imunocare_ecommerce.catalogo.preco_jinja import _preco_da_lista

	preco = _preco_da_lista(item_code)
	return flt(preco) if preco else None


def _registrar_conversao_funil(pa, session_id: str | None) -> None:
	"""Alimenta o funil do CRM (Feature 56 / A2.4) — nunca bloqueia o agendamento.

	Identidade (e-mail/telefone) vem do próprio Patient (já garantida pelo login
	necessário para agendar); o ``session_id`` só enriquece com origem/UTM
	quando o cliente deu consentimento de rastreio (Feature 56 / A2.2).
	"""
	try:
		from imunocare_ecommerce.rastreio.funil import registrar_conversao

		email = frappe.db.get_value("Patient", pa.patient, "email")
		mobile = frappe.db.get_value("Patient", pa.patient, "mobile")
		nome = frappe.db.get_value("Patient", pa.patient, "patient_name")
		registrar_conversao(
			tipo_evento="agendamento_confirmado",
			email=email,
			phone=mobile,
			nome=nome,
			session_id=session_id,
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), _LOG_TITLE)
