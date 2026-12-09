import { test } from "node:test";
import assert from "node:assert/strict";
import { decidir, classificar_link, normalizar_escolha } from "./rastreio.js";

const casos = [
	// ativo, contêiner, escolha, mostrar, interno, consent
	[1, "GTM-X", null, true, false, "denied"],
	[1, "GTM-X", "granted", false, true, "granted"],
	[1, "GTM-X", "denied", false, false, "denied"],
	[0, "GTM-X", null, true, false, "denied"],
	[0, "GTM-X", "granted", false, false, "granted"],
	[0, "GTM-X", "denied", false, false, "denied"],
	[1, "", null, true, false, "denied"],
	[1, undefined, "granted", false, true, "granted"],
	[1, "  ", "denied", false, false, "denied"],
	[0, "", null, false, false, "denied"],
	[0, "", "granted", false, false, "granted"],
	[0, undefined, "denied", false, false, "denied"],
];
for (const [a, c, e, m, i, k] of casos) {
	test(`ativo=${a} conteiner=${JSON.stringify(c)} escolha=${e}`, () => {
		assert.deepEqual(decidir(a, c, e), { mostrar_aviso: m, ligar_interno: i, consent: k });
	});
}

test("chave antiga aceito/recusado é migrada", () => {
	assert.equal(normalizar_escolha("aceito"), "granted");
	assert.equal(normalizar_escolha("recusado"), "denied");
	assert.equal(normalizar_escolha("lixo"), null);
	assert.equal(decidir(1, "", "aceito").ligar_interno, true);
	assert.equal(decidir(1, "", "recusado").mostrar_aviso, false);
});

test("classificar_link: wa/tel sem depender de aceite", () => {
	assert.equal(classificar_link("https://wa.me/5511999999999"), "contato_whatsapp");
	assert.equal(classificar_link("https://api.whatsapp.com/send?phone=1"), "contato_whatsapp");
	assert.equal(classificar_link("tel:+551133334444"), "contato_telefone");
	assert.equal(classificar_link("/produtos"), null);
	assert.equal(classificar_link("https://exemplo.com/wa.me"), null);
	assert.equal(classificar_link(undefined), null);
});
