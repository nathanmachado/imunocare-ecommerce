// Decisões puras do aviso de cookies e do rastreio (sem DOM, sem frappe.*), testáveis no node.

export const TEXTO_PADRAO = "Usamos cookies para medir o desempenho do site.";

// Chave antiga guardava 'aceito'/'recusado'; a nova, 'granted'/'denied'.
export function normalizar_escolha(valor) {
	if (valor === "granted" || valor === "aceito") return "granted";
	if (valor === "denied" || valor === "recusado") return "denied";
	return null;
}

// escolha: valor salvo em localStorage.imun_consent (ou null).
export function decidir(rastreio_ativo, gtm_container_id, escolha) {
	const ativo = !!rastreio_ativo;
	const conteiner = !!(gtm_container_id && String(gtm_container_id).trim());
	const e = normalizar_escolha(escolha);
	return {
		mostrar_aviso: (ativo || conteiner) && e === null,
		ligar_interno: ativo && e === "granted",
		consent: e === "granted" ? "granted" : "denied",
	};
}

// Só links WhatsApp e tel: contam como contato; o resto não gera evento.
export function classificar_link(href) {
	const h = String(href || "").trim().toLowerCase();
	if (h.startsWith("tel:")) return "contato_telefone";
	if (/^https?:\/\/(wa\.me|api\.whatsapp\.com)(\/|\?|$)/.test(h)) return "contato_whatsapp";
	return null;
}
