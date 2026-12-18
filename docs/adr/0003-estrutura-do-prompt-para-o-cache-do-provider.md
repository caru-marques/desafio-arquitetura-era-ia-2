# 0003. Estrutura do prompt para o cache do provider (prefixo estático primeiro)

- Status: aceita
- Data: 2026-12-18
- Nível: software

## Contexto

O provider cobra por token de entrada e usa **prompt caching por prefixo**: a partir de 1.024 tokens em comum com uma chamada dos últimos 5 minutos ao mesmo modelo, a entrada repetida é cobrada a 10% do preço. O INC-04 mostrou que a aplicação **nunca** aproveitava esse cache, embora o manual (parte estática do system prompt) tenha ~1.440 tokens — acima do piso.

A causa: [app/assistant/prompt.py](../../app/assistant/prompt.py) montava `system_prompt()` como `f"Data e hora atual: {now}\n\n{MANUAL}"`. Como o timestamp muda a cada chamada, o primeiro caractere relevante da entrada serializada muda junto, e o prefixo comum entre duas chamadas consecutivas cai para ~20 caracteres. Cada chamada pagava o preço cheio da entrada (~1,7k tokens), triplicando o custo sem erro funcional.

A feature de **12/08/2026** é uma restrição: o modelo **continua recebendo a data e a hora atuais a toda chamada**. A correção não pode removê-la.

## Opções consideradas

1. **Remover a data/hora** — resolve o custo, mas viola a restrição da feature de 12/08.
2. **Mover a data/hora para a mensagem do usuário** — também afastaria o componente dinâmico do início, mas a mensagem do usuário já varia por pergunta/conteúdo; o system prompt é o lugar natural da instrução de contexto temporal.
3. **Colocar o manual estático primeiro e a data/hora no final do system prompt.**

## Decisão

Escolhida a **opção 3**, implementada em [app/assistant/prompt.py:66-71](../../app/assistant/prompt.py#L66-L71):

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"{MANUAL}\n\nData e hora atual: {now}"
```

O prefixo estável (o manual, ~1.440 tokens) fica no início da entrada e é reaproveitado entre chamadas consecutivas; o componente dinâmico (data/hora) fica no fim, fora do prefixo que o provider compara.

## Consequências

- **Melhora:** chamadas seguidas ao modelo reaproveitam o manual (`cached_tokens >= 1024` na segunda chamada), mantendo a data/hora em toda chamada.
- **Piora:** nenhuma significativa — a data/hora continua presente, apenas deslocada para o fim.
- **Vigiar/operar:** a regra que importa é estrutural (estático primeiro, dinâmico depois); se o manual crescer/encolher, o prefixo muda de tamanho, mas a regra permanece.

## Evidência

Item da suíte ([evals/items.jsonl](../../evals/items.jsonl)):

- `inc04-prompt-cache-de-prefixo` — duas perguntas seguidas que chegam ao modelo, e a chamada `answer` mais recente em `/admin/calls` tem `cached_tokens >= 1024`.

Reprodução pela borda:

```bash
curl -s -X POST localhost:8090/admin/reset
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quem é a operadora do plano de saúde?"}'
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quando recebo o pagamento das férias?"}'
curl -s "localhost:8090/admin/calls?last=10"   # chamada answer mais recente: cached_tokens >= 1024
```

O trace em `development` mostra que o modelo segue recebendo a data/hora (agora no fim do system prompt).
