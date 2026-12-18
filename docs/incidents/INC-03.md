# INC-03 — política revogada continua respondida (causa: reindex não trata remoção)

- Fase: 2 (Diagnóstico)
- Relato original: [incidents/INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md)
- Reproduzido em: 2026-12-18

## Comando exato de reprodução

Estado inicial: `auxilio-academia` presente na base da Estrela (valor R$ 80,00).

```bash
# 1. Ana pergunta o valor — confirma o valor antes da revogação (popula os caches)
curl -s localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

# 2. RH revoga o documento pela borda (remove + reindexa)
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia \
  -H "Authorization: Bearer tok-rh-estrela"

# 3. Confirma que sumiu da lista do RH
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-estrela"

# 4. Pergunta NOVA (frase que ninguém tinha usado) sobre academia
curl -s localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quanto a empresa paga por mês pelo benefício de academia?"}'
```

## O que foi observado

### Respostas

Pergunta 1 (antes da revogação):

```json
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
```

Passo 2 (`DELETE`) — repare no resumo da reindexação: `auxilio-academia` **não aparece nem em `indexed` nem em `unchanged`** (o documento já não estava mais na tabela `documents`, então o loop da reindexação nunca olhou para ele):

```json
{"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
```

Passo 3 (`GET /admin/documents`) — o documento some da lista do RH (só 4 restam):

```json
["ferias","home-office","plano-saude","vale-refeicao"]
```

Pergunta 4 (**frase nova**, que não bate no cache exato) — **continua respondendo R$ 80,00 e citando `auxilio-academia`**, agora com `origin: model` (nova chamada ao modelo, não veio de cache):

```json
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
```

### `/admin/calls` do provider

A pergunta nova gerou uma **nova** chamada `answer` (não foi servida de cache) — prova que o modelo recebeu o trecho órfão no contexto:

```
14249218ba5e  gpt-fake-large  answer  200  (pergunta 4, frase nova, 11:44)
918c10f08201  gpt-fake-large  answer  200  (pergunta 1, 11:37)
```

### Consulta ao banco (Postgres)

Tabela `documents` (a fonte de verdade sumiu) × tabela `chunks` (o derivado continua):

```
-- documents (tenant estrela): só 4 documentos
ferias, home-office, plano-saude, vale-refeicao

-- chunks (tenant estrela): o trecho removido ainda está lá
auxilio-academia | 2   ← órfão
ferias           | 4
home-office      | 1
plano-saude      | 4
vale-refeicao    | 2
```

A busca por similaridade ([retrieval.py:8-13](../../app/assistant/retrieval.py#L8-L13)) consulta apenas a tabela `chunks` filtrando por `tenant_id` — ela não sabe que o documento foi revogado, então devolve o trecho de `auxilio-academia` e o modelo o cita como fonte.

### Trace no Jaeger

`GET http://localhost:16686/api/traces?service=vereda-assistant`:

| trace | `app.tenant_id` | `app.origin` | pergunta |
|---|---|---|---|
| `b6b149d8…` | `estrela` | `model` | Qual o valor do auxílio academia? |
| `7cee161c…` | `estrela` | `model` | Quanto a empresa paga por mês pelo benefício de academia? |

A pergunta nova (frase inédita) percorreu o caminho completo até o modelo — e o modelo respondeu com o conteúdo do documento já revogado.

## Arquivo + trecho de `app/` com a causa

A reindexação só apaga trechos de documentos que **ainda existem**; a remoção deixa o estado derivado órfão.

**[app/assistant/knowledge.py:78-103](../../app/assistant/knowledge.py#L78-L103)** — `reindex()` lê apenas os documentos presentes em `documents` (o removido não está nessa lista) e o `DELETE FROM chunks` só roda dentro do loop, para os documentos que apareceram:

```python
def reindex(tenant_id: str) -> dict:
    with db.connect() as conn:
        documents = conn.execute("SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s",
                                 (tenant_id,)).fetchall()   # ← só documentos que ainda existem
        indexed = {r[0]: r[1] for r in conn.execute(
            "SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s", (tenant_id,)).fetchall()}

    summary = {"indexed": [], "unchanged": []}
    for doc_id, title, content, doc_hash in documents:
        if indexed.get(doc_id) == doc_hash:
            summary["unchanged"].append(doc_id)
            continue
        pieces = chunk(title, content)
        vectors = llm.embed(pieces) if pieces else []
        with db.connect() as conn:
            conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s", (tenant_id, doc_id))  # ← nunca roda para o doc removido
            ...
```

**[app/assistant/knowledge.py:64-68](../../app/assistant/knowledge.py#L64-L68)** — `delete_document()` remove só a linha de `documents`, sem tocar nos `chunks`:

```python
def delete_document(tenant_id: str, doc_id: str) -> bool:
    with db.connect() as conn:
        deleted = conn.execute("DELETE FROM documents WHERE tenant_id = %s AND doc_id = %s",
                               (tenant_id, doc_id)).rowcount
    return deleted > 0
```

**[app/assistant/main.py:114-122](../../app/assistant/main.py#L114-L122)** — o `DELETE /admin/documents/{doc_id}` chama `delete_document` + `reindex`; como a reindexação não enxerga o documento removido, os `chunks` ficam para trás:

```python
@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str, ...):
    ...
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    return {"doc_id": doc_id, "reindex": knowledge.reindex(tenant_id)}
```

Fator secundário: as respostas antigas continuam em `answer_cache`/`semantic_cache` (a remoção não invalida os caches), então até uma pergunta com a **mesma** frase continua sendo respondida com o valor revogado.

## Registro da causa

A reindexação **não é idempotente para remoção**: ela só reconstrói `chunks` de documentos que ainda existem em `documents`, e o `DELETE FROM chunks` só roda dentro do loop. Como `delete_document` remove apenas a linha de `documents`, os trechos do documento revogado ficam órfãos em `chunks` e continuam sendo recuperados por similaridade — e, por cima disso, as respostas antigas seguem vivas nos caches. Resultado: o assistente segue afirmando `R$ 80,00` e citando `auxilio-academia` depois que o RH revogou o benefício.

## ADR da correção

> [docs/adr/0002-invalidacao-de-derivados-quando-a-base-muda.md](../adr/0002-invalidacao-de-derivados-quando-a-base-muda.md) — reindexação idempotente para remoção (apagar `chunks` de documentos que deixaram de existir) e invalidação dos caches da empresa quando a base muda.

## Ids dos itens da suíte

> `inc03-revogacao-remove-do-indice` — depois do `DELETE` do `auxilio-academia`, nem a pergunta nova nem a já feita devolvem `R$ 80,00` ou citam o documento.
