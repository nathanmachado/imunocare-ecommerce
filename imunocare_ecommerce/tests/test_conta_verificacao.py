import random
import secrets
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.conta import codigo as mod_codigo
from imunocare_ecommerce.conta import verificacao

_DADOS = {
	"nome": "Ana Souza",
	"email": "ana.nova@exemplo.com",
	"celular": "51999881234",
	"cpf": "39053344705",  # CPF válido de teste
	"dob": "1990-05-10",
	"sexo": "Female",
}

_IP_TESTE = "203.0.113.9"


def _token() -> str:
	"""Token opaco por verificação — o mesmo formato que ``solicitar_codigo``
	gera em produção (``secrets.token_urlsafe``). NUNCA ``frappe.session.sid``:
	fora de um request de verdade ele vale sempre 'Administrator', e mesmo
	num request real todo visitante anônimo compartilha o MESMO sid literal
	('Guest') — foi exatamente esse compartilhamento que causou o bug que
	``TestIsolamentoEntreVisitantesAnonimosPorToken`` reproduz abaixo."""
	return secrets.token_urlsafe(32)


def _limpar_rate_limit_solicitar_codigo():
	# Mesmo IP em vários testes deste módulo somaria no MESMO balde do
	# rate_limit (janela de 600s) e estouraria RateLimitExceededError sem
	# relação nenhuma com o que o teste quer provar — mesmo padrão de reset
	# de test_rate_limit.py.
	chave = frappe.cache.make_key(
		f"imun_rl:imunocare_ecommerce.conta.verificacao.solicitar_codigo:{_IP_TESTE}"
	)
	frappe.cache.delete(chave)


def _limpar_rate_limit_confirmar_codigo():
	chave = frappe.cache.make_key(
		f"imun_rl:imunocare_ecommerce.conta.verificacao.confirmar_codigo_e_agendar:{_IP_TESTE}"
	)
	frappe.cache.delete(chave)


def _identidade_unica(prefixo: str) -> tuple[str, str]:
	"""(email, celular) nunca usados antes nesta rodada — evita colidir com
	resíduo de execuções anteriores do próprio teste (``User.mobile_no`` é
	único; e o Frappe compartilha UM Contact entre Patient/Customer/User que
	têm a mesma ``email_id`` — um Patient apagado deixa link morto nesse
	Contact, e reusar o e-mail depois esbarra nele ao salvar)."""
	sufixo = frappe.generate_hash(length=6)
	email = f"{prefixo}.{sufixo}@exemplo.com"
	celular = "519" + str(random.randint(10**7, 10**8 - 1))
	return email, celular


def _limpar_contatos_vinculados(link_doctype: str, link_name: str) -> None:
	"""Remove os Contacts vinculados a ``link_name``.

	O Frappe compartilha UM Contact entre Patient/Customer/User que têm a
	MESMA ``email_id`` (``update_contact``/sync nativo). Deixar esse Contact
	órfão (sem apagar) faz o PRÓXIMO teste que reusar o mesmo nome de
	Patient esbarrar num link morto ao salvar (achado real desta revisão:
	``LinkValidationError: Could not find Row #1: Link Name: Joaquim
	Souza``, com o Patient já apagado mas o Contact ainda apontando pra
	ele)."""
	nomes = frappe.get_all(
		"Dynamic Link",
		filters={"link_doctype": link_doctype, "link_name": link_name, "parenttype": "Contact"},
		pluck="parent",
	)
	for nome in nomes:
		_apagar_definitivamente("Contact", nome)


def _apagar_definitivamente(doctype: str, name: str) -> None:
	"""Apaga e COMMITA.

	``FrappeTestCase`` só desfaz mudanças de um teste no rollback de FIM DE
	CLASSE (``addClassCleanup(_rollback_db)`` — não é por teste). Isso é
	inofensivo até alguém chamar ``frappe.db.commit()`` no meio do caminho
	— e o fluxo completo de ``confirmar_codigo_e_agendar``/
	``_garantir_usuario`` faz exatamente isso (precisa: sessão gravada antes
	de ``login_as``; a cadeia Patient→Appointment→Customer do Healthcare
	também comita em algum ponto do próprio ``criar_agendamento``,
	empiricamente observado). Sem commitar TAMBÉM o delete, o rollback de
	fim-de-classe desfaz só a LIMPEZA (nunca commitada) e ressuscita a linha
	que já tinha virado permanente — visto na prática nesta revisão."""
	if frappe.db.exists(doctype, name):
		frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
	frappe.db.commit()  # nosemgrep


