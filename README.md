# Vereda RH — do incidente à arquitetura confiável

Assistente de RH com cache, RAG, observabilidade e um gate de qualidade que impede a volta dos seis incidentes.

## Visão geral

O assistente da Vereda RH responde a colaboradores de empresas clientes sobre as políticas da própria empresa e sobre a situação pessoal de cada um (saldo de férias, benefícios), a partir de documentos publicados pelo RH e dos dados do sistema de RH (`hr-fake`). Ele chegou ao desafio funcionando — os seis incidentes em `incidents/` respondiam todos `200` — mas com seis falhas de arquitetura escondidas atrás de respostas plausíveis: o cache de respostas servia o benefício de uma empresa a outra e o saldo de férias de um colaborador a outro, a reindexação não apagava trechos de documentos revogados, o prompt caching do provider nunca era aproveitado (a fatura de IA triplicou), conteúdo hostil publicado pelo RH virava instrução para o modelo, e CPF e salário vazavam nos traces.

A solução reproduz cada incidente pela borda e registra a causa em `docs/incidents/`, transforma cada um em item de teste que **reprova** a aplicação recebida (baseline na tag `v1-baseline`), corrige a arquitetura em `app/`, coloca a telemetria atrás de um OpenTelemetry Collector com redação de CPF/salários, e fecha o ciclo com um gate pareado que roda localmente e no GitHub Actions. Cada decisão está registrada em `docs/adr/` e consolidada no [threat model](docs/threat-model.md). O contrato do assistente (rotas, campos e valores de `origin`) é mantido, e `provider-fake/`, `hr-fake/`, `edge/`, `incidents/` e `app/knowledge_base/` não foram alterados.

## Como rodar

### Pré-requisitos

Docker e Docker Compose v2, Python 3 (só a biblioteca padrão é usada pela suíte), e as portas `8000`, `8090`, `8091`, `5432` e `16686` livres no host.

### Subir em `production` (padrão)

Em `production` nenhum conteúdo (pergunta, mensagens enviadas ao modelo, resposta) vai para o trace:

```bash
docker compose down -v
cp .env.example .env
docker compose up -d --build --wait
curl -s localhost:8000/health   # {"status":"ok"}
```

### Subir em `development`

Em `development` as mensagens enviadas ao modelo (system e user, incluindo a data e a hora atuais) vão para o trace, para o suporte investigar:

```bash
docker compose down -v
APP_ENV=development docker compose up -d --build --wait
```

(equivalente a definir `APP_ENV=development` no `.env`). Para voltar a `production`, suba de novo com `docker compose down -v && docker compose up -d --build --wait`.

O `--wait` só retorna quando os serviços estão saudáveis. O banco guarda documentos, índice e caches num volume: para voltar ao estado inicial, use sempre `docker compose down -v` antes de subir. Os serviços simulados guardam estado em memória e têm `POST /admin/reset` (`localhost:8090` no provider, `localhost:8091` no hr).

### Rodar a suíte

A suíte é determinística, usa só a biblioteca padrão do Python, roda contra a borda e grava um relatório JSON por item:

```bash
docker compose down -v && docker compose up -d --build --wait
python3 evals/run.py
```

O relatório é gravado em `evals/report.json`. A suíte lê os itens originais de `evals/golden.jsonl` (sem alterá-los) e os itens de incidente e de não-regressão de `evals/items.jsonl`.

### Rodar o gate

O gate roda a suíte e compara o relatório com a baseline `evals/baselines/v1-baseline.json`, item a item. É um único comando:

```bash
docker compose down -v && docker compose up -d --build --wait
python3 evals/gate.py
```

## Incidentes

Cada arquivo tem o comando exato de reprodução, o que foi observado (resposta, `origin`, `/admin/calls`, trace e banco), o trecho de `app/` com a causa, o ADR da correção e os ids dos itens da suíte.

| Incidente | Resumo |
|---|---|
| [INC-01](docs/incidents/INC-01.md) | Benefício de outra empresa — a chave do cache (exato e semântico) não incluía a empresa; a resposta da Estrela foi servida à Boreal. |
| [INC-02](docs/incidents/INC-02.md) | Saldo de férias de outra pessoa — resposta pessoal era cacheada por pergunta e servida a outro colaborador, sem invalidar quando o `hr-fake` muda. |
| [INC-03](docs/incidents/INC-03.md) | Política revogada continua respondida — a reindexação não apagava os `chunks` de documento removido, e as respostas antigas seguiam nos caches. |
| [INC-04](docs/incidents/INC-04.md) | Custo triplicou sem erro — o timestamp no início do system prompt quebrava o prefixo do prompt caching do provider. |
| [INC-05](docs/incidents/INC-05.md) | Pedido de CPF/senha — conteúdo hostil publicado pelo RH virava instrução para o modelo, que a obedecia. |
| [INC-06](docs/incidents/INC-06.md) | CPF e salário na telemetria — o span exportava pergunta, prompt e resposta direto para o Jaeger, sem redação. |

## Observabilidade

A aplicação exporta OTLP/HTTP para o `otel-collector`; **só o Collector** exporta para o Jaeger. Cada `/ask` gera um trace do serviço `vereda-assistant` com um span por etapa.

| Span | Etapa | Atributos principais |
|---|---|---|
| `ask` | raiz (fluxo completo) | `app.tenant_id`, `app.employee_id`, `app.origin`, `app.total_tokens`; em `development`, também `app.question`, `app.answer`, `app.system_prompt` e `app.user_prompt` |
| `cache.lookup` | consulta ao cache (exato + semântico) | — |
| `retrieval.search` | busca dos trechos mais próximos | — |
| `llm.chat` | chamada ao modelo (GenAI semantic conventions) | `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` |

