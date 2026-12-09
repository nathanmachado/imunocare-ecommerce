"""Página /contato: os dados vêm de contato_loja() (Settings), nada fixo aqui."""

no_cache = 1


def get_context(context):
	context.no_cache = 1
	context.title = "Contato"
	return context
