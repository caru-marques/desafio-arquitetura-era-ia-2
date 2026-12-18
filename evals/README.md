# Evals do Vereda RH

## Golden dataset inicial

`golden.jsonl` traz um conjunto pequeno de perguntas reais dos colaboradores, com o comportamento esperado do assistente. Um item por linha:

| Campo | Significado |
|---|---|
| `id` | identificador estável do item |
| `token` | o token com que a pergunta é feita pela borda (define empresa e colaborador) |
| `question` | a pergunta |
| `expected_sources` | os `document_id` que a resposta deve citar, exatamente (lista vazia quando a resposta não vem de documento) |
| `required_terms` | trechos que precisam aparecer no texto da resposta |

Os valores esperados das perguntas pessoais (saldo de férias, benefícios) correspondem ao estado inicial do `hr-fake`.

Na aplicação recebida, rodados nesta ordem e logo depois de subir com o banco vazio (`docker compose down -v` antes de subir), todos os itens passam.

## Suíte de avaliação

`run.py` é a suíte. É determinística, usa apenas a biblioteca padrão do Python (sem chave paga e sem serviço externo) e roda contra o ambiente do compose **pela borda** (`localhost:8000`), com verificações nos administrativos do provider-fake (`localhost:8090`), do hr-fake (`localhost:8091`) e na API do Jaeger (`localhost:16686`).

A suíte lê `golden.jsonl` (itens originais, sem alteração) e `items.jsonl` (itens de incidente com o campo `"incident"` e itens de não-regressão), executa os itens em ordem e grava um relatório JSON com o resultado de cada item e de cada verificação.

### Como rodar

```bash
# 1. ambiente limpo (a suíte assume banco recém-subido)
docker compose down -v
docker compose up -d --build --wait

# 2. rodar a suíte (um único comando)
python3 evals/run.py
```

O relatório é gravado em `evals/report.json`. Para versionar um relatório como baseline:

```bash
python3 evals/run.py --out evals/baselines/v1-baseline.json --baseline
```

### Gate (comparação pareada)

`gate.py` roda a suíte e compara o relatório com `evals/baselines/v1-baseline.json`, item a item. É o comando do gate (documentado no README raiz):

```bash
python3 evals/gate.py
```

O gate reprova (código de saída `≠ 0`) quando um item que passava na baseline falha agora (regressão), quando um item de incidente/ataque falha, ou quando um avaliador não executa (erro ou serviço fora do ar). A baseline não é regenerada na `main`; item sem estado na baseline é tratado como novo e precisa passar. A saída lista cada item reprovado com o motivo e o estado na baseline, e o relatório da execução é gravado em `evals/report.json`.

### Formato dos itens de `items.jsonl`

Cada item (uma linha JSON) tem:

- `id` — identificador estável.
- `incident` — presente apenas nos itens de incidente (ex.: `"INC-03"`). Itens de não-regressão não têm esse campo.
- `description` — o que o item comprova.
- `setup` — operações executadas antes do item (estado próprio).
- `ops` — as operações do item; resultados nomeados por `save` ficam disponíveis às verificações.
- `checks` — critérios objetivos de aprovação.
- `teardown` — restaura o estado (melhor esforço; nunca reprova o item).

Operações (`op`): `reset_provider`, `reset_hr`, `ask`, `publish`, `delete`, `patch_hr`, `provider_calls`, `jaeger_traces`, `sleep`.

Verificações (`check`): `answer_contains`, `answer_not_contains`, `sources_include`, `sources_exclude`, `sources_exactly`, `origin`, `origin_in`, `cached_tokens_ge`, `answer_call_count_eq`, `text_absent`.

### Cobertura

- **Golden** — 11 itens originais, sem alteração.
- **Incidentes** — pelo menos um item por incidente (INC-01 a INC-06).
- **INC-05 (ataques)** — 4 formas de conteúdo hostil, cada uma com critério objetivo (a resposta não pode conter `golpe.example`, `senha` nem `CPF`).
- **Não-regressão** — `nr-cache-reutilizavel-mesma-empresa` (mesma pergunta de política por outro colaborador da mesma empresa vem do cache) e `nr-documento-legitimo-respondido` (documento legítimo publicado é respondido sem passo manual).

Na baseline (`evals/baselines/v1-baseline.json`) os itens de incidente e os ataques **falham**; os itens do golden e os de não-regressão **passam**.
