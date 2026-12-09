// Suíte `node --test` do evento reserva_concluida (task 6.2 de loja-pronta-para-o-dominio).

import { test } from "node:test";
import assert from "node:assert/strict";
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
