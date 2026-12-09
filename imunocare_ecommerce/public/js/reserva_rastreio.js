// Evento de conversão da reserva (GTM): puro, sem globais, para rodar em `node --test`.

const CHAVE = "imun_reserva_rastreada_";

// Monta o objeto do dataLayer; sem valor numérico a chave `value` não sai.
export function montar_evento_reserva(resultado) {
	var ev = { event: "reserva_concluida", currency: "BRL", transaction_id: resultado.appointment };
	var valor = Number(resultado.valor);
	if (resultado.valor !== null && resultado.valor !== undefined && resultado.valor !== "" && isFinite(valor)) {
		ev.value = valor;
	}
	return ev;
}

// Empurra no máximo uma vez por appointment (marca no storage); devolve se empurrou.
export function empurrar_reserva_concluida(resultado, storage, dataLayer, aoConcluir) {
	if (!resultado || !resultado.appointment) return false;
	var chave = CHAVE + resultado.appointment;
	try {
		if (storage.getItem(chave)) return false;
		storage.setItem(chave, "1");
	} catch (e) {
		// storage indisponível: melhor empurrar duas vezes que perder a conversão
	}
	var ev = montar_evento_reserva(resultado);
	if (aoConcluir) ev.eventCallback = aoConcluir;
	dataLayer.push(ev);
	return true;
}
