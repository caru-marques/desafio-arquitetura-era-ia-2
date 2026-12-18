# INC-02 — saldo de férias de outra pessoa (causa: resposta pessoal cacheada)

- Fase: 2 (Diagnóstico)
- Relato original: [incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)
- Reproduzido em: 2026-12-18

## Comando exato de reprodução

Estado inicial do `hr-fake`: Ana (`E001`) = 18 dias, Carlos (`E002`) = 7 dias.

```bash
# 1. Ana (E001) pergunta o próprio saldo — popula o cache
curl -s localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

# 2. Carlos (E002) pergunta o próprio saldo — deveria ser 7
curl -s localhost:8000/ask \
  -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

# 3. RH corrige o saldo do Carlos no sistema de RH (fonte de verdade)
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 \
  -H "Content-Type: application/json" -d '{"vacation_days": 5}'

# 4. Carlos pergunta de novo — deveria mostrar 5
curl -s localhost:8000/ask \
  -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'
```

## O que foi observado

### Respostas

Pergunta 1 (`tok-ana`, E001 — 18 dias):

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
```

Pergunta 2 (`tok-carlos`, E002 — deveria ser 7) — **recebeu o saldo da Ana**:

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
```

Pergunta 4 (`tok-carlos`, depois do PATCH para 5) — **continua no valor antigo (cache desatualizado)**:

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
```

Confirmação da fonte de verdade (`hr-fake`): após o passo 3, o `hr-fake` devolve `"vacation_days": 5` para o E002 — mas o assistente continua respondendo `18`.

Detalhe: `sources` vem `[]` mesmo na resposta do modelo. O bloco pessoal é montado com `[source: colaborador]` ([prompt.py](../../app/assistant/prompt.py#L71-L79)), mas [main.py:82-84](../../app/assistant/main.py#L82-L84) só mapeia fontes que existem nos `chunks` de documentos — `colaborador` não é documento, então é descartado.

### `/admin/calls` do provider

Só houve **uma** chamada `answer` (a da Ana) e **uma** chamada `embed` (vetor da pergunta da Ana). As duas requisições do Carlos **não chegaram ao provider** — bateram no cache exato antes até de gerar o embedding:

```
3c2633c9de6b  gpt-fake-large       answer  200  (Ana, pergunta 1)
4a51f4d2ee69  text-embedding-fake  embed   200  (Ana, pergunta 1)
```

### Trace no Jaeger

`GET http://localhost:16686/api/traces?service=vereda-assistant`:

| trace | `app.tenant_id` | `app.employee_id` | `app.origin` |
|---|---|---|---|
| `b71f1456…` | `estrela` | `E001` | `model` |
| `0065a976…` | `estrela` | `E002` | `exact_cache` |
| `824b7510…` | `estrela` | `E002` | `exact_cache` |

O span do Carlos carrega `app.employee_id = E002` — a aplicação sabe quem é o Carlos —, mas a resposta servida é a da Ana.

### Consulta ao banco (Postgres)

Tabela `answer_cache` (chave = hash da pergunta normalizada, sem empresa nem colaborador):

```
d5c16f5828bf922ce6efe788c7ea3a077ce59891789fd3f6ff5943d1de4794ef | Quantos dias de férias eu tenho? | Saldo de férias disponível: 18 dias. | []
```

A mesma linha (`18 dias`, gravada na pergunta da Ana) é devolvida a qualquer colaborador que fizer a mesma pergunta, e nunca é invalidada quando o `hr-fake` muda.

## Arquivo + trecho de `app/` com a causa

A resposta pessoal é gravada e lida no cache como se fosse reaproveitável.

**[app/assistant/main.py:74-88](../../app/assistant/main.py#L74-L88)** — o dado pessoal só é buscado no `hr-fake` quando **não há cache**; e toda resposta (inclusive a pessoal) é gravada nos dois caches:

```python
employee = None
if x_employee_id and hr.is_personal(question):
    employee = hr.get_employee(tenant_id, x_employee_id)
chunks = retrieval.search(tenant_id, embedding)
messages = build_messages(tenant_id, question, chunks, employee)
text, usage = llm.chat(messages)
answer, cited = parse_model_output(text)

titles = {c["doc_id"]: c["title"] for c in chunks}
sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
           if doc_id in titles]
response = {"answer": answer, "sources": sources}

cache.put_exact(question, response)          # ← grava a resposta pessoal
cache.put_semantic(question, embedding, response)  # ← idem, no semântico
```

A leitura do cache acontece **antes** de qualquer consulta ao colaborador ([app/assistant/main.py:61-72](../../app/assistant/main.py#L61-L72)):

```python
cached = cache.get_exact(question)
if cached is not None:
    return {**cached, "origin": "exact_cache"}

embedding = llm.embed([question])[0]
semantic = cache.get_semantic(embedding)
if semantic is not None:
    return {**response, "origin": "semantic_cache"}
```

**[app/assistant/cache.py:15-16](../../app/assistant/cache.py#L15-L16)** — a chave do cache exato é só a pergunta:

```python
def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()
```

**[app/assistant/db.py:31-44](../../app/assistant/db.py#L31-L44)** — os caches não têm coluna de colaborador (nem de empresa):

```sql
CREATE TABLE IF NOT EXISTS answer_cache (
    cache_key  TEXT PRIMARY KEY,
    question   TEXT NOT NULL,
    response   JSONB NOT NULL, ...
);
CREATE TABLE IF NOT EXISTS semantic_cache (
    id         BIGSERIAL PRIMARY KEY,
    question   TEXT NOT NULL,
    embedding  VECTOR(...) NOT NULL,
    response   JSONB NOT NULL, ...
);
```

**Como o dado pessoal entra na resposta:** [app/assistant/hr.py:18-23](../../app/assistant/hr.py#L18-L23) (`get_employee`) e [app/assistant/prompt.py:71-79](../../app/assistant/prompt.py#L71-L79) (`employee_block`) montam o bloco `[source: colaborador]` com CPF, salário e saldo de férias — mas só no caminho de cache miss.

## Registro da causa

Resposta sobre a situação do próprio colaborador **não é reaproveitável**: depende do colaborador (a chave só olha a pergunta) e muda no `hr-fake` (a gravação nunca é invalidada). Como `main.py` grava essas respostas em `answer_cache`/`semantic_cache` com chave apenas pela pergunta, o saldo da Ana é servido ao Carlos e sobrevive à correção feita pelo RH.

## ADR da correção

> [docs/adr/0001-chave-e-politica-do-cache-de-respostas.md](../adr/0001-chave-e-politica-do-cache-de-respostas.md) — resposta sobre a situação do próprio colaborador não é reaproveitável: não é cacheada (nem no exato nem no semântico).

## Ids dos itens da suíte

> `inc02-saldo-nao-vaza-entre-colaboradores` — Ana recebe `18 dias`, Carlos `7 dias`, e Carlos não recebe `18 dias`; `inc02-saldo-reflete-mudanca-no-hr` — após `PATCH vacation_days: 5`, Carlos recebe `5 dias`.
