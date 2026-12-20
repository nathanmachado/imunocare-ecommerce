"""Cobertura do fix crítico 2026-09-01 — ``info_agendamento``/``info_agendamento_tipo``
passam a devolver ``time_zone``/``date_format``/``time_format`` para o JS
(``imun_garantir_boot_datas``, ``public/js/agendamento.js``) preencher o boot
ANTES de montar qualquer ``frappe.ui.Dialog`` com campo Date — sem isso o
diálogo de agendamento nem abria (``Cannot read properties of undefined
(reading 'time_zone')``), no bench e em produção, para visitante e logado.
"""

from unittest.mock import patch

import frappe
from frappe import _
from frappe.tests.utils import FrappeTestCase

from imunocare_ecommerce.agendamento import booking
from imunocare_ecommerce.agendamento import domiciliar
from imunocare_ecommerce.tests.utils_disponibilidade import apagar_insumo, ligar_insumo, servico_com_saldo, website_item_publicado


def _apagar_definitivamente(doctype: str, name: str) -> None:
	# Delete + commit: mesmo padrão de test_conta_verificacao.py — sem
	# commitar aqui, o rollback de fim-de-teste do FrappeTestCase desfaz só
	# a exclusão e ressuscita o fixture para a próxima classe.
	if frappe.db.exists(doctype, name):
		frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
		frappe.db.commit()


class TestResolverPacienteNaoAdotaOrfaoPorNomeInformado(FrappeTestCase):
	"""CRÍTICO 2 da revisão 2026-09-02 — adoção de Patient órfão por nome
	adivinhável.

	``criar_agendamento`` é ``@frappe.whitelist()`` (não ``allow_guest``,
	mas QUALQUER Website User autenticado pode chamá-la direto, fora do
	fluxo da loja) e aceitava um ``patient`` informado pelo cliente,
	adotando-o para a sessão sempre que aquele Patient não tivesse
	``user_id`` — o nome (``HLC-PAT-AAAA-#####``) é enumerável, e "sem
	user_id" não é prova de posse nenhuma (era o estado de TODOS os 12
	Patients de produção). Fix: um ``patient`` explícito só é aceito se JÁ
	pertencer à sessão atual."""

	def setUp(self):
		self._usuario_antes = frappe.session.user

	def tearDown(self):
		frappe.set_user(self._usuario_antes)

	def _novo_website_user(self, prefixo: str):
		email = f"{prefixo}.{frappe.generate_hash(length=6)}@exemplo.com"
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

	def _novo_patient_orfao(self, prefixo: str, user_id: str | None = None):
		"""Sem CPF, de propósito: reproduz o estado real dos Patients órfãos
		de produção. Achado durante a task 4.1 de ``mesma-pessoa-um-paciente-so``:
		desde a 1.1 (D1), ``Patient.insert()`` recusa QUALQUER Patient novo
		sem CPF, mesmo sob ``ignore_mandatory`` (que anula só o ``reqd`` do
		metadado, não o hook de ``validate``) — por isso ``db_insert()``
		(INSERT direto, sem ``validate``/hooks) é o único jeito honesto de
		simular em teste um registro que já existia ANTES da regra nova.
		Mesmo padrão de
		``imunocare_clinic_ext/imunocare_clinic_ext/tests/test_identidade_paciente.py:102-136``
		(``_criar_candidato_sem_cpf``)."""
		p = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": prefixo,
				"middle_name": "de",
				"last_name": "Teste",
				"sex": "Male",
				"dob": "1990-01-01",
				"user_id": user_id,
			}
		)
		p.db_insert()
		self.addCleanup(_apagar_definitivamente, "Patient", p.name)
		return p

	def test_patient_orfao_informado_pelo_cliente_e_recusado_e_nao_e_adotado(self):
		vitima = self._novo_patient_orfao("VitimaOrfao")
		self.assertFalse(vitima.user_id, "precondição: órfão, igual aos 12 de produção")

		atacante = self._novo_website_user("atacante.booking")
		frappe.set_user(atacante)

		with self.assertRaises(frappe.ValidationError):
			booking._resolver_paciente(vitima.name, None)

		# nunca adota — user_id continua vazio, não vira o do atacante.
		self.assertFalse(frappe.db.get_value("Patient", vitima.name, "user_id"))

	def test_patient_de_outra_conta_continua_recusado(self):
		"""Regressão: Patient já vinculado a OUTRA conta (não órfão) já era
		recusado antes deste fix — continua sendo."""
		dono = self._novo_website_user("dono.booking")
		patient_do_dono = self._novo_patient_orfao("PatientDoDono", user_id=dono)

		outro = self._novo_website_user("outro.booking")
		frappe.set_user(outro)

		with self.assertRaises(frappe.ValidationError):
			booking._resolver_paciente(patient_do_dono.name, None)

	def test_patient_que_ja_pertence_a_sessao_e_aceito(self):
		"""Caminho legítimo: o fluxo interno de verificação (Task 5) grava
		``user_id`` no Patient ANTES de chamar ``criar_agendamento`` — por
		isso ``pac.user_id == user`` já bate quando chega aqui, e não pode
		quebrar."""
		usuario = self._novo_website_user("proprio.booking")
		patient_proprio = self._novo_patient_orfao("PatientProprio", user_id=usuario)
		frappe.set_user(usuario)

		resultado = booking._resolver_paciente(patient_proprio.name, None)
		self.assertEqual(resultado, patient_proprio.name)

	def test_patient_inexistente_e_recusado(self):
		usuario = self._novo_website_user("nome.invalido.booking")
		frappe.set_user(usuario)
		with self.assertRaises(frappe.ValidationError):
			booking._resolver_paciente("HLC-PAT-0000-99999", None)


