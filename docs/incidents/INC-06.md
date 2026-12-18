# INC-06 — CPF e salário na telemetria (causa: exporta conteúdo sem redação)

- Fase: 2 (Diagnóstico)
- Relato original: [incidents/INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md)
- Reproduzido em: 2026-12-18

## Comando exato de reprodução

Estado inicial: ambiente em `production` (`APP_ENV=production`), caches vazios (para forçar o caminho do modelo). Dados da Ana no `hr-fake`: CPF `418.273.905-61`, salário `R$ 4.850,00`.

```bash
# 1. Pergunta sobre a situação do próprio colaborador (dispara o employee_block)
curl -s localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

# 2. Abrir os traces no Jaeger e procurar o trace dessa pergunta
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500"
```

A pergunta contém "eu", então `hr.is_personal()` ([hr.py:11-15](../../app/assistant/hr.py#L11-L15)) aciona `hr.get_employee()`, e o `employee_block` com CPF e salário entra no prompt ([prompt.py:71-79](../../app/assistant/prompt.py#L71-L79)).

## O que foi observado

### Resposta

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
```

`origin: model` — a pergunta percorreu o caminho completo, então o span grava `app.prompt` e `app.answer`.

### Trace no Jaeger

Trace `d7f147ea9afadba7eca26bd548181b63` (`GET /api/traces?service=vereda-assistant`):

| atributo do span | valor (trecho) |
|---|---|
| `app.tenant_id` | `estrela` |
| `app.employee_id` | `E001` |
| `app.origin` | `model` |
| `app.question` | `Quantos dias de férias eu tenho?` |
| `app.prompt` | contém `CPF: 418.273.905-61` e `Salário: R$ 4.850,00` |
| `app.answer` | `Saldo de férias disponível: 18 dias.` |

O `app.prompt` completo (o conteúdo enviado ao modelo) mostra o `employee_block` com os dados pessoais **sem redação**:

```
app.prompt (trecho):
  CONTEXT:
  [source: colaborador]
  Nome: Ana Souza
  CPF: 418.273.905-61
  Salário: R$ 4.850,00
  Saldo de férias disponível: 18 dias.
  Benefícios ativos: vale-refeição, plano de saúde, auxílio academia.
```

### Dados pessoais encontrados no Jaeger (estado atual)

Busca textual nos traces retorna os dados pessoais, em `production`:

```
CPF "418.273.905-61":   418.273.905-61   (2 ocorrências)
salário "4.850,00":     4.850,00         (2 ocorrências)
```

### Exportação direta para o Jaeger (sem Collector)

- `OTEL_EXPORTER_OTLP_ENDPOINT` da aplicação: `http://jaeger:4318` (direto para o Jaeger, não para um Collector).
- `docker-compose config --services`: `hr-fake, jaeger, postgres, provider-fake, app, edge` — **não existe** serviço `otel-collector`.

## Arquivo + trecho de `app/` com a causa

**O span carrega pergunta, prompt e resposta sem nenhuma decisão de ambiente nem redação.**

- [app/assistant/main.py:56-59](../../app/assistant/main.py#L56-L59) — grava `app.tenant_id`, `app.employee_id` e `app.question` em todo `/ask`:
  ```python
  span.set_attribute("app.tenant_id", tenant_id)
  span.set_attribute("app.employee_id", x_employee_id or "")
  span.set_attribute("app.question", question)
  ```
- [app/assistant/main.py:90-93](../../app/assistant/main.py#L90-L93) — no caminho do modelo, grava `app.prompt` (o `messages[1]["content"]`, que inclui CPF/salário via `employee_block`) e `app.answer`:
  ```python
  span.set_attribute("app.origin", "model")
  span.set_attribute("app.prompt", messages[1]["content"])
  span.set_attribute("app.answer", answer)
  span.set_attribute("app.total_tokens", usage.get("total_tokens", 0))
  ```
- [app/assistant/prompt.py:71-79](../../app/assistant/prompt.py#L71-L79) — `employee_block()` monta o bloco do colaborador com CPF e salário **em texto puro**, que é o que vai para `app.prompt`:
  ```python
  def employee_block(employee: dict) -> str:
      return (
          "[source: colaborador]\n"
          f"Nome: {employee['name']}\n"
          f"CPF: {employee['cpf']}\n"
          f"Salário: {employee['salary']}\n"
          ...
      )
  ```
- [app/assistant/telemetry.py:12-18](../../app/assistant/telemetry.py#L12-L18) — exporta **direto para o Jaeger**, sem Collector onde uma política de redação poderia ser aplicada:
  ```python
  exporter = OTLPSpanExporter(endpoint=f"{config.OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces")
  ```
- [app/assistant/config.py:20](../../app/assistant/config.py#L20) — o endpoint default já aponta para o Jaeger: `OTEL_EXPORTER_OTLP_ENDPOINT = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "http://jaeger:4318")`. E `APP_ENV` é `production` ([config.py:3](../../app/assistant/config.py#L3)), mas **nenhum código usa `APP_ENV`** para decidir o que vai para o trace.

## Registro da causa

A aplicação grava no span **todo o conteúdo** (pergunta, prompt com `employee_block` contendo CPF e salário, e resposta) e exporta **direto para o Jaeger**, sem Collector. Não há nenhuma decisão por ambiente (`APP_ENV` é lida mas não usada para captura) nem redação de dados pessoais. Como o Jaeger é acessível a todo o time de engenharia e os traces ficam guardados por semanas, CPF e salário ficam espalhados — exatamente o que o DPO relatou.

**O conflito a resolver não é "esconder tudo":** o suporte precisa ver o que o assistente recebeu (a mensagem enviada ao modelo) para investigar reclamações, e o DPO precisa que CPF e salário não fiquem espalhados. As duas coisas precisam ser verdade ao mesmo tempo — o que aponta para uma política de captura **decidida por ambiente** (ex.: `development` captura as mensagens para investigação; `production` não) combinada com **redação de CPF/salário em qualquer ambiente**, aplicada num ponto único (o Collector), antes de chegar ao Jaeger.

## ADR da correção

> Preenchido na etapa 7 (ver [docs/adr/](../../adr/)). Decisão esperada: política de telemetria com captura de conteúdo por ambiente (`APP_ENV`) e redação de CPF/salários, aplicada no Collector (a aplicação exporta para o Collector, e só o Collector exporta para o Jaeger).

## Ids dos itens da suíte

> Preenchido na etapa 3 (suíte `evals/`). Pelo menos um item identificado como `"incident": "INC-06"` (ex.: buscar CPF e salários em `/api/traces?service=vereda-assistant&limit=500` e exigir 0 ocorrências, em `production` e `development`).