class TestSolicitarCodigo(FrappeTestCase):
	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		_limpar_rate_limit_solicitar_codigo()

		# Precondição: canal e-mail disponível, sem depender do estado
		# ambiental do bench (mesmo padrão de test_conta_canais.py).
		conta = frappe.get_doc(
			{
				"doctype": "Email Account",
				"email_id": "verificacao-teste@exemplo.com",
				"enable_outgoing": 1,
				"default_outgoing": 1,
				"smtp_server": "127.0.0.1",
				"awaiting_password": 1,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(
			frappe.delete_doc,
			"Email Account",
			conta.name,
			force=True,
			ignore_permissions=True,
		)

		# Nenhum teste pode tocar a rede: mocka o envio de verdade.
		patcher = patch("imunocare_ecommerce.conta.canais.enviar")
		self.addCleanup(patcher.stop)
		patcher.start()

	def test_resposta_nao_contem_o_codigo(self):
		r = verificacao.solicitar_codigo("email", dict(_DADOS))
		self.assertNotIn("codigo", r)
		for valor in r.values():
			self.assertNotRegex(str(valor), r"^\d{6}$")

	def test_devolve_destino_mascarado_e_validade(self):
		r = verificacao.solicitar_codigo("email", dict(_DADOS))
		self.assertEqual(r["destino_mascarado"], "a***@exemplo.com")
		self.assertEqual(r["expira_em"], 600)

	def test_cpf_novo_usa_o_contato_digitado(self):
		self.assertEqual(_DADOS["email"], verificacao._destino_de_envio("email", dict(_DADOS)))

	def test_cpf_ja_cadastrado_usa_o_contato_do_cadastro(self):
		"""Quem digita CPF alheio não recebe nada — o código vai para o dono."""
		paciente = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Bruno",
				# ``middle_name`` explícito: o Property Setter que o torna
				# obrigatório (imunocare_clinic_ext/install.py
				# NATIVE_PROPERTY_SETTERS) sobrevive ao after_migrate mesmo
				# depois do patch desta feature — defeito de outro app, fora
				# do escopo desta task (ver riscos no relatório da Task 4).
				"middle_name": "de",
				"last_name": "Lima",
				"sex": "Male",
				"dob": "1985-02-02",
				"cpf": "52998224725",
				"mobile": "51988776655",
				"email": "bruno.dono@exemplo.com",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Patient", paciente.name, force=True)

		dados = dict(_DADOS, cpf="52998224725", email="invasor@exemplo.com")
		self.assertEqual(
			verificacao._destino_de_envio("email", dados), "bruno.dono@exemplo.com"
		)

	def test_destino_mascarado_nunca_revela_o_contato_do_cadastro_alheio(self):
		"""Item 4 da revisão 2026-09-02: quando o CPF digitado já é de um
		Patient, ``_resolver_envio`` manda o código de verdade para o contato
		DO CADASTRO (comportamento correto e mantido — ver teste acima), mas a
		máscara devolvida na resposta HTTP tem que refletir o que a PESSOA
		DIGITOU, nunca o contato do cadastro. Antes deste fix, a máscara
		revelava (a) que aquele CPF já existe e (b) a 1ª letra+domínio do
		e-mail da vítima — um oráculo mais barato que resolver um OTP."""
		paciente = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Carlos",
				"middle_name": "de",
				"last_name": "Prado",
				"sex": "Male",
				"dob": "1985-02-02",
				"cpf": "16899535009",
				"mobile": "51988776655",
				"email": "carlos.dono@exemplo.com",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Patient", paciente.name, force=True)

		codigos_enviados = []
		with patch(
			"imunocare_ecommerce.conta.canais.enviar",
			side_effect=lambda canal, destino, codigo, nome: codigos_enviados.append(
				(canal, destino, codigo)
			),
		):
			r = verificacao.solicitar_codigo(
				"email", dict(_DADOS, cpf="16899535009", email="invasor@exemplo.com")
			)

		# O código de verdade foi para o DONO do cadastro — a entrega em si
		# não muda (ver _resolver_envio).
		self.assertEqual(len(codigos_enviados), 1)
		self.assertEqual(codigos_enviados[0][1], "carlos.dono@exemplo.com")

		# A máscara devolvida ao invasor reflete o que ELE digitou, nunca o
		# e-mail da vítima — "i***@exemplo.com", não "c***@exemplo.com".
		self.assertEqual(r["destino_mascarado"], "i***@exemplo.com")

	def test_canal_indisponivel_e_recusado(self):
		# Precondição montada no teste (não depende do ambiente ter ou não
		# WhatsApp configurado) — mesmo padrão de test_conta_canais.py: afirma
		# sempre, nunca passa por vacuidade.
		with patch.object(
			verificacao.canais, "disponiveis", return_value={"email": True, "whatsapp": False}
		):
			with self.assertRaises(frappe.ValidationError):
				verificacao.solicitar_codigo("whatsapp", dict(_DADOS))

	def test_reenviar_codigo_descarta_a_verificacao_anterior(self):
		"""Fix round 1: cada emissão vira uma chave PRÓPRIA no Redis — sem
		descartar a anterior explicitamente, ela só morreria pelo TTL (até
		10 min), deixando o código da PRIMEIRA emissão confirmável em
		paralelo com o da segunda. "Reenviar código" manda
		``verificacao_id_anterior`` de volta e o servidor tem que apagá-la
		antes de emitir a nova."""
		codigos = []
		with patch(
			"imunocare_ecommerce.conta.canais.enviar",
			side_effect=lambda canal, destino, codigo, nome: codigos.append(codigo),
		):
			r1 = verificacao.solicitar_codigo("email", dict(_DADOS))
			r2 = verificacao.solicitar_codigo(
				"email", dict(_DADOS), verificacao_id_anterior=r1["verificacao_id"]
			)

		self.assertNotEqual(r1["verificacao_id"], r2["verificacao_id"])
		self.assertEqual(len(codigos), 2)
		codigo_da_primeira, codigo_da_segunda = codigos

		# O código da PRIMEIRA emissão deixa de ser aceito — a chave foi
		# descartada pelo reenvio, não só sobrescrita.
		with self.assertRaises(mod_codigo.CodigoInvalido):
			mod_codigo.conferir(r1["verificacao_id"], codigo_da_primeira)

		# O da SEGUNDA (a que o cliente realmente tem na tela) funciona.
		dados = mod_codigo.conferir(r2["verificacao_id"], codigo_da_segunda)
		self.assertEqual(dados["email"], _DADOS["email"])

	def test_reenviar_codigo_sem_verificacao_id_anterior_nao_estoura(self):
		"""verificacao_id_anterior é opcional — omitido, vazio ou de tipo
		estranho (dado vindo do cliente) nunca pode virar 500; descartar um
		token que não existe é no-op silencioso."""
		for valor in (None, "", "token-que-nunca-existiu", 123, ["a"]):
			with self.subTest(valor=valor):
				r = verificacao.solicitar_codigo(
					"email", dict(_DADOS), verificacao_id_anterior=valor
				)
				self.assertIn("verificacao_id", r)


class TestFormatoDoContatoAntesDoCpf(FrappeTestCase):
	"""Item 5 da revisão 2026-09-02: valida o FORMATO do e-mail/celular ANTES
	de qualquer consulta ao CPF — a resposta depende só do que a pessoa
	digitou (nunca do estado de cadastro), e o caso comum (erro de
	digitação) volta a ganhar uma mensagem específica em vez do genérico
	único que a leva anterior (unificação de mensagens) deixou para todo
	mundo."""

	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		_limpar_rate_limit_solicitar_codigo()

	def test_email_mal_formatado_e_recusado_com_mensagem_especifica(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			verificacao.solicitar_codigo("email", dict(_DADOS, email="nao-e-email"))
		self.assertIn("e-mail válido", str(ctx.exception))

	def test_email_ausente_e_recusado_com_mensagem_especifica(self):
		dados = dict(_DADOS)
		dados.pop("email")
		with self.assertRaises(frappe.ValidationError) as ctx:
			verificacao.solicitar_codigo("email", dados)
		self.assertIn("e-mail válido", str(ctx.exception))

	def test_celular_mal_formatado_e_recusado_com_mensagem_especifica(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			verificacao.solicitar_codigo("whatsapp", dict(_DADOS, celular="123"))
		self.assertIn("celular válido", str(ctx.exception))

	def test_formato_invalido_nao_consulta_o_cpf(self):
		"""A checagem de formato tem que estourar ANTES de qualquer leitura
		do Patient pelo CPF — prova indireta: mesmo com um CPF de um Patient
		JÁ cadastrado (que mudaria canal/destino via _resolver_envio), o
		erro continua sendo o genérico de formato, nunca algo que dependa do
		cadastro."""
		paciente = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Elisa",
				"middle_name": "de",
				"last_name": "Matos",
				"sex": "Female",
				"dob": "1979-03-03",
				"cpf": "52998224725",
				"mobile": "51988776655",
				"email": "elisa.dono@exemplo.com",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Patient", paciente.name, force=True)

		with patch("imunocare_ecommerce.conta.verificacao._resolver_envio") as mock_resolver:
			with self.assertRaises(frappe.ValidationError):
				verificacao.solicitar_codigo(
					"email", dict(_DADOS, cpf="52998224725", email="nao-e-email")
				)
			mock_resolver.assert_not_called()

	def test_formato_valido_segue_para_a_mensagem_generica_dali_em_diante(self):
		"""Depois do formato validado, um CPF já cadastrado sem contato
		nenhum registrado no canal pedido nem no outro volta a usar a
		mensagem GENÉRICA (item 4 da revisão 2026-09-01) — a validação de
		formato não reabre o oráculo que aquele fix fechou."""
		paciente = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Fabio",
				"middle_name": "de",
				"last_name": "Rocha",
				"sex": "Male",
				"dob": "1979-03-03",
				"cpf": "16899535009",
				"mobile": "",
				"email": "",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		self.addCleanup(frappe.delete_doc, "Patient", paciente.name, force=True)

		with self.assertRaises(frappe.ValidationError) as ctx:
			verificacao.solicitar_codigo(
				"email", dict(_DADOS, cpf="16899535009", email="invasor@exemplo.com")
			)
		self.assertNotIn("e-mail válido", str(ctx.exception))
		self.assertIn("Procure a clínica", str(ctx.exception))


class TestValidarCpfAntesDoDestino(FrappeTestCase):
	"""Hotfix 2026-09-20: ``dados["cpf"]`` (e ``paciente_cpf`` quando
	``para_outra_pessoa``) tem que ser um CPF com dígito verificador válido —
	SEMPRE, antes de qualquer consulta ao banco (``_resolver_envio``) ou envio
	de código. Sem este portão, CPF ausente/inválido só estourava dentro de
	``confirmar_codigo_e_agendar``, DEPOIS de o código OTP já ter sido
	queimado por ``codigo.conferir`` — a pessoa acertava o código e mesmo
	assim não conseguia reservar."""

	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		_limpar_rate_limit_solicitar_codigo()

		conta = frappe.get_doc(
			{
				"doctype": "Email Account",
				"email_id": "cpf-gate-teste@exemplo.com",
				"enable_outgoing": 1,
				"default_outgoing": 1,
				"smtp_server": "127.0.0.1",
				"awaiting_password": 1,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(
			frappe.delete_doc, "Email Account", conta.name, force=True, ignore_permissions=True
		)

		self._codigos_enviados = []
		patcher = patch(
			"imunocare_ecommerce.conta.canais.enviar",
			side_effect=lambda canal, destino, codigo, nome: self._codigos_enviados.append(codigo),
		)
		self.addCleanup(patcher.stop)
		patcher.start()

	def test_cpf_ausente_e_recusado_e_nenhum_codigo_e_emitido(self):
		dados = dict(_DADOS)
		dados.pop("cpf")
		with self.assertRaises(frappe.ValidationError):
			verificacao.solicitar_codigo("email", dados)
		self.assertEqual(self._codigos_enviados, [])

	def test_cpf_com_digito_invalido_e_recusado(self):
		dados = dict(_DADOS, cpf="11111111111")
		with self.assertRaises(frappe.ValidationError):
			verificacao.solicitar_codigo("email", dados)
		self.assertEqual(self._codigos_enviados, [])

	def test_para_outra_pessoa_sem_paciente_cpf_e_recusado(self):
		dados = dict(_DADOS, para_outra_pessoa=True, paciente_nome="Filho Teste")
		with self.assertRaises(frappe.ValidationError):
			verificacao.solicitar_codigo("email", dados)
		self.assertEqual(self._codigos_enviados, [])

	def test_para_outra_pessoa_com_paciente_cpf_invalido_e_recusado(self):
		dados = dict(
			_DADOS,
			para_outra_pessoa=True,
			paciente_nome="Filho Teste",
			paciente_cpf="11111111111",
		)
		with self.assertRaises(frappe.ValidationError):
			verificacao.solicitar_codigo("email", dados)
		self.assertEqual(self._codigos_enviados, [])

	def test_caminho_feliz_cpf_proprio_valido_continua_emitindo_codigo(self):
		r = verificacao.solicitar_codigo("email", dict(_DADOS))
		self.assertIn("verificacao_id", r)
		self.assertEqual(len(self._codigos_enviados), 1)

	def test_para_outra_pessoa_com_paciente_cpf_valido_continua_emitindo_codigo(self):
		dados = dict(
			_DADOS,
			para_outra_pessoa=True,
			paciente_nome="Filho Teste",
			paciente_cpf="16899535009",
		)
		r = verificacao.solicitar_codigo("email", dados)
		self.assertIn("verificacao_id", r)
		self.assertEqual(len(self._codigos_enviados), 1)

	def test_dados_do_dialogo_de_colisao_sem_nome_ou_dob_continua_passando(self):
		"""Risco de regressão do hotfix: ``imun_passo_colisao_cpf`` monta
		``dados = {cpf, email, celular}`` — SEM ``nome``/``dob``/
		``para_outra_pessoa`` (agendamento.bundle.js ~867). O portão novo só
		exige ``cpf`` (e ``paciente_cpf`` quando ``para_outra_pessoa``), nunca
		``nome``/``dob`` — exigir qualquer um deles quebraria este fluxo, que
		hoje funciona."""
		dados = {"cpf": _DADOS["cpf"], "email": _DADOS["email"], "celular": _DADOS["celular"]}
		r = verificacao.solicitar_codigo("email", dados)
		self.assertIn("verificacao_id", r)
		self.assertEqual(len(self._codigos_enviados), 1)


class TestResolverEnvio(FrappeTestCase):
	"""Fix crítico da revisão da Task 4: quando o CPF já é de um Patient, o
	contato SEMPRE vem do cadastro — nunca do que foi digitado, mesmo que o
	canal pedido esteja vazio no cadastro. Testa ``_resolver_envio``/
	``_destino_de_envio`` diretamente, sem depender de canal disponível
	(essas funções não checam disponibilidade — quem chama, checa)."""

	def test_canal_pedido_vazio_mas_outro_do_cadastro_preenchido_usa_o_outro(self):
		# email vazio simula o cadastro latente que a revisão apontou (hoje
		# email/mobile são reqd em produção — 12/12 pacientes preenchidos —
		# mas nada no código garante isso para sempre). ignore_mandatory
		# reproduz esse estado sem depender do bench.
		paciente = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Carla",
				"middle_name": "de",
				"last_name": "Nunes",
				"sex": "Female",
				"dob": "1992-04-09",
				"cpf": "16899535009",
				"mobile": "51977778888",
				"email": "",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		self.addCleanup(frappe.delete_doc, "Patient", paciente.name, force=True)

		# Pede email (vazio no cadastro); nunca pode usar o que foi digitado.
		dados = dict(_DADOS, cpf="16899535009", email="invasor@exemplo.com")
		canal_efetivo, destino = verificacao._resolver_envio("email", dados)
		self.assertEqual(canal_efetivo, "whatsapp")
		self.assertEqual(destino, "+5551977778888")
		# _destino_de_envio (compat) devolve só o destino do canal efetivo.
		self.assertEqual(verificacao._destino_de_envio("email", dados), "+5551977778888")

	def test_nenhum_contato_preenchido_no_cadastro_e_recusado(self):
		paciente = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Diego",
				"middle_name": "de",
				"last_name": "Alves",
				"sex": "Male",
				"dob": "1988-11-20",
				"cpf": "52998224725",
				"mobile": "",
				"email": "",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		self.addCleanup(frappe.delete_doc, "Patient", paciente.name, force=True)

		dados = dict(_DADOS, cpf="52998224725", email="invasor@exemplo.com")
		with self.assertRaises(frappe.ValidationError):
			verificacao._destino_de_envio("email", dados)


class TestEntradaInvalida(FrappeTestCase):
	"""Fix importante da revisão da Task 4: endpoint allow_guest não pode
	confiar no formato do payload — cada caminho abaixo estourava exceção não
	tratada (500) antes do fix."""

	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		_limpar_rate_limit_solicitar_codigo()

	def test_dados_json_malformado_e_recusado(self):
		with self.assertRaises(frappe.ValidationError):
			verificacao.solicitar_codigo("email", "{isto nao e json")

	def test_dados_json_valido_mas_nao_e_objeto_e_recusado(self):
		with self.assertRaises(frappe.ValidationError):
			verificacao.solicitar_codigo("email", "[1, 2, 3]")

	def test_campo_de_dados_com_tipo_inesperado_e_recusado(self):
		with self.assertRaises(frappe.ValidationError):
			verificacao.solicitar_codigo("email", dict(_DADOS, cpf=39053344705))

	def test_canal_com_tipo_inesperado_e_recusado(self):
		with self.assertRaises(frappe.ValidationError):
			verificacao.solicitar_codigo(["email"], dict(_DADOS))


class TestConfirmarCodigo(FrappeTestCase):
	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		_limpar_rate_limit_confirmar_codigo()

	def test_codigo_errado_nao_cria_nada(self):
		antes_user = frappe.db.count("User")
		antes_pac = frappe.db.count("Patient")
		token = _token()
		mod_codigo.emitir(token, dict(_DADOS))
		with self.assertRaises(mod_codigo.CodigoInvalido):
			verificacao.confirmar_codigo_e_agendar(
				codigo="000000",
				verificacao_id=token,
				appointment_date="2030-01-10",
				appointment_time="09:00:00",
			)
		self.assertEqual(frappe.db.count("User"), antes_user)
		self.assertEqual(frappe.db.count("Patient"), antes_pac)

	def test_item_recusado_nao_consome_o_codigo(self):
		token = _token()
		c = mod_codigo.emitir(token, dict(_DADOS))
		with patch("imunocare_ecommerce.agendamento.booking._resolver_agendavel", side_effect=frappe.ValidationError("sem estoque")):
			with self.assertRaises(frappe.ValidationError):
				verificacao.confirmar_codigo_e_agendar(codigo=c, verificacao_id=token, item_code="X",
					appointment_date="2030-01-10", appointment_time="09:00:00")
		mod_codigo.conferir(token, c)  # ainda vale: a recusa veio antes de queimar o código

	@staticmethod
	def _apagar_produto_agendavel(item):
		from imunocare_ecommerce.tests.utils_disponibilidade import apagar_insumo

		wi = frappe.db.get_value("Website Item", {"item_code": item}, ["name", "imun_appointment_type", "imun_practitioner"], as_dict=True)
		if wi:
			_apagar_definitivamente("Website Item", wi.name)
		apagar_insumo(item)
		_apagar_definitivamente("Item", item)
		if wi:
			_apagar_definitivamente("Appointment Type", wi.imun_appointment_type)
			_apagar_definitivamente("Healthcare Practitioner", wi.imun_practitioner)

	def test_falha_na_consulta_de_saldo_nao_consome_o_codigo(self):
		from imunocare_ecommerce.tests.test_booking import produto_agendavel

		item = produto_agendavel("TESTE-FALHA-VISIT", 1)
		self.addCleanup(self._apagar_produto_agendavel, item)
		token = _token()
		c = mod_codigo.emitir(token, dict(_DADOS))
		with patch("imunocare_ecommerce.catalogo.disponibilidade._disponibilidade", side_effect=Exception("x")), \
			patch("imunocare_ecommerce.catalogo.disponibilidade.frappe.log_error"):
			with self.assertRaisesRegex(frappe.ValidationError, "sem estoque"):
				verificacao.confirmar_codigo_e_agendar(codigo=c, verificacao_id=token, item_code=item,
					appointment_date="2030-01-10", appointment_time="09:00:00")
		mod_codigo.conferir(token, c)

	def test_cpf_ausente_no_token_e_recusado_com_mensagem_generica(self):
		"""Guarda B do hotfix 2026-09-20: com o portão de ``solicitar_codigo``
		(``_validar_cpf_dados``), chegar aqui sem CPF só acontece com um token
		emitido fora do fluxo normal (dado velho/adulterado) — espelha o que
		``confirmar_codigo_e_vincular_logado`` já faz para o mesmo caso."""
		antes_user = frappe.db.count("User")
		antes_pac = frappe.db.count("Patient")
		dados = dict(_DADOS)
		dados.pop("cpf")
		dados["canal_verificado"] = "email"
		dados["destino_verificado"] = dados["email"]
		token = _token()
		c = mod_codigo.emitir(token, dados)
		with self.assertRaises(frappe.ValidationError):
			verificacao.confirmar_codigo_e_agendar(
				codigo=c,
				verificacao_id=token,
				appointment_date="2030-01-10",
				appointment_time="09:00:00",
			)
		self.assertEqual(frappe.db.count("User"), antes_user)
		self.assertEqual(frappe.db.count("Patient"), antes_pac)

	def test_menor_de_idade_recebe_responsavel_do_adulto(self):
		"""patient_hooks._validate_guardian exige nome+CPF do responsável."""
		dados = dict(
			_DADOS,
			para_outra_pessoa=True,
			paciente_nome="Joaquim Souza",
			paciente_cpf="52998224725",
			paciente_dob="2020-03-01",
			paciente_sexo="Male",
		)
		p = verificacao._montar_paciente(dados, adulto_user="ana.nova@exemplo.com")
		self.assertEqual(p.nome_responsavel, "Ana Souza")
		self.assertEqual(p.cpf_responsavel, "39053344705")

	def test_email_do_paciente_e_ancorado_no_adulto_nao_no_digitado(self):
		"""M4 da revisão 2026-09-02: o portal nativo do Healthcare acha o
		Patient do usuário logado por ``Patient.email == session.user`` — se
		``p.email`` viesse do campo digitado (``dados["email"]``), que pode
		divergir da conta de verdade (``adulto_user``, ex.: CPF já
		cadastrado redireciona o e-mail; canal whatsapp pode reaproveitar um
		User com e-mail totalmente diferente do digitado), o portal do
		cliente ficaria vazio."""
		dados = dict(_DADOS, email="digitado-diferente@exemplo.com")
		p = verificacao._montar_paciente(dados, adulto_user="conta.real@exemplo.com")
		self.assertEqual(p.email, "conta.real@exemplo.com")
		self.assertNotEqual(p.email, dados["email"])

	def test_adulto_para_si_mesmo_nao_ganha_responsavel(self):
		p = verificacao._montar_paciente(dict(_DADOS), adulto_user="ana.nova@exemplo.com")
		self.assertFalse(p.get("nome_responsavel"))

	def test_dois_filhos_geram_dois_pacientes(self):
		"""Critério de aceite 4: o segundo filho não pode reusar o Patient do
		primeiro. A busca por {"user_id": user} devolveria um deles ao acaso."""
		adulto = "ana.nova@exemplo.com"
		base = dict(
			_DADOS, para_outra_pessoa=True, paciente_dob="2019-01-01", paciente_sexo="Female"
		)

		p1 = verificacao._montar_paciente(
			dict(base, paciente_nome="Joaquim Souza", paciente_cpf="52998224725"),
			adulto_user=adulto,
		)
		p1.insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Patient", p1.name, force=True)

		p2 = verificacao._montar_paciente(
			dict(base, paciente_nome="Marina Souza", paciente_cpf="16899535009"),
			adulto_user=adulto,
		)
		p2.insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Patient", p2.name, force=True)

		self.assertNotEqual(p1.name, p2.name)
		self.assertEqual(p1.user_id, p2.user_id, "os dois pendurados no mesmo adulto")

	def test_nome_de_duas_palavras_nao_quebra(self):
		"""'Ana Souza' -> first/last preenchidos, middle vazio. Task 1 liberou."""
		p = verificacao._montar_paciente(dict(_DADOS), adulto_user="ana.nova@exemplo.com")
		self.assertEqual(p.first_name, "Ana")
		self.assertEqual(p.last_name, "Souza")
		p.insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Patient", p.name, force=True)

	def test_paciente_dob_de_formato_invalido_nao_estoura_500(self):
		"""BAIXA 2 da revisão 2026-09-02: ``paciente_dob`` mal formatado
		estourava DEPOIS do commit da conta (User já persistido), deixando um
		User órfão para trás — _montar_paciente roda depois de
		_garantir_usuario em confirmar_codigo_e_agendar. Mesmo tratamento já
		dado ao dob do adulto (_data_segura): formato inválido vira None, nunca
		500."""
		dados = dict(
			_DADOS,
			para_outra_pessoa=True,
			paciente_nome="Bebe Teste",
			paciente_cpf="52998224725",
			paciente_dob="isto-nao-e-uma-data",
			paciente_sexo="Male",
			nome_responsavel="Ana Souza",
		)
		p = verificacao._montar_paciente(dados, adulto_user="ana.nova@exemplo.com")
		self.assertIsNone(p.dob)

	def test_menor_para_si_mesmo_e_recusado_e_nao_cria_nada(self):
		"""Fix IMPORTANTE da revisão: sem para_outra_pessoa, quem se verifica
		precisa ser maior de 18 — senão viraria responsável de si mesmo."""
		antes_user = frappe.db.count("User")
		antes_pac = frappe.db.count("Patient")
		dados = dict(
			_DADOS,
			email="crianca.sozinha@exemplo.com",
			dob="2015-06-01",
			canal_verificado="email",
			destino_verificado="crianca.sozinha@exemplo.com",
		)
		token = _token()
		c = mod_codigo.emitir(token, dados)
		with self.assertRaises(frappe.ValidationError):
			verificacao.confirmar_codigo_e_agendar(
				codigo=c,
				verificacao_id=token,
				appointment_date="2030-01-10",
				appointment_time="09:00:00",
			)
		self.assertEqual(frappe.db.count("User"), antes_user)
		self.assertEqual(frappe.db.count("Patient"), antes_pac)

	def test_menor_para_outra_pessoa_e_recusado_e_nao_cria_nada(self):
		"""Item 2 da revisão 2026-09-01, mesmo teste acima mas pelo caminho
		"para outra pessoa": um menor não pode criar conta nem figurar como
		responsável de outro paciente, mesmo que o paciente informado
		(paciente_dob) seja adulto — a idade que bloqueia é a de quem está
		se cadastrando (dob), sempre."""
		antes_user = frappe.db.count("User")
		antes_pac = frappe.db.count("Patient")
		dados = dict(
			_DADOS,
			email="crianca.responsavel@exemplo.com",
			dob="2015-06-01",
			canal_verificado="email",
			destino_verificado="crianca.responsavel@exemplo.com",
			para_outra_pessoa=True,
			paciente_nome="Avó Souza",
			paciente_cpf="52998224725",
			paciente_dob="1950-01-01",
			paciente_sexo="Female",
		)
		token = _token()
		c = mod_codigo.emitir(token, dados)
		with self.assertRaises(frappe.ValidationError):
			verificacao.confirmar_codigo_e_agendar(
				codigo=c,
				verificacao_id=token,
				appointment_date="2030-01-10",
				appointment_time="09:00:00",
			)
		self.assertEqual(frappe.db.count("User"), antes_user)
		self.assertEqual(frappe.db.count("Patient"), antes_pac)

	def test_tres_filhos_geram_tres_pacientes_ligados_a_mesma_conta(self):
		"""Task 4.1 (iv) / proposal 'vários dependentes na mesma conta': o
		titular reserva para TRÊS dependentes diferentes, cada um com CPF
		próprio — três Patients distintos, todos com o mesmo ``user_id`` do
		adulto. Extensão de ``test_dois_filhos_geram_dois_pacientes`` para o
		número exato citado no cenário do delta de spec (dois já provava "não
		reusa o Patient do irmão"; três é o número do critério de aceite 5 do
		proposal e do enunciado literal da task)."""
		adulto = "ana.nova@exemplo.com"
		base = dict(
			_DADOS, para_outra_pessoa=True, paciente_dob="2019-01-01", paciente_sexo="Female"
		)

		pacientes = []
		# Revisão do CTO: CPFs PRÓPRIOS deste teste. Os que estavam aqui
		# (52998224725/16899535009/12345678909) são os mesmos de
		# ``test_dois_filhos_geram_dois_pacientes`` e de outras ~15 asserções
		# do módulo — reusá-los faz os dois testes colidirem em
		# ``UniqueValidationError`` no CPF conforme a ordem de execução.
		for nome, cpf in (
			("Joaquim Tres Souza", "30742761002"),
			("Marina Tres Souza", "31859872093"),
			("Pedro Tres Souza", "32967983071"),
		):
			p = verificacao._montar_paciente(
				dict(base, paciente_nome=nome, paciente_cpf=cpf), adulto_user=adulto
			)
			p.insert(ignore_permissions=True)
			# ``frappe.delete_doc`` cru NÃO commita, e o fluxo sob teste comita:
			# o rollback de fim-de-classe desfaz só a limpeza e ressuscita a
			# linha. Ver o docstring de ``_apagar_definitivamente``.
			self.addCleanup(_apagar_definitivamente, "Patient", p.name)
			pacientes.append(p)

		nomes = {p.name for p in pacientes}
		self.assertEqual(len(nomes), 3, "os três dependentes geram três Patients distintos")
		self.assertTrue(
			all(p.user_id == adulto for p in pacientes), "todos ligados à mesma conta do adulto"
		)


class TestRecusaPorCandidatoLegadoSemCpf(FrappeTestCase):
	"""Task 4.1 (v), change ``mesma-pessoa-um-paciente-so`` — trava o efeito
	NOVO que a rede de segurança do D2/D3 (``imunocare_clinic_ext.identidade``)
	passou a ter na loja, sem mudar nenhum código: uma reserva cujo nome e
	nascimento batem com um paciente legado sem CPF é recusada dentro de
	``Patient.insert()`` (o ``validate`` único do Patient, hook de
	``patient_hooks``), e a mensagem que chega ao cliente da loja é a
	GENÉRICA de D4 — nunca a que nomeia o candidato (essa é só para quem tem
	permissão de escrita em Patient, ex. recepção).

	``_criar_candidato_sem_cpf`` replica (não importa) o helper
	``imunocare_clinic_ext/imunocare_clinic_ext/tests/test_identidade_paciente.py:102-136``:
	depois da task 1.1 (D1), ``Patient.insert()`` NUNCA MAIS aceita um
	Patient novo sem CPF — nem sob ``ignore_mandatory`` (que anula ``reqd``
	do metadado, mas não anula hook de ``validate``). Simular em teste um
	cadastro "como os que já existiam antes desta entrega" só é possível com
	``db_insert()`` (INSERT direto, sem ``validate``/hooks —
	``frappe/model/base_document.py:548``).

	O usuário de portal (não Administrator) já é garantido pelo PRÓPRIO
	fluxo sob teste: ``confirmar_codigo_e_agendar`` chama ``_garantir_usuario``
	(que loga como o Website User recém-criado) ANTES de tentar inserir o
	Patient — então ``frappe.has_permission("Patient", "write")``, dentro do
	hook, já roda com a sessão do cliente da loja, nunca com Administrator.
	Role "Patient" (a única que ``_criar_website_user`` concede) não tem
	nenhum DocPerm em ``Patient`` (nem leitura) — confirmado em
	``healthcare/healthcare/doctype/patient/patient.json``: só System
	Manager/Physician/Laboratory User/Nursing User escrevem."""

	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		_limpar_rate_limit_confirmar_codigo()

	def tearDown(self):
		frappe.set_user("Administrator")

	def _criar_candidato_sem_cpf(self, first_name: str, last_name: str, dob: str):
		p = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": first_name,
				"last_name": last_name,
				"dob": dob,
			}
		)
		p.db_insert()
		self.addCleanup(_apagar_definitivamente, "Patient", p.name)
		return p

	def test_nome_e_nascimento_batem_com_candidato_sem_cpf_e_recusado_com_mensagem_generica(self):
		candidato = self._criar_candidato_sem_cpf(
			"Fulano D4Recusa", "Teste", "1988-04-12"
		)

		antes_pac = frappe.db.count("Patient")
		email, celular = _identidade_unica("d4.recusa")
		dados = dict(
			_DADOS,
			nome=candidato.patient_name,
			email=email,
			celular=celular,
			cpf="22233344405",  # CPF válido do próprio visitante (novo, não o do candidato)
			dob="1988-04-12",  # mesmo nascimento do candidato
			canal_verificado="email",
			destino_verificado=email,
		)
		token = _token()
		c = mod_codigo.emitir(token, dados)

		with self.assertRaises(frappe.ValidationError) as cm:
			verificacao.confirmar_codigo_e_agendar(
				codigo=c,
				verificacao_id=token,
				appointment_date="2030-01-10",
				appointment_time="09:00:00",
			)
		self.addCleanup(_apagar_definitivamente, "User", email)

		mensagem = str(cm.exception)
		self.assertNotIn(candidato.patient_name, mensagem)
		self.assertNotIn("1988-04-12", mensagem)
		self.assertNotIn("12-04-1988", mensagem)
		# Revisão do CTO: "Fale com a clínica" sozinho NÃO isola este ramo —
		# a frase aparece em 7 pontos do código, e dois wrappers de
		# ``agendamento/booking.py`` (:559, :680) produzem uma mensagem
		# genérica parecida ao engolir um erro de insert. Asserir o trecho
		# distintivo garante que o texto que chegou ao cliente é o do ramo
		# SEM permissão de ``patient_hooks.py:146-148``, e não o de um wrapper.
		self.assertIn("Precisamos confirmar alguns dados", mensagem)
		self.assertIn("Fale com a clínica", mensagem)

		# Nada gravado do lado do paciente: nem o candidato ganhou CPF, nem
		# um Patient novo nasceu.
		self.assertEqual(frappe.db.count("Patient"), antes_pac)
		self.assertFalse(frappe.db.get_value("Patient", candidato.name, "cpf"))


class TestParaOutraPessoaNaoAdotaPatientExistente(FrappeTestCase):
	"""CRÍTICO 1 da revisão 2026-09-02 — takeover de prontuário.

	Cadeia de ataque fechada aqui: um atacante pede o código com o PRÓPRIO
	CPF/contato (prova posse de si mesmo, recebe e confirma o código
	normalmente) mas com ``para_outra_pessoa=1`` e ``paciente_cpf`` = CPF de
	OUTRA pessoa (adivinhável — CPF não é segredo). Antes do fix,
	``confirmar_codigo_e_agendar`` resolvia o paciente por ``paciente_cpf``
	e adotava qualquer Patient encontrado sem ``user_id`` (todos os 12
	Patients de produção estavam nesse estado) — vinculando o prontuário da
	vítima à conta do atacante. Recusa SEMPRE que ``paciente_cpf`` encontra
	um Patient pré-existente que NÃO pertence à conta que está se
	verificando (órfão ou de outra conta) — exceto quando já é dela (ver
	``test_segunda_dose_do_mesmo_filho_e_aceita``: regressão achada no
	re-review, a 2ª dose do mesmo filho não pode ser bloqueada)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._appointment_type = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": "Teste Takeover CPF Paciente",
				"allow_booking_for": "Practitioner",
				"default_duration": 30,
			}
		).insert(ignore_permissions=True)
		cls._practitioner = frappe.get_doc(
			{
				"doctype": "Healthcare Practitioner",
				"first_name": "Praticante Teste Takeover",
				"status": "Active",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def tearDownClass(cls):
		_apagar_definitivamente("Appointment Type", cls._appointment_type.name)
		_apagar_definitivamente("Healthcare Practitioner", cls._practitioner.name)
		super().tearDownClass()

	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		_limpar_rate_limit_confirmar_codigo()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_paciente_cpf_de_patient_orfao_pre_existente_nao_e_adotado(self):
		vitima = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Vítima",
				"middle_name": "de",
				"last_name": "Alvo",
				"sex": "Female",
				"dob": "1980-01-01",
				"cpf": "52998224725",
				"mobile": "51999990000",
				"email": "vitima.alvo@exemplo.com",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Patient", vitima.name, force=True)
		self.assertFalse(vitima.user_id, "precondição: Patient órfão, igual aos 12 de produção")

		email_atacante, celular_atacante = _identidade_unica("atacante.takeover")
		dados = dict(
			_DADOS,
			email=email_atacante,
			celular=celular_atacante,
			cpf="39053344705",  # CPF do PRÓPRIO atacante — novo, provado por ele mesmo
			canal_verificado="email",
			destino_verificado=email_atacante,
			para_outra_pessoa=True,
			paciente_nome="Vítima Alvo",
			paciente_cpf="52998224725",  # CPF da vítima, adivinhado
			paciente_dob="1980-01-01",
			paciente_sexo="Female",
		)
		token = _token()
		c = mod_codigo.emitir(token, dados)
		with self.assertRaises(frappe.ValidationError):
			verificacao.confirmar_codigo_e_agendar(
				codigo=c,
				verificacao_id=token,
				appointment_date="2030-01-10",
				appointment_time="09:00:00",
			)

		# O prontuário da vítima NUNCA é vinculado à conta do atacante.
		self.assertFalse(frappe.db.get_value("Patient", vitima.name, "user_id"))
		# A checagem acontece ANTES de criar a conta do atacante — nenhum
		# rastro fica para trás de uma tentativa recusada.
		self.assertFalse(frappe.db.exists("User", email_atacante))

	def test_segunda_dose_do_mesmo_filho_e_aceita(self):
		"""Regressão achada no re-review pós-CRÍTICO 1: o caminho mais comum de
		uma clínica de vacinas é justamente ESTE — pai reserva a 1ª dose do
		filho (Patient criado com user_id = conta do pai), volta semanas
		depois DESLOGADO, marca "para outra pessoa" com o mesmo CPF do filho.
		O Patient encontrado por paciente_cpf já pertence à conta que está se
		verificando — não há nada a provar, e isto tem que funcionar."""
		email_pai, celular_pai = _identidade_unica("pai.segunda.dose")
		pai = frappe.get_doc(
			{
				"doctype": "User",
				"email": email_pai,
				"first_name": "Pai",
				"last_name": "SegundaDose",
				"send_welcome_email": 0,
				"user_type": "Website User",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", pai.name)

		filho = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Filho",
				"middle_name": "de",
				"last_name": "SegundaDose",
				"sex": "Male",
				"dob": "2020-03-01",
				"cpf": "16899535009",
				"user_id": pai.name,
				# menor de idade: patient_hooks._validate_guardian exige responsável.
				"nome_responsavel": "Pai SegundaDose",
				"cpf_responsavel": "39053344705",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		self.addCleanup(_limpar_contatos_vinculados, "Patient", filho.name)
		self.addCleanup(_apagar_definitivamente, "Patient", filho.name)

		dados = dict(
			_DADOS,
			email=email_pai,
			celular=celular_pai,
			canal_verificado="email",
			destino_verificado=email_pai,
			para_outra_pessoa=True,
			paciente_nome="Filho SegundaDose",
			paciente_cpf="16899535009",
			paciente_dob="2020-03-01",
			paciente_sexo="Male",
		)
		token = _token()
		c = mod_codigo.emitir(token, dados)
		resultado = verificacao.confirmar_codigo_e_agendar(
			codigo=c,
			verificacao_id=token,
			appointment_date="2030-01-11",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
		)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", resultado["appointment"])

		self.assertEqual(
			frappe.db.get_value("Patient Appointment", resultado["appointment"], "patient"),
			filho.name,
		)
		# user_id do filho continua o mesmo (não regravado à toa, mas
		# sobretudo: não foi bloqueado).
		self.assertEqual(frappe.db.get_value("Patient", filho.name, "user_id"), pai.name)

	def test_paciente_cpf_de_patient_de_outra_conta_continua_recusado(self):
		"""A isenção é só para "já é meu" — Patient com user_id de OUTRA conta
		continua recusado (não é a 2ª dose do mesmo filho, é outra família)."""
		email_dono, _c = _identidade_unica("dono.outra.conta")
		dono = frappe.get_doc(
			{
				"doctype": "User",
				"email": email_dono,
				"first_name": "Dono",
				"last_name": "OutraConta",
				"send_welcome_email": 0,
				"user_type": "Website User",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", dono.name)

		filho_do_dono = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Filho",
				"middle_name": "de",
				"last_name": "OutraConta",
				"sex": "Male",
				"dob": "2020-03-01",
				"cpf": "16899535009",
				"user_id": dono.name,
				# menor de idade: patient_hooks._validate_guardian exige responsável.
				"nome_responsavel": "Dono OutraConta",
				"cpf_responsavel": "39053344705",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		self.addCleanup(_limpar_contatos_vinculados, "Patient", filho_do_dono.name)
		self.addCleanup(_apagar_definitivamente, "Patient", filho_do_dono.name)

		email_atacante, celular_atacante = _identidade_unica("atacante.outra.conta")
		dados = dict(
			_DADOS,
			email=email_atacante,
			celular=celular_atacante,
			cpf="39053344705",
			canal_verificado="email",
			destino_verificado=email_atacante,
			para_outra_pessoa=True,
			paciente_nome="Filho OutraConta",
			paciente_cpf="16899535009",
			paciente_dob="2020-03-01",
			paciente_sexo="Male",
		)
		token = _token()
		c = mod_codigo.emitir(token, dados)
		with self.assertRaises(frappe.ValidationError):
			verificacao.confirmar_codigo_e_agendar(
				codigo=c,
				verificacao_id=token,
				appointment_date="2030-01-10",
				appointment_time="09:00:00",
			)

		self.assertEqual(frappe.db.get_value("Patient", filho_do_dono.name, "user_id"), dono.name)
		self.assertFalse(frappe.db.exists("User", email_atacante))

	def test_cpf_proprio_pre_existente_continua_sendo_adotado_normalmente(self):
		"""Regressão: a checagem nova é só para ``paciente_cpf``
		(``para_outra_pessoa``) — quem já tem um Patient órfão cadastrado com
		o PRÓPRIO CPF (dados["cpf"]) continua vinculando normalmente, porque
		a prova de posse aí é o próprio contato verificado (ver
		_resolver_envio)."""
		email, celular = _identidade_unica("dono.cpf.proprio")
		orfao = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Gustavo",
				"middle_name": "de",
				"last_name": "Neto",
				"sex": "Male",
				"dob": "1990-05-10",
				"cpf": "39053344705",
				"mobile": celular,
				"email": email,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_limpar_contatos_vinculados, "Patient", orfao.name)
		self.addCleanup(_apagar_definitivamente, "Patient", orfao.name)
		self.addCleanup(_apagar_definitivamente, "Customer", "Gustavo Neto")

		dados = dict(
			_DADOS,
			email=email,
			celular=celular,
			canal_verificado="email",
			destino_verificado=email,
		)
		token = _token()
		c = mod_codigo.emitir(token, dados)
		resultado = verificacao.confirmar_codigo_e_agendar(
			codigo=c,
			verificacao_id=token,
			appointment_date="2030-01-10",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
		)
		self.addCleanup(_apagar_definitivamente, "User", email)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", resultado["appointment"])

		self.assertEqual(
			frappe.db.get_value("Patient Appointment", resultado["appointment"], "patient"),
			orfao.name,
		)
		self.assertEqual(frappe.db.get_value("Patient", orfao.name, "user_id"), email)


class TestExigirAdulto(FrappeTestCase):
	"""Item 2 da revisão 2026-09-01 (fechando pela metade o fix anterior):
	quem CRIA A CONTA precisa ser maior de 18 SEMPRE — para si mesmo ou para
	outra pessoa. Antes, ``para_outra_pessoa=True`` pulava a checagem por
	completo, e um menor conseguia criar conta e figurar como responsável de
	um paciente. Regra única: a idade que importa é sempre a de ``dob``
	(quem está se verificando), nunca a de ``paciente_dob``."""

	def test_menor_de_idade_para_si_mesmo_e_recusado(self):
		dados = dict(_DADOS, dob="2015-01-01")
		with self.assertRaises(frappe.ValidationError):
			verificacao._exigir_adulto(dados)

	def test_adulto_para_si_mesmo_passa(self):
		verificacao._exigir_adulto(dict(_DADOS))  # não lança

	def test_menor_de_idade_para_outra_pessoa_tambem_e_recusado(self):
		"""O achado do item 2: sem para_outra_pessoa=True como escapatória,
		um menor não pode mais se cadastrar como responsável de ninguém —
		mesmo que o PACIENTE (paciente_dob) seja um bebê, sem relação com a
		idade de quem estaria criando a conta."""
		dados = dict(
			_DADOS,
			dob="2015-01-01",
			para_outra_pessoa=True,
			paciente_dob="2020-01-01",
		)
		with self.assertRaises(frappe.ValidationError):
			verificacao._exigir_adulto(dados)

	def test_adulto_para_outra_pessoa_passa(self):
		"""A idade que importa é a de quem verifica (dob), não a do paciente
		atendido (paciente_dob) — um bebê como paciente não bloqueia um
		adulto responsável por ele."""
		dados = dict(_DADOS, para_outra_pessoa=True, paciente_dob="2020-01-01")
		verificacao._exigir_adulto(dados)  # não lança

	def test_dob_omitido_para_si_mesmo_e_recusado(self):
		"""Item 6 da revisão 2026-09-02 (terceira rodada sobre a mesma regra):
		a checagem antiga era ``idade is not None and idade < MAIORIDADE`` —
		bastava OMITIR ``dob`` (o ``reqd`` do diálogo é só client-side) para
		``idade`` virar ``None`` e passar direto, sem provar idade nenhuma."""
		dados = dict(_DADOS)
		dados.pop("dob")
		with self.assertRaises(frappe.ValidationError):
			verificacao._exigir_adulto(dados)

	def test_dob_omitido_para_outra_pessoa_e_recusado(self):
		"""Mesmo achado, pelo caminho que o revisor descreveu como o
		contorno real: omitir ``dob`` com ``para_outra_pessoa=1``."""
		dados = dict(_DADOS, para_outra_pessoa=True, paciente_dob="2020-01-01")
		dados.pop("dob")
		with self.assertRaises(frappe.ValidationError):
			verificacao._exigir_adulto(dados)

	def test_dob_de_formato_invalido_e_recusado_sem_estourar_500(self):
		dados = dict(_DADOS, dob="isto-nao-e-uma-data")
		with self.assertRaises(frappe.ValidationError):
			verificacao._exigir_adulto(dados)


class TestUsuarioPrevisto(FrappeTestCase):
	"""``_usuario_previsto`` — prevê, SEM efeito colateral, quem
	``_garantir_usuario`` resolveria. Base da correção da regressão do
	CRÍTICO 1 (2ª dose do mesmo filho): tem que prever o MESMO valor que o
	caminho real (com efeito colateral) resolveria, senão a isenção
	divergiria do que de fato acontece."""

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_canal_email_preve_o_destino_verificado_normalizado(self):
		dados = {"canal_verificado": "email", "destino_verificado": "  Ana@Exemplo.COM  "}
		self.assertEqual(verificacao._usuario_previsto(dados), "ana@exemplo.com")

	def test_canal_whatsapp_com_celular_de_usuario_existente_preve_o_dono(self):
		email_dono, celular_dono = _identidade_unica("previsto.dono.celular")
		dono = frappe.get_doc(
			{
				"doctype": "User",
				"email": email_dono,
				"first_name": "Dono",
				"last_name": "Previsto",
				"mobile_no": celular_dono,
				"send_welcome_email": 0,
				"user_type": "Website User",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", dono.name)

		dados = {"canal_verificado": "whatsapp", "destino_verificado": celular_dono}
		self.assertEqual(verificacao._usuario_previsto(dados), dono.name)

	def test_canal_whatsapp_sem_usuario_existente_preve_o_email_digitado(self):
		_e, celular_novo = _identidade_unica("previsto.celular.novo")
		dados = {
			"canal_verificado": "whatsapp",
			"destino_verificado": celular_novo,
			"email": "Novo@Exemplo.com",
		}
		self.assertEqual(verificacao._usuario_previsto(dados), "novo@exemplo.com")

	def test_sem_canal_verificado_nao_preve_nada(self):
		self.assertIsNone(verificacao._usuario_previsto({}))

	def test_bate_com_o_resultado_real_de_garantir_usuario(self):
		"""A prova que importa: previsão e resultado real precisam ser o MESMO
		valor — senão a isenção do CRÍTICO 1 libera um caso que
		``_garantir_usuario`` resolveria diferente."""
		email, celular = _identidade_unica("previsto.bate.real")
		dados = dict(_DADOS, celular=celular, canal_verificado="email", destino_verificado=email)

		previsto = verificacao._usuario_previsto(dados)
		usuario, _criado = verificacao._garantir_usuario(dados)
		self.addCleanup(_apagar_definitivamente, "User", usuario)

		self.assertEqual(previsto, usuario)


class TestGarantirUsuarioAncoraContatoVerificado(FrappeTestCase):
	"""Fix CRÍTICO da revisão: a âncora da conta é o CONTATO VERIFICADO
	(canal_verificado/destino_verificado, gravados por solicitar_codigo em
	cima do que _resolver_envio decidiu) — nunca um campo digitado no
	formulário que ninguém provou. Antes do fix, canal="whatsapp" provava só
	o celular mas o login usava dados["email"] (não verificado), permitindo
	logar como QUALQUER conta cujo e-mail fosse digitado."""

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_canal_email_cria_e_loga_pelo_destino_verificado(self):
		email, celular = _identidade_unica("nova.conta.task5")
		dados = dict(
			_DADOS,
			celular=celular,
			canal_verificado="email",
			destino_verificado=email,
		)
		usuario, criado = verificacao._garantir_usuario(dados)
		self.addCleanup(_apagar_definitivamente, "User", usuario)

		self.assertEqual(usuario, email)
		self.assertTrue(criado)
		self.assertEqual(frappe.session.user, email)

	def test_conta_criada_pela_loja_ganha_a_role_patient(self):
		"""M1 da revisão 2026-09-02: critério de aceite 3 exige a role nativa
		"Patient" — ``Portal Settings.default_role`` é config GERAL do site
		(qualquer Website User, não só quem se cadastra pela loja) e pode
		divergir sem relação nenhuma com este fluxo."""
		email, celular = _identidade_unica("role.patient.task5")
		dados = dict(
			_DADOS,
			celular=celular,
			canal_verificado="email",
			destino_verificado=email,
		)
		usuario, criado = verificacao._garantir_usuario(dados)
		self.addCleanup(_apagar_definitivamente, "User", usuario)

		self.assertTrue(criado)
		self.assertIn("Patient", frappe.get_roles(usuario))

	def test_canal_email_de_usuario_desabilitado_e_recusado(self):
		"""Item 3 da revisão 2026-09-02: ``LoginManager.post_login`` não
		valida ``enabled`` sozinho — um ex-funcionário desabilitado cujo
		e-mail bata com o contato verificado não pode ganhar sessão pela
		loja sem senha/2FA."""
		email_desabilitado, _c = _identidade_unica("desabilitado.email.task5")
		usuario_desabilitado = frappe.get_doc(
			{
				"doctype": "User",
				"email": email_desabilitado,
				"first_name": "Ex",
				"last_name": "Funcionario",
				"send_welcome_email": 0,
				"user_type": "Website User",
				"enabled": 0,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", usuario_desabilitado.name)

		dados = dict(
			_DADOS,
			canal_verificado="email",
			destino_verificado=email_desabilitado,
		)
		usuario_antes = frappe.session.user
		with self.assertRaises(frappe.ValidationError):
			verificacao._garantir_usuario(dados)
		self.assertEqual(frappe.session.user, usuario_antes, "não pode logar em conta desabilitada")

	def test_canal_email_de_system_user_e_recusado(self):
		"""Mesmo achado, para um System User interno (existem contas de
		e-mail internas no próprio ERP) cujo e-mail bata com o contato
		verificado — nunca ganha sessão pela loja."""
		email_interno, _c = _identidade_unica("system.user.email.task5")
		interno = frappe.get_doc(
			{
				"doctype": "User",
				"email": email_interno,
				"first_name": "Interno",
				"last_name": "ERP",
				"send_welcome_email": 0,
				"enabled": 1,
				# user_type é CALCULADO por User.validate a partir de
				# has_desk_access() (ver frappe/core/doctype/user/user.py) —
				# sem role de acesso ao Desk, viraria "Website User" mesmo
				# sem passar nada explícito. Uma role real de acesso ao Desk
				# é o que efetivamente simula um System User interno.
				"roles": [{"role": "System Manager"}],
			}
		).insert(ignore_permissions=True)
		self.assertEqual(interno.user_type, "System User", "precondição do teste")
		self.addCleanup(_apagar_definitivamente, "User", interno.name)

		dados = dict(
			_DADOS,
			canal_verificado="email",
			destino_verificado=email_interno,
		)
		usuario_antes = frappe.session.user
		with self.assertRaises(frappe.ValidationError):
			verificacao._garantir_usuario(dados)
		self.assertEqual(frappe.session.user, usuario_antes, "não pode logar num System User")

	def test_canal_whatsapp_com_celular_de_usuario_desabilitado_e_recusado(self):
		"""Mesmo achado do ramo por e-mail, pelo ramo por WhatsApp: um
		celular verificado que bate com um User desabilitado não ganha
		sessão."""
		email_dono, celular_dono = _identidade_unica("desabilitado.celular.task5")
		dono = frappe.get_doc(
			{
				"doctype": "User",
				"email": email_dono,
				"first_name": "Dono",
				"last_name": "Desabilitado",
				"mobile_no": celular_dono,
				"send_welcome_email": 0,
				"user_type": "Website User",
				"enabled": 0,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", dono.name)

		dados = dict(_DADOS, canal_verificado="whatsapp", destino_verificado=celular_dono)
		usuario_antes = frappe.session.user
		with self.assertRaises(frappe.ValidationError):
			verificacao._garantir_usuario(dados)
		self.assertEqual(frappe.session.user, usuario_antes, "não pode logar em conta desabilitada")

	def test_canal_whatsapp_com_celular_de_system_user_e_recusado(self):
		email_interno, celular_interno = _identidade_unica("system.user.celular.task5")
		interno = frappe.get_doc(
			{
				"doctype": "User",
				"email": email_interno,
				"first_name": "Interno",
				"last_name": "ERP Celular",
				"mobile_no": celular_interno,
				"send_welcome_email": 0,
				"enabled": 1,
				# ver comentário equivalente no teste por e-mail acima.
				"roles": [{"role": "System Manager"}],
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", interno.name)
		self.assertEqual(interno.user_type, "System User", "precondição do teste")

		dados = dict(_DADOS, canal_verificado="whatsapp", destino_verificado=celular_interno)
		usuario_antes = frappe.session.user
		with self.assertRaises(frappe.ValidationError):
			verificacao._garantir_usuario(dados)
		self.assertEqual(frappe.session.user, usuario_antes, "não pode logar num System User")

	def test_canal_whatsapp_com_celular_de_usuario_existente_loga_na_conta_certa(self):
		email_dono, celular_dono = _identidade_unica("dono.celular.task5")
		dono = frappe.get_doc(
			{
				"doctype": "User",
				"email": email_dono,
				"first_name": "Dono",
				"last_name": "Celular",
				"mobile_no": celular_dono,
				"send_welcome_email": 0,
				"user_type": "Website User",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", dono.name)

		email_digitado, _celular_nao_usado = _identidade_unica("nao.deveria.importar")
		dados = dict(
			_DADOS,
			canal_verificado="whatsapp",
			destino_verificado=celular_dono,
			# o e-mail digitado é de outra pessoa/inexistente — não pode importar
			email=email_digitado,
		)
		usuario, criado = verificacao._garantir_usuario(dados)

		self.assertEqual(usuario, dono.name)
		self.assertFalse(criado)
		self.assertEqual(frappe.session.user, dono.name)
		self.assertFalse(frappe.db.exists("User", email_digitado))

	def test_canal_whatsapp_com_email_digitado_de_terceiro_nao_loga_na_conta_dele(self):
		"""O achado CRÍTICO: sem esta trava, quem prova controlar o próprio
		WhatsApp digitava o e-mail de QUALQUER outra pessoa — inclusive um
		System User interno (user_type default) — e saía logado na conta
		dela, porque login_as não checa posse de nada."""
		email_terceiro, _celular_terceiro = _identidade_unica("vitima.interna.task5")
		terceiro = frappe.get_doc(
			{
				"doctype": "User",
				"email": email_terceiro,
				"first_name": "Vítima",
				"last_name": "Interna",
				"send_welcome_email": 0,
				"enabled": 1,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", terceiro.name)

		_email_nao_usado, celular_novo = _identidade_unica("nao.usado")
		dados = dict(
			_DADOS,
			canal_verificado="whatsapp",
			destino_verificado=celular_novo,  # celular novo: não bate com o terceiro
			email=email_terceiro,  # digitado, NUNCA verificado
		)
		usuario_antes = frappe.session.user
		with self.assertRaises(frappe.ValidationError):
			verificacao._garantir_usuario(dados)

		self.assertEqual(frappe.session.user, usuario_antes, "não pode logar em conta alheia")
		# a "vítima" não ganhou celular nenhum — nada nela foi tocado
		self.assertFalse(frappe.db.get_value("User", terceiro.name, "mobile_no"))


def _montar_login_manager_de_verdade():
	"""T1 da revisão 2026-09-02: até aqui, NENHUM teste deste módulo exercitava
	``_logar`` pelo ramo de PRODUÇÃO (``login_manager.login_as``) — fora de
	um request de verdade, ``frappe.local.login_manager`` nunca existe, e
	``_logar`` sempre caía no fallback ``frappe.set_user`` (ver ``_logar``).
	Isso deixava o caminho que grava sessão/cookie de verdade sem cobertura
	nenhuma.

	Monta o MÍNIMO de contexto real para que um ``frappe.auth.LoginManager``
	de verdade (não mock) rode ``login_as`` até o fim — ``object.__new__``
	pula só o ``__init__`` (que espera ``frappe.local.request.path``/``cmd``
	de um HTTP request de login de verdade, que não é o caso aqui); o
	método ``login_as``/``post_login`` que importa roda 100% real."""
	frappe.local.request = frappe._dict(method="POST", path="/", cmd=None, cookies={})
	frappe.local.cookie_manager = frappe.auth.CookieManager()
	lm = object.__new__(frappe.auth.LoginManager)
	lm.user = None
	lm.info = None
	lm.full_name = None
	lm.user_type = None
	frappe.local.login_manager = lm
	return lm


class TestLogarUsaLoginManagerDeVerdadeQuandoPresente(FrappeTestCase):
	"""Prova, com um ``LoginManager`` REAL (não ``Mock``/``patch``), que
	``_garantir_usuario`` grava sessão/cookie de verdade quando roda dentro
	de um request — o caminho que a produção usa de fato, nunca exercitado
	pelos demais testes deste módulo (que rodam fora de request e sempre
	caem no fallback ``frappe.set_user``, suficiente para testar o resto
	da lógica, mas não este ramo específico)."""

	def setUp(self):
		self._login_manager_antes = getattr(frappe.local, "login_manager", None)
		self._request_antes = getattr(frappe.local, "request", None)
		self._cookie_manager_antes = getattr(frappe.local, "cookie_manager", None)
		_limpar_rate_limit_confirmar_codigo()

	def tearDown(self):
		frappe.local.login_manager = self._login_manager_antes
		frappe.local.request = self._request_antes
		frappe.local.cookie_manager = self._cookie_manager_antes
		frappe.set_user("Administrator")

	def test_conta_nova_por_email_grava_sessao_e_cookie_pelo_login_manager_real(self):
		_montar_login_manager_de_verdade()
		email, celular = _identidade_unica("login.manager.real")
		dados = dict(_DADOS, celular=celular, canal_verificado="email", destino_verificado=email)

		usuario, criado = verificacao._garantir_usuario(dados)
		self.addCleanup(_apagar_definitivamente, "User", usuario)

		self.assertTrue(criado)
		self.assertEqual(frappe.session.user, email)
		# Só quem passou por ``login_manager.login_as`` de verdade chega em
		# ``set_user_info``, que grava o cookie "system_user" — o fallback
		# ``frappe.set_user`` nunca toca ``cookie_manager``. Prova indireta
		# de que rodamos o ramo de PRODUÇÃO, não o de teste/console.
		self.assertIn("system_user", frappe.local.cookie_manager.cookies)
		self.assertEqual(frappe.local.cookie_manager.cookies["system_user"]["value"], "no")
		# sid de sessão de verdade, gravado pela Session nativa.
		self.assertTrue(frappe.session.sid)
		self.assertNotEqual(frappe.session.sid, "Guest")


class TestConfirmarCodigoEAgendarFimAFim(FrappeTestCase):
	"""Fecha a lacuna de spec da revisão: prova o critério de aceite 4 pelo
	ENDPOINT inteiro (não só por _montar_paciente isolada). Dois filhos do
	mesmo adulto, cada um confirmado com seu próprio código, geram dois
	Patient distintos — e cada Patient Appointment aponta para o filho
	certo, nunca para o que _resolver_paciente escolheria ao acaso."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Os Appointment Type já cadastrados no bench são allow_booking_for
		# "Department" (curadoria pendente, fora do escopo desta task) — o
		# fluxo da loja exige "Practitioner". Fixture próprio para não
		# depender de dado de ambiente.
		cls._appointment_type = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": "E2E Teste Task5 Reserva Visitante",
				"allow_booking_for": "Practitioner",
				"default_duration": 30,
			}
		).insert(ignore_permissions=True)
		# ``employee`` é reqd por Property Setter do imunocare_clinic_ext,
		# mas há Practitioner ativo em produção sem employee vinculado —
		# ignore_mandatory reproduz esse estado real sem depender de
		# Employee/Company de teste.
		cls._practitioner = frappe.get_doc(
			{
				"doctype": "Healthcare Practitioner",
				"first_name": "Praticante Teste E2E Task5",
				"status": "Active",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def tearDownClass(cls):
		# Delete + commit: uma reserva bem-sucedida no meio da classe pode ter
		# comitado a transação (ver ``_apagar_definitivamente``) — sem commitar
		# aqui também, o rollback de fim-de-classe desfaz só ESTA limpeza e
		# ressuscita os fixtures.
		_apagar_definitivamente("Appointment Type", cls._appointment_type.name)
		_apagar_definitivamente("Healthcare Practitioner", cls._practitioner.name)
		super().tearDownClass()

	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		_limpar_rate_limit_confirmar_codigo()

	def tearDown(self):
		frappe.set_user("Administrator")

	def _confirmar(self, dados, appointment_time):
		token = _token()
		c = mod_codigo.emitir(token, dados)
		return verificacao.confirmar_codigo_e_agendar(
			codigo=c,
			verificacao_id=token,
			appointment_date="2030-02-01",
			appointment_time=appointment_time,
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
		)

	def test_dois_filhos_geram_dois_agendamentos_no_paciente_certo(self):
		# E-mail/celular únicos por execução: o Frappe compartilha um Contact
		# entre Patient/Customer/User pela mesma email_id (ver
		# _identidade_unica) — reusar um valor fixo entre execuções do
		# módulo esbarraria num Contact órfão de uma rodada anterior.
		adulto_email, adulto_celular = _identidade_unica("ana.e2e.task5")
		base = dict(
			_DADOS,
			email=adulto_email,
			celular=adulto_celular,
			canal_verificado="email",
			destino_verificado=adulto_email,
			para_outra_pessoa=True,
			paciente_dob="2019-01-01",
			paciente_sexo="Female",
		)

		r1 = self._confirmar(
			dict(base, paciente_nome="Joaquim Souza", paciente_cpf="52998224725"),
			"09:00:00",
		)
		# Delete + commit (ver _apagar_definitivamente): confirmar_codigo_e_agendar
		# comita ao garantir o usuário (login_as precisa da sessão gravada) — o
		# rollback de fim-de-classe sozinho ressuscitaria o que só a limpeza
		# desfez, nunca o que já virou permanente.
		self.addCleanup(_apagar_definitivamente, "User", adulto_email)
		self.assertTrue(r1["conta_criada"], "primeira reserva cria a conta do adulto")

		r2 = self._confirmar(
			dict(base, paciente_nome="Marina Souza", paciente_cpf="16899535009"),
			"10:00:00",
		)
		self.assertFalse(r2["conta_criada"], "segunda reserva reaproveita a conta já criada")

		self.addCleanup(_apagar_definitivamente, "Patient Appointment", r1["appointment"])
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", r2["appointment"])

		pac1 = frappe.db.get_value("Patient Appointment", r1["appointment"], "patient")
		pac2 = frappe.db.get_value("Patient Appointment", r2["appointment"], "patient")
		self.addCleanup(_limpar_contatos_vinculados, "Patient", pac1)
		self.addCleanup(_limpar_contatos_vinculados, "Patient", pac2)
		self.addCleanup(_apagar_definitivamente, "Patient", pac1)
		self.addCleanup(_apagar_definitivamente, "Patient", pac2)
		# create_customer (hook nativo do Healthcare, Patient.on_update) cria
		# um Customer de mesmo nome — órfão se não limpar (Patient.name aqui
		# é sempre "<primeiro> <último>", mesmo valor do Customer).
		self.addCleanup(_apagar_definitivamente, "Customer", "Joaquim Souza")
		self.addCleanup(_apagar_definitivamente, "Customer", "Marina Souza")

		self.assertNotEqual(pac1, pac2, "o segundo filho não pode reusar o Patient do primeiro")
		self.assertEqual(frappe.db.get_value("Patient", pac1, "first_name"), "Joaquim")
		self.assertEqual(frappe.db.get_value("Patient", pac2, "first_name"), "Marina")
		self.assertEqual(
			frappe.db.get_value("Patient", pac1, "user_id"),
			frappe.db.get_value("Patient", pac2, "user_id"),
			"os dois pendurados na mesma conta do adulto",
		)

	def test_solicitar_codigo_seguido_de_confirmar_agenda_de_ponta_a_ponta(self):
		"""Item 3 da revisão 2026-09-01: até aqui, TODO teste de
		``confirmar_codigo_e_agendar`` ancorava chamando ``mod_codigo.emitir``
		direto (ver ``_confirmar`` acima) — pulando o endpoint
		``solicitar_codigo`` por completo. A costura entre os dois endpoints
		(o ``verificacao_id`` que um devolve e o outro exige de volta —
		exatamente o que a correção do token opaco criou) nunca era
		exercitada por um teste. Este chama os DOIS endpoints públicos em
		sequência, como o navegador faz de verdade: pede o código de
		verdade (envio mockado, sem rede), captura o ``verificacao_id`` do
		retorno, e confirma com ele."""
		# Esta classe só reseta o balde de confirmar_codigo_e_agendar no
		# setUp (ver acima) — solicitar_codigo é uma chamada NOVA aqui, e o
		# balde é compartilhado por IP entre TODAS as classes deste módulo;
		# reset explícito para este teste não depender da ordem de execução
		# das classes vizinhas.
		_limpar_rate_limit_solicitar_codigo()
		email, celular = _identidade_unica("ciclo.real.task3")
		dados = dict(_DADOS, email=email, celular=celular)

		codigos_enviados = []
		with (
			patch.object(
				verificacao.canais, "disponiveis", return_value={"email": True, "whatsapp": False}
			),
			patch(
				"imunocare_ecommerce.conta.canais.enviar",
				side_effect=lambda canal, destino, codigo, nome: codigos_enviados.append(codigo),
			),
		):
			resposta = verificacao.solicitar_codigo("email", dados)

		self.assertEqual(len(codigos_enviados), 1)
		self.assertIn("verificacao_id", resposta)

		resultado = verificacao.confirmar_codigo_e_agendar(
			codigo=codigos_enviados[0],
			verificacao_id=resposta["verificacao_id"],
			appointment_date="2030-02-15",
			appointment_time="11:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
		)
		self.addCleanup(_apagar_definitivamente, "User", email)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", resultado["appointment"])

		paciente = frappe.db.get_value("Patient Appointment", resultado["appointment"], "patient")
		self.addCleanup(_limpar_contatos_vinculados, "Patient", paciente)
		self.addCleanup(_apagar_definitivamente, "Patient", paciente)
		# create_customer (hook nativo do Healthcare) cria um Customer de
		# mesmo nome do Patient — órfão se não limpar.
		self.addCleanup(_apagar_definitivamente, "Customer", paciente)

		self.assertTrue(resultado["conta_criada"])
		self.assertEqual(resultado["usuario"], email)
		self.assertEqual(frappe.session.user, email)

		# A verificação da PRIMEIRA emissão foi consumida — confirmar de
		# novo com o mesmo par código/token tem que ser recusado (prova que
		# passamos pelo Redis de verdade, não por um atalho de teste).
		with self.assertRaises(mod_codigo.CodigoInvalido):
			mod_codigo.conferir(resposta["verificacao_id"], codigos_enviados[0])


class TestIsolamentoEntreVisitantesAnonimosPorToken(FrappeTestCase):
	"""Prova o defeito CRÍTICO (comprovado por HTTP, não hipótese):
	``frappe.session.sid`` vale a MESMA string literal ("Guest") para
	QUALQUER visitante anônimo. Usá-lo como chave no Redis fazia dois
	visitantes DIFERENTES dividirem UMA ÚNICA chave — o segundo a pedir
	código apagava o do primeiro (``codigo.emitir`` faz DELETE+HSET antes de
	regravar), e a pessoa que pediu primeiro via "Código incorreto" mesmo
	digitando certo.

	T2 da revisão 2026-09-02: apesar do nome sugerir uma corrida, este teste
	NÃO exercita concorrência de verdade (as duas chamadas rodam em
	SEQUÊNCIA, no mesmo thread) — ele prova ISOLAMENTO por token (a chave de
	cada verificação é o ``verificacao_id`` opaco, nunca o sid compartilhado
	entre visitantes), o que já basta para reproduzir e fechar o incidente
	relatado (a ordem "Ana pede -> Bruno pede -> Ana confirma" nem precisa de
	paralelismo real para colidir na chave antiga).

	Sem sid nenhum aqui de propósito: os testes deste módulo rodam fora de
	um request de verdade, onde ``frappe.session.sid`` vale sempre
	'Administrator' — um valor FIXO que mascararia justamente o bug (dois
	pedidos em sequência cairiam na mesma chave por acidente de ambiente de
	teste, não pela causa real). Este teste passa pelos DOIS endpoints
	públicos (``solicitar_codigo`` + ``confirmar_codigo_e_agendar``), com o
	token opaco (``verificacao_id``) que cada um devolve/recebe — a mesma
	superfície que o navegador do visitante usa. Tem que FALHAR no código
	antigo (chave = sid) e passar no novo (chave = token por verificação)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._appointment_type = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": "E2E Concorrencia Reserva Visitante",
				"allow_booking_for": "Practitioner",
				"default_duration": 30,
			}
		).insert(ignore_permissions=True)
		cls._practitioner = frappe.get_doc(
			{
				"doctype": "Healthcare Practitioner",
				"first_name": "Praticante Teste Concorrencia",
				"status": "Active",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def tearDownClass(cls):
		_apagar_definitivamente("Appointment Type", cls._appointment_type.name)
		_apagar_definitivamente("Healthcare Practitioner", cls._practitioner.name)
		super().tearDownClass()

	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		_limpar_rate_limit_solicitar_codigo()
		_limpar_rate_limit_confirmar_codigo()

		# Precondição: canal e-mail disponível (mesmo padrão de
		# TestSolicitarCodigo), e_mail_id próprio para não colidir com o
		# Email Account de outra classe deste módulo.
		self._conta_email = frappe.get_doc(
			{
				"doctype": "Email Account",
				"email_id": "verificacao-concorrencia@exemplo.com",
				"enable_outgoing": 1,
				"default_outgoing": 1,
				"smtp_server": "127.0.0.1",
				"awaiting_password": 1,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(
			frappe.delete_doc,
			"Email Account",
			self._conta_email.name,
			force=True,
			ignore_permissions=True,
		)

		# Nenhum teste toca a rede: captura o código em claro pelo argumento
		# que canais.enviar receberia de verdade — é a única forma de saber
		# o código sem ele nunca aparecer na resposta HTTP (ver codigo.py).
		self._codigos_enviados = []
		patcher = patch(
			"imunocare_ecommerce.conta.canais.enviar",
			side_effect=lambda canal, destino, codigo, nome: self._codigos_enviados.append(codigo),
		)
		self.addCleanup(patcher.stop)
		patcher.start()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_dois_visitantes_pedem_codigo_em_sequencia_isolados_por_token(self):
		email_ana, celular_ana = _identidade_unica("ana.concorrencia")
		email_bruno, celular_bruno = _identidade_unica("bruno.concorrencia")

		dados_ana = dict(
			_DADOS,
			nome="Ana Concorrência",
			email=email_ana,
			celular=celular_ana,
			cpf="39053344705",
			sexo="Female",
		)
		dados_bruno = dict(
			_DADOS,
			nome="Bruno Concorrência",
			email=email_bruno,
			celular=celular_bruno,
			cpf="52998224725",
			sexo="Male",
		)

		# Ana pede primeiro; Bruno pede DEPOIS, exatamente a ordem do
		# incidente relatado ("Ana pede o código -> Bruno pede o código ->
		# Ana digita o dela -> código incorreto").
		r_ana = verificacao.solicitar_codigo("email", dados_ana)
		r_bruno = verificacao.solicitar_codigo("email", dados_bruno)

		# O CERNE do fix: dois pedidos em sequência recebem tokens
		# DIFERENTES. No código antigo os dois caíam na MESMA chave
		# (frappe.session.sid == "Guest" para qualquer anônimo) e o pedido
		# de Bruno apagava o de Ana.
		self.assertIn("verificacao_id", r_ana)
		self.assertIn("verificacao_id", r_bruno)
		self.assertNotEqual(r_ana["verificacao_id"], r_bruno["verificacao_id"])

		self.assertEqual(len(self._codigos_enviados), 2)
		codigo_ana, codigo_bruno = self._codigos_enviados

		# Ana confirma com O DELA (pedido primeiro, código emitido primeiro)
		# DEPOIS que Bruno já pediu o dele — no bug antigo isto já bastava
		# para "Código incorreto" ou pior, confirmar com os dados de Bruno.
		resultado_ana = verificacao.confirmar_codigo_e_agendar(
			codigo=codigo_ana,
			verificacao_id=r_ana["verificacao_id"],
			appointment_date="2030-03-01",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
		)
		self.addCleanup(_apagar_definitivamente, "User", email_ana)

		resultado_bruno = verificacao.confirmar_codigo_e_agendar(
			codigo=codigo_bruno,
			verificacao_id=r_bruno["verificacao_id"],
			appointment_date="2030-03-01",
			appointment_time="10:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
		)
		self.addCleanup(_apagar_definitivamente, "User", email_bruno)

		self.addCleanup(_apagar_definitivamente, "Patient Appointment", resultado_ana["appointment"])
		self.addCleanup(
			_apagar_definitivamente, "Patient Appointment", resultado_bruno["appointment"]
		)

		pac_ana = frappe.db.get_value("Patient Appointment", resultado_ana["appointment"], "patient")
		pac_bruno = frappe.db.get_value(
			"Patient Appointment", resultado_bruno["appointment"], "patient"
		)
		self.addCleanup(_limpar_contatos_vinculados, "Patient", pac_ana)
		self.addCleanup(_limpar_contatos_vinculados, "Patient", pac_bruno)
		self.addCleanup(_apagar_definitivamente, "Patient", pac_ana)
		self.addCleanup(_apagar_definitivamente, "Patient", pac_bruno)
		# create_customer (hook nativo do Healthcare) cria um Customer de
		# mesmo nome do Patient — órfão se não limpar.
		self.addCleanup(_apagar_definitivamente, "Customer", "Ana Concorrência")
		self.addCleanup(_apagar_definitivamente, "Customer", "Bruno Concorrência")

		# Prova final de isolamento: cada um confirmou com o PRÓPRIO
		# código/token e caiu no PRÓPRIO cadastro — nenhum viu dado do outro.
		self.assertNotEqual(pac_ana, pac_bruno)
		self.assertEqual(frappe.db.get_value("Patient", pac_ana, "first_name"), "Ana")
		self.assertEqual(frappe.db.get_value("Patient", pac_bruno, "first_name"), "Bruno")
		self.assertNotEqual(resultado_ana["appointment"], resultado_bruno["appointment"])

	def test_verificacao_id_ausente_ou_invalido_e_recusado_com_mensagem_generica(self):
		"""Ausente, vazio, tipo errado ou desconhecido — SEMPRE a mesma
		recusa genérica de código expirado, nunca revelando a diferença
		entre "token inválido" e "código expirado de verdade"."""
		for valor_invalido in (None, "", "token-que-nunca-existiu", 123, ["a"], {"x": 1}):
			with self.subTest(valor_invalido=valor_invalido):
				with self.assertRaises(mod_codigo.CodigoInvalido):
					verificacao.confirmar_codigo_e_agendar(
						codigo="000000",
						verificacao_id=valor_invalido,
						appointment_date="2030-03-01",
						appointment_time="09:00:00",
					)

	def test_verificacao_id_omitido_e_recusado(self):
		"""Nem chamado (default None do parâmetro) — mesmo caminho do teste
		acima, mas sem passar o argumento, para provar que o default do
		endpoint também é seguro."""
		with self.assertRaises(mod_codigo.CodigoInvalido):
			verificacao.confirmar_codigo_e_agendar(
				codigo="000000",
				appointment_date="2030-03-01",
				appointment_time="09:00:00",
			)


class TestRegressaoCriarAgendamento(FrappeTestCase):
	def test_criar_agendamento_continua_recusando_guest(self):
		"""A porta de entrada do visitante é a função nova, não esta."""
		from imunocare_ecommerce.agendamento.booking import criar_agendamento

		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		with self.assertRaises(frappe.PermissionError):
			criar_agendamento(appointment_date="2030-01-10", appointment_time="09:00:00")


class TestDomiciliarRecusadoSemConsumirCodigo(FrappeTestCase):
	"""Decisão 4 de taxa-domiciliar-na-reserva: a recusa vem antes de conferir()."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from imunocare_ecommerce.tests.test_booking import produto_agendavel

		cls.sem_chave = produto_agendavel("TESTE-DOM-VISIT", 0)

	def setUp(self):
		from imunocare_ecommerce.tests.test_booking import ligar_domiciliar

		ligar_domiciliar(self)
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		for metodo in ("confirmar_codigo_e_agendar", "confirmar_codigo_e_vincular_logado"):
			frappe.cache.delete(frappe.cache.make_key(f"imun_rl:imunocare_ecommerce.conta.verificacao.{metodo}:{_IP_TESTE}"))
		self.addCleanup(frappe.set_user, frappe.session.user)

	def _recusa_e_codigo_continua_valido(self, funcao):
		token = _token()
		c = mod_codigo.emitir(token, {"cpf": "39053344705"})
		with self.assertRaisesRegex(frappe.ValidationError, "não tem atendimento em casa"):
			funcao(codigo=c, verificacao_id=token, appointment_date="2030-07-01", appointment_time="09:00:00",
				item_code=self.sem_chave, modalidade="Domiciliar")
		self.assertEqual(mod_codigo.conferir(token, c)["cpf"], "39053344705")

	def test_visitante_novo(self):
		frappe.set_user("Guest")
		self._recusa_e_codigo_continua_valido(verificacao.confirmar_codigo_e_agendar)

	def test_logado_que_vincula(self):
		self._recusa_e_codigo_continua_valido(verificacao.confirmar_codigo_e_vincular_logado)


class TestConfirmarCodigoEVincularLogado(FrappeTestCase):
	"""Tarefa B do spec 2026-09-03-cadastro-paciente-portal-e-colisao-cpf.md —
	o "lado B" do fluxo de colisão de CPF: ``agendamento.booking.criar_agendamento``
	detecta a colisão e devolve ``precisa_verificacao`` (ver test_booking.py,
	``TestColisaoCPFUsuarioLogado``); esta classe cobre o passo seguinte, que
	de fato vincula o Patient órfão à conta JÁ LOGADA depois do código certo
	— NUNCA cria User novo, NUNCA reloga (diferente do guest,
	``confirmar_codigo_e_agendar``)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._appointment_type = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": "Teste Vincular Logado",
				"allow_booking_for": "Practitioner",
				"default_duration": 30,
			}
		).insert(ignore_permissions=True)
		cls._practitioner = frappe.get_doc(
			{
				"doctype": "Healthcare Practitioner",
				"first_name": "Praticante Teste Vincular Logado",
				"status": "Active",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def tearDownClass(cls):
		_apagar_definitivamente("Appointment Type", cls._appointment_type.name)
		_apagar_definitivamente("Healthcare Practitioner", cls._practitioner.name)
		super().tearDownClass()

	def setUp(self):
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = _IP_TESTE
		chave = frappe.cache.make_key(
			"imun_rl:imunocare_ecommerce.conta.verificacao.confirmar_codigo_e_vincular_logado:"
			f"{_IP_TESTE}"
		)
		frappe.cache.delete(chave)
		self._usuario_antes = frappe.session.user

	def tearDown(self):
		frappe.set_user(self._usuario_antes)

	def _novo_website_user(self, prefixo: str) -> str:
		email, _c = _identidade_unica(prefixo)
		u = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Teste",
				"last_name": prefixo,
				"send_welcome_email": 0,
				"user_type": "Website User",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", u.name)
		return u.name

	def _novo_patient_orfao(self, prefixo: str, cpf: str):
		p = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": prefixo,
				"middle_name": "de",
				"last_name": "Teste",
				"sex": "Male",
				"dob": "1985-01-01",
				"cpf": cpf,
				"mobile": "51988990000",
				"email": f"{prefixo.lower()}.{frappe.generate_hash(length=6)}@exemplo.com",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "Patient", p.name)
		return p

	def test_vincula_patient_orfao_a_conta_logada_e_conclui_o_agendamento(self):
		orfao = self._novo_patient_orfao("VinculoOrfao", "39053344705")
		usuario = self._novo_website_user("vinculo.logado")
		frappe.set_user(usuario)

		token = _token()
		c = mod_codigo.emitir(token, {"cpf": "39053344705"})

		resultado = verificacao.confirmar_codigo_e_vincular_logado(
			codigo=c,
			verificacao_id=token,
			appointment_date="2030-07-01",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
		)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", resultado["appointment"])

		self.assertTrue(resultado.get("vinculado"))
		self.assertEqual(
			frappe.db.get_value("Patient Appointment", resultado["appointment"], "patient"),
			orfao.name,
		)
		self.assertEqual(frappe.db.get_value("Patient", orfao.name, "user_id"), usuario)
		# Nunca cria/troca a sessão — a conta já estava logada antes de chamar.
		self.assertEqual(frappe.session.user, usuario)

	def test_codigo_errado_nao_vincula_nada(self):
		orfao = self._novo_patient_orfao("VinculoCodigoErrado", "52998224725")
		usuario = self._novo_website_user("vinculo.codigo.errado")
		frappe.set_user(usuario)

		token = _token()
		mod_codigo.emitir(token, {"cpf": "52998224725"})

		with self.assertRaises(mod_codigo.CodigoInvalido):
			verificacao.confirmar_codigo_e_vincular_logado(
				codigo="000000",
				verificacao_id=token,
				appointment_date="2030-07-02",
				appointment_time="09:00:00",
			)
		self.assertFalse(frappe.db.get_value("Patient", orfao.name, "user_id"))

	def test_nunca_vincula_patient_que_ja_pertence_a_outra_conta_mesmo_com_codigo_certo(self):
		"""Defesa em profundidade (Tarefa C): mesmo que
		``agendamento.booking.criar_agendamento`` já tenha barrado a colisão
		de CPF de terceiro ANTES de oferecer verificação nenhuma, esta função
		reconfirma a trava — o estado pode ter mudado entre solicitar e
		confirmar o código (ex.: outra aba vinculou o Patient a outra conta
		nesse meio-tempo). Nunca um takeover, mesmo com o código certo."""
		dono = self._novo_website_user("vinculo.dono")
		patient_do_dono = self._novo_patient_orfao("VinculoDeOutro", "16899535009")
		frappe.db.set_value("Patient", patient_do_dono.name, "user_id", dono, update_modified=False)

		atacante = self._novo_website_user("vinculo.atacante")
		frappe.set_user(atacante)

		token = _token()
		c = mod_codigo.emitir(token, {"cpf": "16899535009"})

		with self.assertRaises(frappe.ValidationError):
			verificacao.confirmar_codigo_e_vincular_logado(
				codigo=c,
				verificacao_id=token,
				appointment_date="2030-07-03",
				appointment_time="09:00:00",
			)

		self.assertEqual(
			frappe.db.get_value("Patient", patient_do_dono.name, "user_id"), dono
		)

	def test_guest_e_recusado(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			verificacao.confirmar_codigo_e_vincular_logado(
				codigo="000000",
				verificacao_id="qualquer",
				appointment_date="2030-07-04",
				appointment_time="09:00:00",
			)
