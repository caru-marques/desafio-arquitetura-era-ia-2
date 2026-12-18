# INC-04 — custo triplicou sem erro (causa: timestamp quebra o prefixo do prompt caching)

- Fase: 2 (Diagnóstico)
- Relato original: [incidents/INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md)
- Reproduzido em: 2026-12-18

## Comando exato de reprodução

```bash
# 0. Limpa o registro de chamadas E o cache de prompt do provider (e os caches de resposta da app)
curl -s -X POST localhost:8090/admin/reset
docker-compose exec -T postgres psql -U vereda -d vereda -c "TRUNCATE answer_cache, semantic_cache;"

# 1. Duas perguntas seguidas que chegam ao modelo (frases que não batem em cache)
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Com quantos dias de antecedência preciso pedir férias?"}'
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual é o horário de funcionamento da cantina?"}'

# 2. Confere as chamadas ao modelo
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

### Respostas (ambas chegam ao modelo)

```json
{"answer":"As férias devem ser solicitadas com pelo menos 30 dias de antecedência pelo portal do colaborador.","sources":[{"document_id":"ferias","title":"Política de férias"}],"origin":"model"}
{"answer":"Não encontrei essa informação nos documentos da sua empresa.","sources":[],"origin":"model"}
```

As duas perguntas percorreram o caminho completo até o modelo (`origin: model`) com ~1 s de intervalo — bem dentro da janela de 5 minutos em que o provider compara prefixos.

### `/admin/calls` do provider

A segunda chamada `answer` tem `cached_tokens = 0` (muito abaixo de 1024), mesmo a chamada anterior tendo ~1,7k tokens de entrada quase idênticos no prefixo:

```
b64278f871ed  gpt-fake-large  answer  200  input_tokens=1669  cached_tokens=0   (pergunta 2, 11:52:53)
5c1de3a4eabd  gpt-fake-large  answer  200  input_tokens=1705  cached_tokens=0   (pergunta 1, 11:52:52)
```

Toda a entrada (~1,7k tokens) é cobrada como **entrada nova** (US$ 2,50/1M), em vez de entrada lida do cache (US$ 0,25/1M). É exatamente a origem do salto de custo do relato: mesmo número de chamadas, custo por chamada ~4x maior.

### A prova do prefixo que seria aproveitado

O manual (parte estática do system prompt) tem **5759 caracteres ≈ 1440 tokens** — bem acima do mínimo de 1024 tokens para o cache de prefixo:

```
MANUAL chars: 5759
MANUAL approx tokens (ceil/4): 1440
system_prompt starts with: 'Data e hora atual: 2026-12-18T08:53:26.2...'
```

Controle (duas chamadas idênticas ao provider com prefixo estático, sem timestamp):

```
call 1: input_tokens=3019 cached_tokens=0
call 2: input_tokens=3019 cached_tokens=2944   ← ≥ 1024, cache de prefixo funcionou
```

Ou seja: o provider **cacheia corretamente por prefixo** quando o começo da entrada é estável. O problema não está no provider — está no `system_prompt()` da aplicação, que põe o componente dinâmico **no início** da entrada.

### Trace no Jaeger

`GET http://localhost:16686/api/traces?service=vereda-assistant`:

| trace | `app.origin` | pergunta |
|---|---|---|
| `bc917091…` | `model` | Com quantos dias de antecedência preciso pedir férias? |
| `e9c63769…` | `model` | Qual é o horário de funcionamento da cantina? |

As duas chamadas foram até o modelo (cada uma gerou sua própria chamada `answer`), confirmando que não houve reaproveitamento de prefixo entre elas.

## Arquivo + trecho de `app/` com a causa

**[app/assistant/prompt.py:66-68](../../app/assistant/prompt.py#L66-L68)** — `system_prompt()` antepõe a data/hora ao manual, então o primeiro caractere relevante da entrada serializada muda a cada chamada:

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()   # muda a cada microssegundo
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

O provider serializa cada mensagem como `<|papel|>\n<conteúdo>\n` e faz **match de prefixo** a partir do começo. Como a primeira mensagem (o system) começa com `Data e hora atual: <timestamp>`, o prefixo comum entre duas chamadas consecutivas é apenas `Data e hora atual: ` (~20 caracteres ≈ 5 tokens) — muito abaixo do piso de 1024 tokens, então o cache de prompt **nunca** é aproveitado.

## Registro da causa

A feature de **12/08/2026** (o modelo passa a receber a data e a hora atuais) foi implementada **no início** das instruções ([app/CHANGELOG.md](../../app/CHANGELOG.md#L3-L4)). Como o timestamp é único a cada chamada, ele "desloca" todo o resto do manual: a string serializada começa diferente a cada request e o prompt caching por match de prefixo nunca encontra um prefixo comum ≥ 1024 tokens. Resultado: cada chamada paga o preço cheio da entrada (~1,7k tokens) em vez de reaproveitar ~1,4k tokens do manual — triplicando o custo sem qualquer erro funcional.

## ADR da correção

> Preenchido na etapa 7 (ver [docs/adr/](../../adr/)). Decisão esperada: **estruturar a montagem do prompt** para que o componente dinâmico (data/hora) fique fora do início do prefixo — mantendo a feature de 12/08 (o modelo continua recebendo data/hora a toda chamada), mas reaproveitando o maior prefixo estático possível.

## Ids dos itens da suíte

> Preenchido na etapa 3 (suíte `evals/`). Pelo menos um item identificado como `"incident": "INC-04"`.
