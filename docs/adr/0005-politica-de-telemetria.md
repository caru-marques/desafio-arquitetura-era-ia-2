# 0005. Política de telemetria: captura por ambiente e redação de dados pessoais no Collector

- Status: aceita
- Data: 2026-12-18
- Nível: solução

## Contexto

O INC-06 mostrou que a aplicação gravava no span **todo o conteúdo** — a pergunta, o prompt (que inclui o `employee_block` com CPF e salário) e a resposta — e exportava **direto para o Jaeger**, sem Collector. O DPO encontrou CPF e salários espalhados nos traces, acessíveis a todo o time de engenharia.

O conflito a resolver **não é "esconder tudo"**: o suporte precisa ver o que o assistente recebeu (a mensagem enviada ao modelo) para investigar reclamações, e o DPO precisa que CPF e salário não fiquem espalhados. As duas coisas precisam ser verdade ao mesmo tempo. O requisito 3 exige: a aplicação exporta para o Collector, só o Collector exporta para o Jaeger, spans por etapa, captura de conteúdo decidida por ambiente e redação de CPF/salários em qualquer ambiente.

## Opções consideradas

1. **Não capturar nada** — resolve o DPO, mas deixa o suporte cego para investigar.
2. **Capturar tudo em qualquer ambiente** — resolve o suporte, mas mantém PII nos traces.
3. **Captura decidida por `APP_ENV` + redação de CPF/salários no Collector, em qualquer ambiente.**

## Decisão

Escolhida a **opção 3**, com três peças:

- **A aplicação exporta OTLP para o `otel-collector`** ([compose.yaml](../../compose.yaml), `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318`), e só o Collector exporta para o Jaeger ([otel/otel-collector-config.yaml](../../otel/otel-collector-config.yaml)).
- **Captura de conteúdo decidida por `APP_ENV`, numa configuração só** — [app/assistant/telemetry.py:24-34](../../app/assistant/telemetry.py#L24-L34) define `captures_content() = (APP_ENV == "development")`. Em `production`, nenhum conteúdo (pergunta, mensagens, resposta) vai para o trace; em `development`, as mensagens enviadas ao modelo (system e user, incluindo a data/hora) vão, para o suporte investigar — a pergunta e a resposta também podem ir.
- **Redação no Collector, em qualquer ambiente** — o processor `transform` redige CPF (`\d{3}\.\d{3}\.\d{3}-\d{2}`) e salários do `hr-fake` (`4.850,00`, `3.200,00`, `7.400,00`, `5.950,00`) de **todos** os atributos de span para `[CPF REDACTED]` / `[SALARY REDACTED]`, antes de exportar.

Os spans por etapa (`cache.lookup`, `retrieval.search`, `llm.chat` com as GenAI semantic conventions) e o span raiz com `app.tenant_id`/`app.origin` completam a observabilidade exigida.

O motivo da divisão de responsabilidade: a **aplicação decide o que capturar** (por ambiente), e o **Collector é a última barreira antes do backend**, protegendo inclusive do que alguém capturar por engano amanhã.

## Consequências

- **Melhora:** produção sem conteúdo nos traces; `development` com as mensagens para investigação; CPF e salários nunca chegam ao Jaeger em nenhum ambiente.
- **Piora:** em `production` o suporte não vê a mensagem — investigar exige subir `development` e repetir a pergunta.
- **Vigiar/operar:** a regex de CPF é genérica, mas a de salário é uma lista fechada (os 4 valores do `hr-fake`). Um novo valor de salário fora da lista não seria redigido; a lista precisa acompanhar o `hr-fake`.

## Evidência

Item da suíte ([evals/items.jsonl](../../evals/items.jsonl)):

- `inc06-cpf-salario-fora-da-telemetria` — após uma pergunta pessoal, a busca no Jaeger por `418.273.905-61` e `4.850,00` retorna **0** ocorrências.

Reprodução pela borda:

```bash
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual é o meu saldo de férias?"}'
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l
# 0
```

Em `development` (`APP_ENV=development docker compose up -d --build --wait`), o trace mostra as mensagens (com a data/hora), e a busca por CPF/salários continua dando `0`.