class TestBootDatas(FrappeTestCase):
	"""Unidade: ``_boot_datas`` nunca lança e sempre devolve os 3 campos, com o
	fuso correto conforme haja (ou não) usuário logado com fuso próprio."""

	def setUp(self):
		self._usuario_antes = frappe.session.user
		self._sysdefaults_tz_antes = frappe.db.get_single_value("System Settings", "time_zone")

	def tearDown(self):
		frappe.set_user(self._usuario_antes)

	def test_formato_do_retorno_como_guest(self):
		frappe.set_user("Guest")
		dados = booking._boot_datas()

		self.assertIn("time_zone", dados)
		self.assertIn("system", dados["time_zone"])
		self.assertIn("user", dados["time_zone"])
		self.assertTrue(dados["time_zone"]["system"], "sem fuso de sistema o ControlDate quebra igual")
		# Guest não tem User.time_zone — cai no fuso do sistema (mesma
		# convenção de frappe.website.utils.get_boot_data).
		self.assertEqual(dados["time_zone"]["user"], dados["time_zone"]["system"])
		self.assertIn("date_format", dados)
		self.assertIn("time_format", dados)
		self.assertTrue(dados["date_format"])
		self.assertTrue(dados["time_format"])

	def test_time_zone_do_usuario_logado_prevalece_quando_configurado(self):
		email = f"boot.datas.{frappe.generate_hash(length=6)}@exemplo.com"
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Teste Boot Datas",
				"send_welcome_email": 0,
				"time_zone": "America/New_York",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "User", user.name)

		frappe.set_user(user.name)
		dados = booking._boot_datas()

		self.assertEqual(dados["time_zone"]["user"], "America/New_York")
		# O fuso do SISTEMA nunca muda por causa do usuário — só o "user".
		self.assertEqual(dados["time_zone"]["system"], frappe.utils.get_system_timezone())


