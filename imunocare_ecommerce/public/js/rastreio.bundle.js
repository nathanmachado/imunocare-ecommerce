// Camada de rastreio first-party da jornada do cliente (Feature 56 / A2.1).
//
// Reuso: NÃO usa Google Analytics nem Meta Pixel (isso é a Feature B/C, e
// envolve cookies/consentimento de terceiros). Tudo aqui fala só com o
// próprio ERPNext (imunocare_ecommerce.rastreio.api), site-wide via
// hooks.web_include_js, como o seo_jsonld.js/agendamento.js já fazem.
//
// LGPD (Feature 56 / A2.2): nenhum evento é enviado ao servidor antes do
// cliente clicar "Aceitar" no banner de consentimento. Enquanto o
// consentimento estiver pendente ou recusado, este script não grava cookie
// nenhum, não gera identificador nenhum e não faz nenhuma chamada de rede —
// "não rastrear" é o comportamento padrão.
import { decidir, classificar_link, normalizar_escolha, TEXTO_PADRAO } from "./rastreio.js";

(function () {
	"use strict";

	var COOKIE_VISITOR = "imun_vid";
	var STORAGE_SESSION = "imun_sid";
	var STORAGE_CONSENT = "imun_consent";
	var HEARTBEAT_MS = 30000;
	var VISITOR_MAX_AGE_DIAS = 400;

	var _config = null;
	var _heartbeatTimer = null;

	function iniciar() {
		_ligarContatoDataLayer();
		if (!window.frappe || !frappe.call) {
			return;
		}
		frappe.call({
			method: "imunocare_ecommerce.rastreio.api.config",
			callback: function (r) {
				_config = (r && r.message) || { ativo: false };
				var d = decidir(_config.ativo, _config.gtm_container_id, _lerConsentimento());
				if (d.ligar_interno) {
					_iniciarRastreio();
				} else if (d.mostrar_aviso) {
					_exibirBanner();
				}
			},
		});
	}

	// Conversão de contato: sempre ligada, independe de aceite (o GTM trata o consent).
	function _ligarContatoDataLayer() {
		document.addEventListener("click", function (ev) {
			var a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
			var evento = a ? classificar_link(a.getAttribute("href")) : null;
			if (evento) {
				window.dataLayer = window.dataLayer || [];
				window.dataLayer.push({ event: evento });
			}
		});
	}

	function _gtag() {
		window.dataLayer = window.dataLayer || [];
		window.dataLayer.push(arguments);
	}

	// -------------------------------------------------------------------
	// Consentimento (LGPD)
	// -------------------------------------------------------------------

	function _lerConsentimento() {
		try {
			return window.localStorage.getItem(STORAGE_CONSENT);
		} catch (e) {
			return null;
		}
	}

	function _salvarConsentimento(valor) {
		try {
			window.localStorage.setItem(STORAGE_CONSENT, valor);
		} catch (e) {
			// localStorage indisponível (modo privado etc.) — degrada sem rastrear.
		}
	}

	function _exibirBanner() {
		if (document.getElementById("imun-consent-banner")) {
			return;
		}
		var texto = (_config && _config.texto_banner) || __(TEXTO_PADRAO);
		var politica = (_config && _config.politica_privacidade_url) || "/politica-de-privacidade";

		var $banner = $(
			'<div id="imun-consent-banner" role="region" aria-label="' +
				frappe.utils.escape_html(__("Aviso de cookies")) +
				'" style="position:fixed;left:0;right:0;bottom:0;z-index:9999;' +
				"background:#222;color:#fff;padding:8px 16px;font-size:13px;display:flex;" +
				'flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;">' +
				'<span style="flex:1;min-width:220px;">' +
				frappe.utils.escape_html(texto) +
				' <a href="' +
				politica +
				'" style="color:#9cf;text-decoration:underline;">' +
				__("Política de privacidade") +
				"</a></span>" +
				'<span style="display:flex;gap:8px;white-space:nowrap;">' +
				'<button type="button" class="btn btn-xs btn-light imun-consent-recusar">' +
				__("Recusar") +
				"</button>" +
				'<button type="button" class="btn btn-xs btn-primary imun-consent-aceitar">' +
				__("Aceitar") +
				"</button>" +
				"</span></div>"
		);
		$("body").append($banner).addClass("imun-consent-aberto");
		// Foco visível nos botões (o tema pode zerar o outline).
		$("head").append(
			"<style>#imun-consent-banner button:focus-visible{outline:2px solid #fff;outline-offset:2px}" +
				"body.imun-consent-aberto{padding-bottom:var(--imun-consent-altura,48px)}</style>"
		);
		var altura = $banner.outerHeight();
		document.documentElement.style.setProperty("--imun-consent-altura", altura + "px");

		function fechar() {
			$banner.remove();
			$("body").removeClass("imun-consent-aberto");
			document.documentElement.style.removeProperty("--imun-consent-altura");
		}

		$banner.on("click", ".imun-consent-aceitar", function () {
			_salvarConsentimento("granted");
			_gtag("consent", "update", {
				ad_storage: "granted",
				analytics_storage: "granted",
				ad_user_data: "granted",
				ad_personalization: "granted",
			});
			fechar();
			if (_config && _config.ativo) {
				_iniciarRastreio(true);
			}
		});
		$banner.on("click", ".imun-consent-recusar", function () {
			_salvarConsentimento("denied");
			fechar();
			// Recusa não cria cookie nem chama a rede: consent segue denied.
		});
	}

	// -------------------------------------------------------------------
	// Identificadores (só existem com consentimento aceito)
	// -------------------------------------------------------------------

	function _gerarId() {
		if (window.crypto && crypto.randomUUID) {
			return crypto.randomUUID().replace(/-/g, "");
		}
		return (
			Date.now().toString(36) + Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2)
		).slice(0, 32);
	}

	function _lerCookie(nome) {
		var match = document.cookie.match(new RegExp("(?:^|; )" + nome + "=([^;]*)"));
		return match ? decodeURIComponent(match[1]) : null;
	}

	function _gravarCookie(nome, valor, diasValidade) {
		var expira = new Date();
		expira.setTime(expira.getTime() + diasValidade * 24 * 60 * 60 * 1000);
		document.cookie =
			nome + "=" + encodeURIComponent(valor) + ";expires=" + expira.toUTCString() + ";path=/;SameSite=Lax";
	}

	function _visitorId() {
		var vid = _lerCookie(COOKIE_VISITOR);
		if (!vid) {
			vid = _gerarId();
			_gravarCookie(COOKIE_VISITOR, vid, VISITOR_MAX_AGE_DIAS);
		}
		return vid;
	}

	function _sessionId() {
		var sid = null;
		try {
			sid = window.sessionStorage.getItem(STORAGE_SESSION);
		} catch (e) {
			// sessionStorage indisponível — gera um id efêmero só para esta página
			// (perde continuidade entre páginas, mas não quebra o rastreio).
		}
		if (!sid) {
			sid = _gerarId();
			try {
				window.sessionStorage.setItem(STORAGE_SESSION, sid);
			} catch (e) {
				/* noop */
			}
		}
		return sid;
	}

	// -------------------------------------------------------------------
	// UTM / referrer (capturados só na 1ª página da sessão)
	// -------------------------------------------------------------------

	function _parametroUrl(nome) {
		try {
			return new URLSearchParams(window.location.search).get(nome);
		} catch (e) {
			return null;
		}
	}

	function _contextoOrigem() {
		return {
			utm_source: _parametroUrl("utm_source"),
			utm_medium: _parametroUrl("utm_medium"),
			utm_campaign: _parametroUrl("utm_campaign"),
			utm_term: _parametroUrl("utm_term"),
			utm_content: _parametroUrl("utm_content"),
			gclid: _parametroUrl("gclid"),
			fbclid: _parametroUrl("fbclid"),
			referrer: document.referrer || null,
		};
	}

	// -------------------------------------------------------------------
	// Envio de eventos
	// -------------------------------------------------------------------

	function _enviarEvento(tipoEvento, extra) {
		var args = Object.assign(
			{
				visitor_id: _visitorId(),
				session_id: _sessionId(),
				tipo_evento: tipoEvento,
				rota: window.location.pathname,
			},
			extra || {}
		);
		frappe.call({
			method: "imunocare_ecommerce.rastreio.api.evento",
			type: "POST",
			args: args,
		});
	}

	function _iniciarRastreio(primeiraVezNestaSessao) {
		var sessaoJaIniciada = false;
		try {
			sessaoJaIniciada = !!window.sessionStorage.getItem(STORAGE_SESSION);
		} catch (e) {
			/* trata como nova */
		}

		var extra = {};
		if (!sessaoJaIniciada) {
			extra = _contextoOrigem();
		}
		_enviarEvento(primeiraVezNestaSessao ? "consentimento_aceito" : "page_view", extra);

		_ligarCarrinho();
		_ligarCliquesLoja();
		_ligarHeartbeat();
	}

	function _ligarCarrinho() {
		frappe.call({
			method: "imunocare_ecommerce.rastreio.api.vincular_carrinho_atual",
			args: { session_id: _sessionId() },
		});
	}

	function _ligarCliquesLoja() {
		// Delegado no document: cobre botões renderizados após o load (listagem
		// de produtos, cart dropdown, etc.) sem tocar nos templates do webshop.
		$(document).on("click", ".btn-add-to-cart, .btn-add-to-cart-list", function () {
			var itemCode = $(this).attr("data-item-code");
			_enviarEvento("add_to_cart", { metadados: JSON.stringify({ item_code: itemCode }) });
		});
		$(document).on("click", ".remove-cart-item", function () {
			var itemCode = $(this).attr("data-item-code");
			_enviarEvento("remove_from_cart", { metadados: JSON.stringify({ item_code: itemCode }) });
		});
		$(document).on("click", 'a[href^="tel:"]', function () {
			_enviarEvento("call_click");
		});
		$(document).on("click", 'a[href*="wa.me"], a[href*="api.whatsapp.com"]', function () {
			_enviarEvento("whatsapp_click");
		});
	}

	function _ligarHeartbeat() {
		function ping() {
			if (document.visibilityState === "visible") {
				_enviarEvento("heartbeat");
			}
		}
		_heartbeatTimer = window.setInterval(ping, HEARTBEAT_MS);
		document.addEventListener("visibilitychange", function () {
			if (document.visibilityState === "visible" && !_heartbeatTimer) {
				_heartbeatTimer = window.setInterval(ping, HEARTBEAT_MS);
			}
		});
	}

	// Exposto para outros scripts do app (ex.: agendamento.js) amarrarem a
	// conversão à sessão SEM duplicar a lógica de consentimento/ids aqui.
	// Retorna null quando o rastreio não está ativo/consentido — os
	// chamadores devem tratar isso como "sem sessão para vincular" (nunca
	// bloqueante).
	window.ImunRastreio = {
		sessionId: function () {
			return normalizar_escolha(_lerConsentimento()) === "granted" && _config && _config.ativo ? _sessionId() : null;
		},
	};

	if (window.frappe && frappe.ready) {
		frappe.ready(iniciar);
	} else {
		document.addEventListener("DOMContentLoaded", iniciar);
	}
})();
