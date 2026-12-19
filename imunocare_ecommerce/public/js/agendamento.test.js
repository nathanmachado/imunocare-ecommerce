// Suíte `node --test` do evento reserva_concluida (task 6.2 de loja-pronta-para-o-dominio).

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { montar_evento_reserva, empurrar_reserva_concluida } from "./reserva_rastreio.js";

function storage_falso() {
	var d = {};
	return { getItem: (k) => (k in d ? d[k] : null), setItem: (k, v) => (d[k] = v) };
}

test("primeira vez empurra evento com value, currency e transaction_id", () => {
	var dl = [];
	var ok = empurrar_reserva_concluida({ appointment: "APP-1", valor: 120.5 }, storage_falso(), dl);
	assert.equal(ok, true);
	assert.equal(dl.length, 1);
	assert.deepEqual(dl[0], { event: "reserva_concluida", currency: "BRL", transaction_id: "APP-1", value: 120.5 });
});

test("mesmo appointment não empurra de novo", () => {
	var dl = [];
	var st = storage_falso();
	empurrar_reserva_concluida({ appointment: "APP-1", valor: 10 }, st, dl);
	assert.equal(empurrar_reserva_concluida({ appointment: "APP-1", valor: 10 }, st, dl), false);
	assert.equal(dl.length, 1);
	assert.equal(empurrar_reserva_concluida({ appointment: "APP-2", valor: 10 }, st, dl), true);
	assert.equal(dl.length, 2);
});

test("sem valor o evento sai sem a chave value", () => {
	assert.equal("value" in montar_evento_reserva({ appointment: "APP-3" }), false);
	assert.equal("value" in montar_evento_reserva({ appointment: "APP-3", valor: null }), false);
});

test("eventCallback é repassado e resultado sem appointment não empurra", () => {
	var dl = [];
	var cb = () => {};
	empurrar_reserva_concluida({ appointment: "APP-4" }, storage_falso(), dl, cb);
	assert.equal(dl[0].eventCallback, cb);
	assert.equal(empurrar_reserva_concluida({}, storage_falso(), dl), false);
});

// Listener imun-disponibilidade e tarja "Sem estoque" (arestas-da-disponibilidade): funções extraídas do bundle por regex.
const bundle = readFileSync(new URL("./agendamento.bundle.js", import.meta.url), "utf8");
const pega = (re) => bundle.match(re)[0];
const NATIVO = ".item-cart .btn-add-to-cart, .item-cart .btn-view-in-cart";

function montar({ disponivel, agendar }) {
	const classes = { [NATIVO]: new Set(), ".imun-btn-agendar": new Set() };
	const estado = { tarja: false, decidiu: 0, handler: null };
	const $ = (sel) => ({
		length: sel === ".imun-btn-agendar" ? (agendar ? 1 : 0) : 1,
		first() { return this; },
		attr: () => disponivel,
		remove() { if (sel === ".imun-sem-estoque") estado.tarja = false; },
		addClass(c) { classes[sel]?.add(c); return this; },
		removeClass(c) { classes[sel]?.delete(c); return this; },
		find: () => ({ length: estado.tarja ? 1 : 0 }),
		append() { estado.tarja = true; },
	});
	const doc = { addEventListener: (_, f) => (estado.handler = f) };
	new Function(
		"$", "document", "__", "imun_decidir_botao_pagina_item",
		pega(/function imun_mostrar_sem_estoque[\s\S]*?\n}\n/) +
			pega(/function imun_esconder_botao_nativo_pagina[\s\S]*?\n}\n/) +
			pega(/document\.addEventListener\("imun-disponibilidade"[\s\S]*?\n}\);\n/)
	)($, doc, (t) => t, () => estado.decidiu++);
	estado.handler();
	return { classes, estado, nativo: classes[NATIVO], ag: classes[".imun-btn-agendar"] };
}

test("apresentação zerada: nativo e Agendar escondidos, tarja Sem estoque", () => {
	const r = montar({ disponivel: "0", agendar: true });
	assert.ok(r.nativo.has("d-none"));
	assert.ok(r.ag.has("d-none"));
	assert.equal(r.estado.tarja, true);
});

test("com Agendar e disponível: Agendar visível, nativo escondido", () => {
	const r = montar({ disponivel: "1", agendar: true });
	assert.ok(r.nativo.has("d-none"));
	assert.ok(!r.ag.has("d-none"));
	assert.equal(r.estado.decidiu, 0);
});

test("sem Agendar e disponível: nativo reexibido e decide o botão", () => {
	const r = montar({ disponivel: "1", agendar: false });
	assert.ok(!r.nativo.has("d-none"));
	assert.equal(r.estado.decidiu, 1);
});

// Grade/lista: get_primary_button delega a esta função quando imun_disponivel === 0.
test("grade/lista: imun_disponivel 0 mostra a tarja Sem estoque, não o Agendar", () => {
	const card = new Function("__", "frappe", pega(/function imun_html_botao_agendar_card[\s\S]*?\n}\n/) + "; return imun_html_botao_agendar_card;")(
		(t) => t, { utils: { escape_html: (x) => x }, }
	);
	assert.match(card({ item_code: "X", imun_disponivel: 0 }), /imun-sem-estoque/);
	assert.match(card({ item_code: "X", imun_servico: 1 }), /imun-btn-agendar-card/);
});