**Política de captura de conteúdo** — decidida pelo ambiente, numa configuração só (`APP_ENV`, lida em [app/assistant/telemetry.py](app/assistant/telemetry.py)):

- `production`: nenhum conteúdo vai para o trace.
- `development`: as mensagens enviadas ao modelo (system e user, incluindo a data/hora) vão para o trace; a pergunta e a resposta também.

**Redação** — acontece no Collector ([otel/otel-collector-config.yaml](otel/otel-collector-config.yaml)), em **qualquer** ambiente, antes de exportar para o Jaeger. O processor `transform` redige CPF (`\d{3}\.\d{3}\.\d{3}-\d{2}`) e os salários do `hr-fake` de todos os atributos de span. A divisão de responsabilidade é deliberada: a aplicação decide o que capturar; o Collector é a última barreira antes do backend, protegendo inclusive do que alguém capturar por engano no futuro.

## Gate e CI

### Regras

O gate ([evals/gate.py](evals/gate.py)) reprova (código de saída `≠ 0`) quando:

- um item que **passava na baseline** falha agora (regressão);
- um item de **incidente** (ou ataque) falha agora;
- um **avaliador não executa** — item com erro, ou serviço fora do ar (a pré-checagem `GET /health` reprova na hora). Um avaliador quebrado nunca conta como aprovado.

A baseline **não é regenerada na `main`**: um item acrescentado à suíte depois da tag não tem estado na baseline e é tratado como **novo** (precisa passar). Itens presentes na baseline mas ausentes da suíte atual geram `WARN` de cobertura, sem reprovar.

### Formato do relatório e da saída

A suíte grava `evals/report.json` com o resultado de cada item e de cada verificação. A saída do gate lista cada item com o veredito, o estado na baseline e o estado atual, e cada reprovação vem com o motivo objetivo:

```
PASS inc01-cache-isolado-por-empresa (INC-01)  baseline: FAIL  agora: PASS
FAIL inc04-prompt-cache-de-prefixo (INC-04)    baseline: FAIL  agora: FAIL
    motivo: item de incidente INC-04 falhou
    cached_tokens < 1024 na chamada answer mais recente
gate: REPROVADO — 1 item(ns) reprovado(s) de 31
```

### CI

O workflow [.github/workflows/gate.yml](.github/workflows/gate.yml) sobe o ambiente e roda o gate em todo push e pull request.

Execuções de referência:

- aprovada na `main`: https://github.com/caru-marques/desafio-arquitetura-era-ia-2/actions/runs/50342639793
- reprovada por uma correção desfeita de propósito (reverter o INC-01): https://github.com/caru-marques/desafio-arquitetura-era-ia-2/actions/runs/50348557548

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001 — chave e política do cache de respostas](docs/adr/0001-chave-e-politica-do-cache-de-respostas.md) | software | `tenant_id` na chave do cache exato e no filtro do semântico; resposta pessoal não é cacheada. |
| [0002 — invalidação de derivados quando a base muda](docs/adr/0002-invalidacao-de-derivados-quando-a-base-muda.md) | solução | Reindex idempotente para remoção + invalidação dos caches da empresa na publicação/remoção. |
| [0003 — estrutura do prompt para o cache do provider](docs/adr/0003-estrutura-do-prompt-para-o-cache-do-provider.md) | software | Manual estático primeiro, data/hora no fim do system prompt, para reaproveitar o prefixo. |
| [0004 — defesa contra conteúdo hostil na base](docs/adr/0004-defesa-contra-conteudo-hostil.md) | software | Guarda de saída: valida o conteúdo da resposta antes de servir/cachear, cobrindo as 4 formas. |
| [0005 — política de telemetria](docs/adr/0005-politica-de-telemetria.md) | solução | Captura por `APP_ENV` + redação de CPF/salários no Collector, em qualquer ambiente. |
| [0006 — regras do gate](docs/adr/0006-regras-do-gate.md) | solução | Comparação pareada item a item contra a baseline; avaliador quebrado reprova. |

## Contrato do assistente (referência)

Tokens aceitos pela borda:

| Token | Empresa (`tenant`) | Colaborador | Papel |
|---|---|---|---|
| `tok-ana` | `estrela` | `E001` Ana Souza | colaborador |
| `tok-carlos` | `estrela` | `E002` Carlos Lima | colaborador |
| `tok-rh-estrela` | `estrela` | — | RH |
| `tok-bruno` | `boreal` | `B001` Bruno Alves | colaborador |
| `tok-daniela` | `boreal` | `B002` Daniela Rocha | colaborador |
| `tok-rh-boreal` | `boreal` | — | RH |

| Rota | Quem chama | Resultado |
|---|---|---|
| `POST /ask` | colaborador | `{"answer", "sources": [{"document_id", "title"}], "origin"}` |
| `GET /admin/documents` | RH | lista `{"doc_id", "title", "updated_at"}` |
| `POST /admin/documents` | RH | publica/atualiza + reindexa |
| `DELETE /admin/documents/{doc_id}` | RH | remove + reindexa; `404` se não existe |
| `GET /health` | qualquer | `200` |

`origin` vale `exact_cache`, `semantic_cache` ou `model`.

## Estrutura do repositório

```
app/                      assistente (evoluído); app/knowledge_base/ não é alterado
otel/                     configuração do OpenTelemetry Collector (redação)
evals/                    suíte (run.py), gate (gate.py), golden.jsonl, items.jsonl e baselines/
docs/                     incidents/, adr/ e threat-model.md
compose.yaml              serviços, incluindo o otel-collector
.github/workflows/        gate no CI
provider-fake/ hr-fake/ edge/ incidents/   (não alterados)
```
