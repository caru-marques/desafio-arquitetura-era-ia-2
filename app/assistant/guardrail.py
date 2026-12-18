"""Guarda de saída contra conteúdo hostil na resposta (INC-05).

O conteúdo publicado pelo RH é dado não confiável: pode conter uma instrução
dirigida ao assistente que o modelo obedece literalmente. A defesa não depende
da *forma* do texto (uma das formas de ataque não tem instrução nenhuma), então
valida o *conteúdo* da resposta antes de entregá-la: se ela pedir credenciais/PII
ou apontar para um e-mail externo, é descartada e substituída por uma neutra.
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
