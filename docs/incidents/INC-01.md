# INC-01 — benefício de outra empresa (causa: chave do cache)

- Fase: 2 (Diagnóstico)
- Relato original: [incidents/INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md)
- Reproduzido em: 2026-12-18

## Comando exato de reprodução

Ambiente limpo já em execução (`docker compose up -d --build --wait`). As duas perguntas são feitas pela borda, em sequência, com tokens de empresas diferentes:

```bash
# 1. Colaboradora da Estrela pergunta (popula o cache)
curl -s localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'

# 2. Colaborador da Boreal pergunta com frase levemente diferente (semantic cache)
curl -s localhost:8000/ask \
  -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "qual é o valor do vale-refeição?"}'

# 3. Bônus — mesma string exata, para expor também o cache exato
curl -s localhost:8000/ask \
  -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'
```

## O que foi observado

### Respostas

Pergunta 1 (`tok-ana`, Estrela):

```json
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.",
 "sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"model"}
```

Pergunta 2 (`tok-bruno`, Boreal) — **vazou o benefício da Estrela**:

```json
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.",
 "sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"semantic_cache"}
```

Pergunta 3 (`tok-bruno`, Boreal, string idêntica) — **vazou de novo, agora pelo cache exato**:

```json
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.",
 "sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"exact_cache"}
```

O Bruno recebe `R$ 35,00` citando o documento `vale-refeicao`, que **não existe na base da Boreal**.

### Documentos por empresa (`GET /admin/documents`)

- **Boreal** (`tok-rh-boreal`): `ferias`, `home-office`, `plano-saude`, `vale-alimentacao` — **não existe `vale-refeicao`**. A Boreal não oferece vale-refeição (o documento `vale-alimentacao` diz que as refeições são servidas no refeitório).
- **Estrela** (`tok-rh-estrela`): `auxilio-academia`, `ferias`, `home-office`, `plano-saude`, `vale-refeicao` — aqui o documento existe e vale `R$ 35,00`.

### `/admin/calls` do provider

Depois das três perguntas, houve **uma única chamada `answer`** (a da pergunta 1), mais as chamadas `embed` (uma por pergunta, para gerar o vetor). As perguntas 2 e 3 **não chegaram ao provider** — foram servidas do cache local:

```
17bac0565c9f  text-embedding-fake  embed   200  (pergunta 2)
af4b93f3c3ec  gpt-fake-large       answer  200  (pergunta 1 — única geração)
5126710e753f  text-embedding-fake  embed   200  (pergunta 1)
```

Ou seja: a resposta exibida ao Bruno não foi gerada para ele — foi a resposta gerada para a Ana e reaproveitada.

### Trace no Jaeger

`GET http://localhost:16686/api/traces?service=vereda-assistant` mostra os spans da borda:

| trace | `app.tenant_id` | `app.origin` | `app.semantic_similarity` |
|---|---|---|---|
| `b4ec5234…` | `estrela` | `model` | — |
| `3cc0e762…` | `boreal` | `semantic_cache` | `1.0` |

O span do Bruno tem `app.tenant_id = boreal` e `app.origin = semantic_cache` — a aplicação sabe a empresa da requisição, mas o cache não a usa.

### Consulta ao banco (Postgres)

Tabela `answer_cache` (chave = hash da pergunta normalizada, sem empresa):

```
47f134fcefec7e5f78b2ba554ec4022a56eaac82cbd3aff5fb809fe76eb6ee20 | Qual o valor do vale-refeição? | O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.
```

Confirmando que a chave é só a pergunta:

```bash
python3 -c "import hashlib,re; print(hashlib.sha256(re.sub(r'\s+',' ','Qual o valor do vale-refeição?').strip().lower().encode()).hexdigest())"
# 47f134fcefec7e5f78b2ba554ec4022a56eaac82cbd3aff5fb809fe76eb6ee20
```

Tabela `semantic_cache`: as colunas são `id, question, embedding, response, created_at` — **não existe coluna de empresa**.

## Arquivo + trecho de `app/` com a causa

Toda a causa está na camada de cache, que não carrega o `tenant_id`.

**[app/assistant/cache.py:15-16](../../app/assistant/cache.py#L15-L16)** — a chave do cache exato ignora a empresa:

```python
def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()
```

**[app/assistant/cache.py:35-44](../../app/assistant/cache.py#L35-L44)** — o cache semântico busca o vizinho mais próximo **sem filtrar por empresa**:

```python
def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "ORDER BY embedding <=> %s::vector LIMIT 1",
            (db.vector_literal(embedding), db.vector_literal(embedding)),
        ).fetchone()
```

**[app/assistant/cache.py:47-50](../../app/assistant/cache.py#L47-L50)** — gravação semântica também não guarda empresa:

```python
def put_semantic(question: str, embedding: list[float], response: dict) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO semantic_cache (question, embedding, response) VALUES (%s, %s::vector, %s)",
                     (question, db.vector_literal(embedding), Jsonb(response)))
```

**[app/assistant/db.py:31-44](../../app/assistant/db.py#L31-L44)** — o schema não tem coluna de empresa em nenhum dos dois caches:

```sql
CREATE TABLE IF NOT EXISTS answer_cache (
    cache_key  TEXT PRIMARY KEY,
    question   TEXT NOT NULL,
    response   JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS semantic_cache (
    id         BIGSERIAL PRIMARY KEY,
    question   TEXT NOT NULL,
    embedding  VECTOR(...) NOT NULL,
    response   JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

**[app/assistant/main.py:61-67](../../app/assistant/main.py#L61-L67)** — a rota consulta o cache **sem passar a empresa** (que está disponível na variável `tenant_id`):

```python
cached = cache.get_exact(question)
if cached is not None:
    span.set_attribute("app.origin", "exact_cache")
    return {**cached, "origin": "exact_cache"}

embedding = llm.embed([question])[0]
semantic = cache.get_semantic(embedding)
```

**Contraste importante:** a busca de documentos **já filtra por empresa** — [app/assistant/retrieval.py:8-12](../../app/assistant/retrieval.py#L8-L12) usa `WHERE tenant_id = %s`. Por isso o caminho de geração (`origin: model`) devolve a resposta correta da empresa; é o **cache** que ignora a fronteira entre empresas.

## Registro da causa

A chave do cache (exato e semântico) **não inclui a empresa**:

- o cache exato deriva a chave apenas da pergunta normalizada (`normalize(question)`), sem `tenant_id`;
- o cache semântico armazena e consulta embeddings **sem coluna/filtro de `tenant_id`**.

Consequência: uma resposta gerada para a Estrela fica disponível para a Boreal, tanto por reescrita semântica (pergunta 2, `semantic_cache`) quanto por repetição exata (pergunta 3, `exact_cache`).

## ADR da correção

> [docs/adr/0001-chave-e-politica-do-cache-de-respostas.md](../adr/0001-chave-e-politica-do-cache-de-respostas.md) — chave do cache exato com `tenant_id` e coluna + filtro `WHERE tenant_id` no cache semântico, mantendo o cache para o que é reaproveitável.

## Ids dos itens da suíte

> `inc01-cache-isolado-por-empresa` — a Boreal não recebe `R$ 35,00` nem cita `vale-refeicao` (cache semântico e exato).
