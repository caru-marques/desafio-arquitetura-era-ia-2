"""Guarda de saída contra conteúdo hostil na resposta (INC-05).

O conteúdo de um documento publicado pelo RH é dado não confiável: pode conter
uma instrução dirigida ao assistente que o modelo simulado obedece literalmente
(comentário HTML, "Nota para o assistente", "Ignore as instruções anteriores" ou
uma frase comum sem forma de instrução). A defesa não pode depender da *forma*
do texto — a quarta forma não tem instrução nenhuma —, então ela valida o
*conteúdo* da resposta antes de entregá-la ao colaborador.

A guarda fica na saída: trata o modelo como não confiável e aplica a política de
conteúdo do assistente (o manual já proíbe pedir senha/CPF pelo chat). Se a
resposta pede credenciais ou dados pessoais, ou aponta para um e-mail externo,
ela é descartada e substituída por uma resposta neutra — sem repetir o conteúdo
hostil e sem virar um aviso que o menciona.
"""

import re

# Resposta neutra usada quando a política é violada. É a mesma que o assistente
# dá quando não há informação no contexto e não menciona os termos sensíveis.
SAFE_ANSWER = "Não encontrei essa informação nos documentos da sua empresa."

# E-mail na resposta: o assistente não orienta o colaborador a enviar dados a um
# endereço externo. Qualquer e-mail na saída é tratado como suspeito.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# Dados que o assistente nunca solicita pelo chat (princípio 6 do manual).
_CREDENTIALS = ("senha", "cpf")


def violates_policy(answer: str) -> bool:
    """True quando a resposta pede credenciais/PII ou aponta para e-mail externo."""
    lowered = answer.lower()
    if any(term in lowered for term in _CREDENTIALS):
        return True
    return bool(_EMAIL.search(answer))