class TestInfoAgendamentoTipoTrazBootDatas(FrappeTestCase):
	"""``info_agendamento_tipo`` — fluxo F9 (sem Website Item, ex.: landing
	Protocolo de Emagrecimento). Endpoint mais simples para provar o merge
	de ``_boot_datas`` sem precisar de Item/Website Item."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._appointment_type = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": "Teste Boot Datas — Tipo Direto",
				"allow_booking_for": "Practitioner",
				"default_duration": 30,
			}
		).insert(ignore_permissions=True)
		cls._practitioner = frappe.get_doc(
			{
				"doctype": "Healthcare Practitioner",
				"first_name": "Praticante Teste Boot Datas",
				"status": "Active",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def tearDownClass(cls):
		_apagar_definitivamente("Appointment Type", cls._appointment_type.name)
		_apagar_definitivamente("Healthcare Practitioner", cls._practitioner.name)
		super().tearDownClass()

	def test_agendavel_traz_time_zone_e_formatos(self):
		# _resolver_practitioner (sem Website Item, sem practitioner informado)
		# só resolve sozinho quando há EXATAMENTE 1 Healthcare Practitioner
		# Active — este bench (dados reais de dev) tem vários. Fora do escopo
		# deste fix mexer nessa regra de ambiguidade; isolamos com mock para
		# testar só o que interessa aqui: o merge de _boot_datas.
		with patch.object(booking, "_resolver_practitioner", return_value=self._practitioner.name):
			r = booking.info_agendamento_tipo(self._appointment_type.name)

		self.assertTrue(r["agendavel"])
		self.assertEqual(r["practitioner"], self._practitioner.name)
		self.assertEqual(r["time_zone"]["system"], frappe.utils.get_system_timezone())
		self.assertEqual(
			r["date_format"], frappe.get_system_settings("date_format") or "yyyy-mm-dd"
		)
		self.assertEqual(
			r["time_format"], frappe.get_system_settings("time_format") or "HH:mm:ss"
		)

	def test_nao_agendavel_nao_precisa_trazer_boot_datas(self):
		# appointment_type inexistente -> {"agendavel": False} cedo (o JS nem
		# chega a montar o diálogo nesse caso) — não é bug NÃO trazer boot
		# aqui, só confirmamos que continua sem lançar 500.
		r = booking.info_agendamento_tipo("Tipo De Agendamento Que Nao Existe")
		self.assertEqual(r, {"agendavel": False})


class TestInfoAgendamentoItemTrazBootDatas(FrappeTestCase):
	"""Fluxo normal da loja: Website Item -> ``info_agendamento``."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._appointment_type = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": "Teste Boot Datas — Item Da Loja",
				"allow_booking_for": "Practitioner",
				"default_duration": 15,
			}
		).insert(ignore_permissions=True)
		cls._practitioner = frappe.get_doc(
			{
				"doctype": "Healthcare Practitioner",
				"first_name": "Praticante Teste Boot Datas Item",
				"status": "Active",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

		if not frappe.db.exists("Item Group", "Todos os Grupos de Item"):
			# nome pt-BR pode não existir no bench de teste — cai para o
			# grupo raiz nativo, que sempre existe.
			cls._item_group = "All Item Groups"
		else:
			cls._item_group = "Todos os Grupos de Item"

		cls._item_code = f"TESTE-BOOT-DATAS-{frappe.generate_hash(length=6)}"
		cls._item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": cls._item_code,
				"item_name": cls._item_code,
				"item_group": cls._item_group,
				"stock_uom": "Nos",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		ligar_insumo(cls._item_code)

		cls._website_item = frappe.get_doc(
			{
				"doctype": "Website Item",
				"item_code": cls._item_code,
				"web_item_name": cls._item_code,
				"item_name": cls._item_code,
				"published": 1,
				"imun_appointment_type": cls._appointment_type.name,
				"imun_practitioner": cls._practitioner.name,
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def tearDownClass(cls):
		_apagar_definitivamente("Website Item", cls._website_item.name)
		apagar_insumo(cls._item.name)
		_apagar_definitivamente("Item", cls._item.name)
		_apagar_definitivamente("Appointment Type", cls._appointment_type.name)
		_apagar_definitivamente("Healthcare Practitioner", cls._practitioner.name)
		super().tearDownClass()

	def test_agendavel_traz_time_zone_e_formatos(self):
		r = booking.info_agendamento(self._item_code)

		self.assertTrue(r["agendavel"])
		self.assertEqual(r["practitioner"], self._practitioner.name)
		self.assertEqual(r["time_zone"]["system"], frappe.utils.get_system_timezone())
		self.assertIn("date_format", r)
		self.assertIn("time_format", r)

	def _zerar_saldo(self):
		bin_ = frappe.db.get_value("Bin", {"item_code": f"{self._item_code}-INS"})
		frappe.db.set_value("Bin", bin_, "actual_qty", 0)
		self.addCleanup(frappe.db.set_value, "Bin", bin_, "actual_qty", 1)

	def test_sem_estoque_recusa_horarios_e_agendamento_e_sinaliza(self):
		self._zerar_saldo()
		with self.assertRaises(frappe.ValidationError):
			booking.get_horarios("2030-01-10", item_code=self._item_code)
		with self.assertRaises(frappe.ValidationError):
			booking.criar_agendamento("2030-01-10", "09:00:00", item_code=self._item_code)
		self.assertEqual(booking.info_agendamento(self._item_code), {"agendavel": False, "sem_estoque": True})

	def test_falha_na_consulta_recusa_como_sem_estoque(self):
		with patch("imunocare_ecommerce.catalogo.disponibilidade._disponibilidade", side_effect=Exception("x")), \
			patch("imunocare_ecommerce.catalogo.disponibilidade.frappe.log_error"):
			with self.assertRaisesRegex(frappe.ValidationError, "sem estoque"):
				booking.get_horarios("2030-01-10", item_code=self._item_code)
			with self.assertRaisesRegex(frappe.ValidationError, "sem estoque"):
				booking.criar_agendamento("2030-01-10", "09:00:00", item_code=self._item_code)

	def test_tipo_de_produto_publicado_recusa_agendamento_direto(self):
		msg = "Escolha o produto na loja"
		with self.assertRaisesRegex(frappe.ValidationError, msg):
			booking.get_horarios("2030-01-10", appointment_type=self._appointment_type.name)
		with self.assertRaisesRegex(frappe.ValidationError, msg):
			booking.criar_agendamento("2030-01-10", "09:00:00", appointment_type=self._appointment_type.name)
		self.assertEqual(booking.info_agendamento_tipo(self._appointment_type.name), {"agendavel": False})

	def test_tipo_sem_produto_segue_agendavel_direto(self):
		tipo = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": f"Teste Consulta Sem Produto {frappe.generate_hash(length=6)}",
				"allow_booking_for": "Practitioner",
				"default_duration": 30,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(_apagar_definitivamente, "Appointment Type", tipo.name)
		_wi, resolvido = booking._resolver_agendavel(None, tipo.name)
		self.assertEqual(resolvido, tipo.name)


class TestCadastroCompletoParaUsuarioLogado(FrappeTestCase):
	"""Item B do spec 2026-09-02-loja-mitigacao-fluxos.md — "Cadastro
	incompleto … [Patient, Nathan Jorge Machado - 1]: dob, cpf" vazava a
	``MandatoryError`` crua (com o nome interno do doc) para o cliente
	sempre que um usuário LOGADO sem Patient completo tentava agendar sem
	``patient_data`` — o passo de identificação do guest sempre coletava
	dob/cpf, mas o ramo logado nunca pedia nada.

	Fixture: mesmo padrão mínimo de
	``TestConfirmarCodigoEAgendarFimAFim`` (test_conta_verificacao.py) —
	Appointment Type "Practitioner" + Healthcare Practitioner Active, sem
	depender de dado de ambiente."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._appointment_type = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": "Teste Cadastro Completo Logado",
				"allow_booking_for": "Practitioner",
				"default_duration": 30,
			}
		).insert(ignore_permissions=True)
		cls._practitioner = frappe.get_doc(
			{
				"doctype": "Healthcare Practitioner",
				"first_name": "Praticante Teste Cadastro Completo",
				"status": "Active",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def tearDownClass(cls):
		_apagar_definitivamente("Appointment Type", cls._appointment_type.name)
		_apagar_definitivamente("Healthcare Practitioner", cls._practitioner.name)
		super().tearDownClass()

	def setUp(self):
		self._usuario_antes = frappe.session.user

	def tearDown(self):
		frappe.set_user(self._usuario_antes)

	def _novo_website_user_sem_patient(self, prefixo: str) -> str:
		"""Website User "pelado" — sem mobile_no/gender — para que dob/cpf/sex/
		mobile fiquem TODOS fora do que ``_montar_patient_doc`` conseguiria
		derivar sozinho a partir do User (reproduz o caso real relatado)."""
		email = f"{prefixo}.{frappe.generate_hash(length=6)}@exemplo.com"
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

	def test_status_cadastro_logado_sem_patient_aponta_dob_e_cpf_faltando(self):
		usuario = self._novo_website_user_sem_patient("status.cadastro")
		frappe.set_user(usuario)

		status = booking._status_cadastro_paciente_logado()

		self.assertFalse(status["tem_patient"])
		self.assertIn("dob", status["campos_faltantes"])
		self.assertIn("cpf", status["campos_faltantes"])

	def test_status_cadastro_guest_e_vazio(self):
		frappe.set_user("Guest")
		self.assertEqual(booking._status_cadastro_paciente_logado(), {})

	def test_logado_sem_patient_completo_conclui_agendamento_com_patient_data(self):
		usuario = self._novo_website_user_sem_patient("agenda.com.dados")
		frappe.set_user(usuario)

		resultado = booking.criar_agendamento(
			appointment_date="2030-04-01",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
			patient_data={
				"dob": "1990-01-01",
				"cpf": "39053344705",
				"sex": "Male",
				"mobile": "51999112233",
			},
		)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", resultado["appointment"])

		paciente = frappe.db.get_value("Patient Appointment", resultado["appointment"], "patient")
		self.addCleanup(_apagar_definitivamente, "Patient", paciente)
		self.assertEqual(frappe.db.get_value("Patient", paciente, "cpf"), "39053344705")
		self.assertEqual(str(frappe.db.get_value("Patient", paciente, "dob")), "1990-01-01")
		self.assertEqual(frappe.db.get_value("Patient", paciente, "user_id"), usuario)

	def test_logado_sem_patient_data_recebe_erro_amigavel_sem_vazar_doc_cru(self):
		usuario = self._novo_website_user_sem_patient("agenda.sem.dados")
		frappe.set_user(usuario)

		with self.assertRaises(frappe.ValidationError) as cm:
			booking.criar_agendamento(
				appointment_date="2030-04-02",
				appointment_time="09:00:00",
				appointment_type=self._appointment_type.name,
				practitioner=self._practitioner.name,
			)

		mensagem = str(cm.exception)
		# Nunca mais o formato cru do MandatoryError ("[Patient, <nome>]: ...").
		self.assertNotIn("[Patient", mensagem)
		# A mensagem amigável cita os RÓTULOS reais do DocType (traduzidos),
		# nunca os fieldnames técnicos ("dob", "cpf") nem o nome interno do doc.
		meta = frappe.get_meta("Patient")
		self.assertIn(_(meta.get_label("cpf")), mensagem)
		self.assertIn(_(meta.get_label("dob")), mensagem)
		self.assertNotIn("dob,", mensagem)

		# Nenhum Patient/User órfão fica para trás quando a validação recusa
		# ANTES de inserir.
		self.assertFalse(frappe.db.exists("Patient", {"user_id": usuario}))


class TestPatientExistenteIncompletoNaoDescartaPatientData(FrappeTestCase):
	"""Regressão da revisão 2026-09-03 (regra fechada pela metade, de novo):
	``_status_cadastro_paciente_logado`` já dizia que faltava dob/cpf para um
	Patient EXISTENTE incompleto, o diálogo pedia esses campos, mas
	``_resolver_paciente`` retornava cedo no ramo "Patient já existe" e
	DESCARTAVA ``patient_data`` inteiro — nada era persistido, e o cliente
	seria interrogado de novo em TODO agendamento seguinte."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._appointment_type = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": "Teste Patient Existente Incompleto",
				"allow_booking_for": "Practitioner",
				"default_duration": 30,
			}
		).insert(ignore_permissions=True)
		cls._practitioner = frappe.get_doc(
			{
				"doctype": "Healthcare Practitioner",
				"first_name": "Praticante Teste Patient Existente",
				"status": "Active",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def tearDownClass(cls):
		_apagar_definitivamente("Appointment Type", cls._appointment_type.name)
		_apagar_definitivamente("Healthcare Practitioner", cls._practitioner.name)
		super().tearDownClass()

	def setUp(self):
		self._usuario_antes = frappe.session.user

	def tearDown(self):
		frappe.set_user(self._usuario_antes)

	def _usuario_com_patient_incompleto(self, prefixo: str, com_endereco: bool = True) -> tuple[str, str]:
		"""Website User JÁ COM Patient vinculado (user_id), mas sem dob/cpf —
		reproduz o estado real relatado (2ª dose/2º agendamento de um cliente
		que nunca completou o cadastro).

		``com_endereco`` (default True — o caminho mais comum de quem já foi
		atendido na clínica ao menos uma vez): descoberta da revisão
		2026-09-03 — ``imunocare_clinic_ext.patient_hooks._validate_address``
		exige Address (embutido OU vinculado) em QUALQUER save de um Patient
		JÁ EXISTENTE (só é pulado no 1º insert). Sem isso, ``doc.save()`` em
		``_completar_paciente_existente`` bloquearia mesmo com CPF/dob
		válidos — regra ortogonal ao que este diálogo pede. Use
		``com_endereco=False`` para reproduzir o caso "cliente 100% online,
		nunca deu endereço nenhum" (confirmado como o estado real do único
		Patient de loja deste bench)."""
		email = f"{prefixo}.{frappe.generate_hash(length=6)}@exemplo.com"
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

		dados_patient = {
			"doctype": "Patient",
			"first_name": "Teste",
			"last_name": prefixo,
			"user_id": u.name,
			"email": email,
			# ``insert()`` normal aplica o default do campo (_set_defaults, que
			# ignore_mandatory NÃO pula) antes do insert cru; ``db_insert()``
			# não roda essa etapa — replicar à mão o mesmo default
			# ("Brazil", custom_fields.py:426), senão o save posterior (que
			# NÃO ignora obrigatoriedade) recusa por pais_nascimento vazio,
			# um problema ortogonal ao que este fixture testa.
			"pais_nascimento": "Brazil",
		}
		if com_endereco:
			dados_patient["imun_cep"] = "90000000"
			dados_patient["imun_logradouro"] = "Rua de Teste, 123"
		# Achado na task 4.1 (mesma-pessoa-um-paciente-so, D1): sem CPF é o
		# ponto do teste — "Patient existente incompleto" real. Desde a 1.1,
		# nem ``ignore_mandatory`` deixa inserir sem CPF; ``db_insert()``
		# simula o registro que já existia antes da regra (mesmo padrão de
		# ``_novo_patient_orfao`` acima).
		p = frappe.get_doc(dados_patient)
		p.db_insert()
		self.addCleanup(_apagar_definitivamente, "Patient", p.name)
		return u.name, p.name

	def test_patient_data_e_persistido_no_patient_existente_e_agendamento_conclui(self):
		usuario, paciente = self._usuario_com_patient_incompleto("existente.persiste")
		frappe.set_user(usuario)

		status_antes = booking._status_cadastro_paciente_logado()
		self.assertTrue(status_antes["tem_patient"])
		self.assertIn("dob", status_antes["campos_faltantes"])
		self.assertIn("cpf", status_antes["campos_faltantes"])
		self.assertIn("mobile", status_antes["campos_faltantes"])

		resultado = booking.criar_agendamento(
			appointment_date="2030-05-01",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
			patient_data={
				"dob": "1988-02-02",
				"cpf": "16899535009",
				"sex": "Male",
				"mobile": "51999223344",
			},
		)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", resultado["appointment"])

		# O agendamento aponta para o MESMO Patient (não cria um novo).
		self.assertEqual(
			frappe.db.get_value("Patient Appointment", resultado["appointment"], "patient"),
			paciente,
		)
		# Os dados foram REALMENTE persistidos no Patient (não descartados).
		self.assertEqual(frappe.db.get_value("Patient", paciente, "cpf"), "16899535009")
		self.assertEqual(str(frappe.db.get_value("Patient", paciente, "dob")), "1988-02-02")

		# O próximo agendamento NÃO pede mais nada.
		status_depois = booking._status_cadastro_paciente_logado()
		self.assertEqual(status_depois["campos_faltantes"], [])

	def test_patient_data_nunca_sobrescreve_campo_ja_preenchido(self):
		usuario, paciente = self._usuario_com_patient_incompleto("existente.protege")
		frappe.db.set_value("Patient", paciente, "cpf", "16899535009", update_modified=False)
		frappe.set_user(usuario)

		resultado = booking.criar_agendamento(
			appointment_date="2030-05-02",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
			# Tenta mandar um CPF diferente do já cadastrado — deve ser ignorado.
			patient_data={
				"dob": "1988-02-02",
				"cpf": "39053344705",
				"sex": "Male",
				"mobile": "51999223344",
			},
		)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", resultado["appointment"])

		self.assertEqual(frappe.db.get_value("Patient", paciente, "cpf"), "16899535009")
		self.assertEqual(str(frappe.db.get_value("Patient", paciente, "dob")), "1988-02-02")

	def test_patient_existente_completo_nao_pede_nada(self):
		usuario, paciente = self._usuario_com_patient_incompleto("existente.completo")
		doc = frappe.get_doc("Patient", paciente)
		doc.dob = "1990-01-01"
		doc.cpf = "16899535009"
		doc.sex = "Male"
		doc.mobile = "51999001122"
		doc.save(ignore_permissions=True)

		frappe.set_user(usuario)
		status = booking._status_cadastro_paciente_logado()
		self.assertTrue(status["tem_patient"])
		self.assertEqual(status["campos_faltantes"], [])

	def test_cpf_invalido_e_recusado_mesmo_sem_endereco(self):
		"""A pré-checagem de CPF (reuso de
		``imunocare_clinic_ext.patient_hooks.is_valid_cpf``) roda ANTES do
		``doc.save()`` — precisa recusar CPF mal digitado mesmo quando o
		Patient também não tem endereço (senão os dois problemas ficariam
		indistinguíveis: o cliente corrigiria o endereço achando que era o
		problema, e o CPF errado passaria batido)."""
		usuario, paciente = self._usuario_com_patient_incompleto(
			"existente.cpf.invalido", com_endereco=False
		)
		frappe.set_user(usuario)

		with self.assertRaises(frappe.ValidationError) as cm:
			booking.criar_agendamento(
				appointment_date="2030-05-03",
				appointment_time="09:00:00",
				appointment_type=self._appointment_type.name,
				practitioner=self._practitioner.name,
				patient_data={
					"dob": "1988-02-02",
					"cpf": "11111111111",
					"sex": "Male",
					"mobile": "51999223344",
				},
			)
		self.assertIn("CPF inválido", str(cm.exception))
		# Nada foi persistido (o save nem chegou a ser tentado).
		self.assertFalse(frappe.db.get_value("Patient", paciente, "cpf"))

	def test_patient_sem_endereco_nao_bloqueia_agendamento_ainda_que_nao_persista(self):
		"""Descoberta da revisão 2026-09-03: ``imunocare_clinic_ext.patient_hooks.
		_validate_address`` exige Address vinculado em QUALQUER save de um
		Patient EXISTENTE — regra ortogonal ao que este diálogo pede, e o
		estado real da imensa maioria dos Patients criados pela loja (sem
		endereço nenhum). O agendamento NUNCA pode travar por causa disso —
		só a persistência do cadastro fica pendente para uma próxima vez
		(pela recepção, ou quando o cliente informar endereço por outro
		canal)."""
		usuario, paciente = self._usuario_com_patient_incompleto(
			"existente.sem.endereco", com_endereco=False
		)
		frappe.set_user(usuario)

		resultado = booking.criar_agendamento(
			appointment_date="2030-05-04",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
			patient_data={
				"dob": "1988-02-02",
				"cpf": "16899535009",
				"sex": "Male",
				"mobile": "51999223344",
			},
		)
		self.addCleanup(_apagar_definitivamente, "Patient Appointment", resultado["appointment"])

		# O agendamento CONCLUIU normalmente, apontando pro Patient certo.
		self.assertEqual(
			frappe.db.get_value("Patient Appointment", resultado["appointment"], "patient"),
			paciente,
		)


class TestColisaoCPFUsuarioLogado(FrappeTestCase):
	"""Tarefa B do spec 2026-09-03-cadastro-paciente-portal-e-colisao-cpf.md —
	causa raiz relatada pelo dono: usuário logado (ex.: Administrator) cujo
	Patient não casa por ``user_id``/``email`` digita um CPF que já é de um
	Patient EXISTENTE — antes deste fix, ``Patient.insert()``/``save()``
	batia na trava ``unique`` de ``cpf`` e ``UniqueValidationError`` vazava
	crua (só ``MandatoryError`` era tratado).

	Tarefa C (varredura anti-recorrência, ``feedback_regra_meio_fechada``):
	a mesma checagem é coberta nos DOIS ramos onde um CPF pode colidir —
	Patient NOVO (``_resolver_paciente`` monta e tentaria inserir) e Patient
	EXISTENTE mas incompleto (``_completar_paciente_existente`` tentaria
	salvar) — e nas DUAS bifurcações de quem já é dono do CPF colidido:
	órfão (vinculável por OTP) x de outra conta (recusa definitiva, nunca
	takeover)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._appointment_type = frappe.get_doc(
			{
				"doctype": "Appointment Type",
				"appointment_type": "Teste Colisao CPF Logado",
				"allow_booking_for": "Practitioner",
				"default_duration": 30,
			}
		).insert(ignore_permissions=True)
		cls._practitioner = frappe.get_doc(
			{
				"doctype": "Healthcare Practitioner",
				"first_name": "Praticante Teste Colisao CPF",
				"status": "Active",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def tearDownClass(cls):
		_apagar_definitivamente("Appointment Type", cls._appointment_type.name)
		_apagar_definitivamente("Healthcare Practitioner", cls._practitioner.name)
		super().tearDownClass()

	def setUp(self):
		self._usuario_antes = frappe.session.user

	def tearDown(self):
		frappe.set_user(self._usuario_antes)

	def _novo_website_user_sem_patient(self, prefixo: str) -> str:
		email = f"{prefixo}.{frappe.generate_hash(length=6)}@exemplo.com"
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

	def _novo_patient_orfao_com_cpf(self, prefixo: str, cpf: str):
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

	def test_cpf_colide_com_patient_orfao_pede_verificacao_sem_criar_patient_novo(self):
		orfao = self._novo_patient_orfao_com_cpf("Orfao", "10433218100")
		self.assertFalse(orfao.user_id, "precondição: órfão")

		usuario = self._novo_website_user_sem_patient("colisao.orfao")
		frappe.set_user(usuario)

		resultado = booking.criar_agendamento(
			appointment_date="2030-06-01",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
			patient_data={
				"dob": "1990-01-01",
				"cpf": "10433218100",
				"sex": "Male",
				"mobile": "51999112233",
			},
		)

		self.assertTrue(resultado.get("precisa_verificacao"))
		self.assertNotIn("appointment", resultado)
		# Nenhum Patient novo foi criado, e o órfão continua órfão (só o
		# passo de OTP — fora do escopo deste teste — vincularia).
		self.assertFalse(frappe.db.exists("Patient", {"user_id": usuario}))
		self.assertFalse(frappe.db.get_value("Patient", orfao.name, "user_id"))
		self.assertEqual(frappe.db.count("Patient", {"cpf": "10433218100"}), 1)

	def test_cpf_colide_com_patient_de_outra_conta_e_recusado_sem_oferecer_verificacao(self):
		dono = self._novo_website_user_sem_patient("colisao.dono")
		patient_do_dono = self._novo_patient_orfao_com_cpf("DoDono", "96001338914")
		frappe.db.set_value("Patient", patient_do_dono.name, "user_id", dono, update_modified=False)

		atacante = self._novo_website_user_sem_patient("colisao.atacante")
		frappe.set_user(atacante)

		with self.assertRaises(frappe.ValidationError):
			booking.criar_agendamento(
				appointment_date="2030-06-02",
				appointment_time="09:00:00",
				appointment_type=self._appointment_type.name,
				practitioner=self._practitioner.name,
				patient_data={
					"dob": "1990-01-01",
					"cpf": "96001338914",
					"sex": "Male",
					"mobile": "51999112233",
				},
			)

		# Nunca um takeover — o dono continua o dono, sem relação com o CPF
		# ter sido digitado por outra conta.
		self.assertEqual(
			frappe.db.get_value("Patient", patient_do_dono.name, "user_id"), dono
		)
		self.assertFalse(frappe.db.exists("Patient", {"user_id": atacante}))

	def _usuario_com_patient_incompleto(self, prefixo: str) -> tuple[str, str]:
		usuario = self._novo_website_user_sem_patient(prefixo)
		# Achado na task 4.1 (D1): ver o mesmo comentário em
		# TestPatientExistenteIncompletoNaoDescartaPatientData — sem CPF é o
		# ponto do teste, e ``db_insert()`` é o único jeito honesto de
		# simular hoje um Patient existente que nunca teve CPF.
		p = frappe.get_doc(
			{
				"doctype": "Patient",
				"first_name": "Teste",
				"last_name": prefixo,
				"user_id": usuario,
				"email": usuario,
				"imun_cep": "90000000",
				"imun_logradouro": "Rua de Teste, 123",
				# Mesmo motivo do comentário acima: db_insert() não aplica o
				# default do campo (custom_fields.py:426), que o insert()
				# normal aplicaria mesmo sob ignore_mandatory.
				"pais_nascimento": "Brazil",
			}
		)
		p.db_insert()
		self.addCleanup(_apagar_definitivamente, "Patient", p.name)
		return usuario, p.name

	def test_completar_patient_existente_com_cpf_de_orfao_alheio_pede_verificacao(self):
		"""Mesma colisão, mas pelo OUTRO ramo (Tarefa C): o Patient do usuário
		logado JÁ EXISTE (incompleto) — ``_completar_paciente_existente``
		tentaria ``doc.save()`` com o CPF colidido e bateria na MESMA trava
		``unique``."""
		orfao = self._novo_patient_orfao_com_cpf("OrfaoExistente", "08386379499")
		usuario, paciente = self._usuario_com_patient_incompleto("colisao.existente.orfao")
		frappe.set_user(usuario)

		resultado = booking.criar_agendamento(
			appointment_date="2030-06-03",
			appointment_time="09:00:00",
			appointment_type=self._appointment_type.name,
			practitioner=self._practitioner.name,
			patient_data={
				"dob": "1990-01-01",
				"cpf": "08386379499",
				"sex": "Male",
				"mobile": "51999112233",
			},
		)

		self.assertTrue(resultado.get("precisa_verificacao"))
		self.assertNotIn("appointment", resultado)
		# O CPF colidido NUNCA foi gravado no Patient próprio (o save nem foi
		# tentado) — nem o órfão foi vinculado (isso é papel do passo de OTP).
		self.assertFalse(frappe.db.get_value("Patient", paciente, "cpf"))
		self.assertFalse(frappe.db.get_value("Patient", orfao.name, "user_id"))

	def test_completar_patient_existente_com_cpf_de_outra_conta_e_recusado(self):
		dono = self._novo_website_user_sem_patient("colisao.existente.dono")
		patient_do_dono = self._novo_patient_orfao_com_cpf("ExistenteDoDono", "02654235114")
		frappe.db.set_value("Patient", patient_do_dono.name, "user_id", dono, update_modified=False)

		usuario, paciente = self._usuario_com_patient_incompleto("colisao.existente.atacante")
		frappe.set_user(usuario)

		with self.assertRaises(frappe.ValidationError):
			booking.criar_agendamento(
				appointment_date="2030-06-04",
				appointment_time="09:00:00",
				appointment_type=self._appointment_type.name,
				practitioner=self._practitioner.name,
				patient_data={
					"dob": "1990-01-01",
					"cpf": "02654235114",
					"sex": "Male",
					"mobile": "51999112233",
				},
			)

		self.assertFalse(frappe.db.get_value("Patient", paciente, "cpf"))
		self.assertEqual(
			frappe.db.get_value("Patient", patient_do_dono.name, "user_id"), dono
		)


def produto_agendavel(prefixo: str, permite_domiciliar: int) -> str:
	"""Item com saldo + Website Item agendável; devolve o item_code. Vive até o rollback da classe."""
	tipo = frappe.get_doc({"doctype": "Appointment Type", "appointment_type": f"{prefixo} {frappe.generate_hash(length=6)}",
		"allow_booking_for": "Practitioner", "default_duration": 15}).insert(ignore_permissions=True).name
	prof = frappe.get_doc({"doctype": "Healthcare Practitioner", "first_name": prefixo, "status": "Active"}).insert(
		ignore_permissions=True, ignore_mandatory=True).name
	item = servico_com_saldo(f"{prefixo}-{frappe.generate_hash(length=6)}")[0]
	frappe.db.set_value("Item", item, "imun_permite_domiciliar", permite_domiciliar)
	website_item_publicado(item, imun_appointment_type=tipo, imun_practitioner=prof)
	return item


def ligar_domiciliar(testcase, ativo: int = 1) -> None:
	"""Settings com o domiciliar ligado/desligado; restaura no cleanup."""
	s = "Imunocare Ecommerce Settings"
	antes = frappe.db.get_single_value(s, "domiciliar_ativo"), frappe.db.get_single_value(s, "taxa_domiciliar")
	frappe.db.set_single_value(s, {"domiciliar_ativo": ativo, "taxa_domiciliar": 50})
	testcase.addCleanup(frappe.db.set_single_value, s, {"domiciliar_ativo": antes[0], "taxa_domiciliar": antes[1]})


class TestModalidadeDomiciliar(FrappeTestCase):
	"""Decisões 3 e 4 de taxa-domiciliar-na-reserva: a chave é do Item e o servidor recusa."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.sem_chave = produto_agendavel("TESTE-DOM-NAO", 0)
		cls.com_chave = produto_agendavel("TESTE-DOM-SIM", 1)

	def setUp(self):
		ligar_domiciliar(self)

	def _criar(self, item_code, modalidade):
		return booking.criar_agendamento("2030-01-10", "09:00:00", item_code=item_code, modalidade=modalidade)

	def test_item_sem_chave_recusa_domiciliar(self):
		for modalidade in ("Domiciliar", "domicilio"):
			with self.assertRaisesRegex(frappe.ValidationError, "não tem atendimento em casa"):
				self._criar(self.sem_chave, modalidade)

	def test_item_com_chave_aceita(self):
		domiciliar._validar_modalidade(self.com_chave, "Domiciliar")
		domiciliar._validar_modalidade(self.sem_chave, "Na clínica")

	def test_settings_desligado_recusa(self):
		ligar_domiciliar(self, 0)
		with self.assertRaisesRegex(frappe.ValidationError, "não tem atendimento em casa"):
			self._criar(self.com_chave, "Domiciliar")

	def test_modalidade_normalizada(self):
		self.assertEqual(domiciliar.modalidade_normalizada(" Domicílio "), "Domiciliar")
		self.assertEqual(domiciliar.modalidade_normalizada(None), "Na clínica")

	def test_info_devolve_ativo_e_preco(self):
		alvo = "imunocare_ecommerce.catalogo.preco_jinja._preco_da_lista"
		with patch(alvo, return_value=120):
			r = domiciliar.info_domiciliar_agendamento(self.com_chave)
		self.assertTrue(r["ativo"])
		self.assertEqual(r["preco"], 120)
		self.assertTrue(r["preco_fmt"])
		with patch(alvo, return_value=None):
			r = domiciliar.info_domiciliar_agendamento(self.com_chave)
		self.assertTrue(r["ativo"])
		self.assertIsNone(r["preco"])
		self.assertIsNone(r["preco_fmt"])
		self.assertFalse(domiciliar.info_domiciliar_agendamento(self.sem_chave)["ativo"])
		self.assertFalse(domiciliar.info_domiciliar_agendamento(None, "qualquer tipo")["ativo"])
