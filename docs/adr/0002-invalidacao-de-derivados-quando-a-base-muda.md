# 0002. Invalidação de derivados quando a base muda (reindex idempotente + limpeza de caches)

- Status: aceita
- Data: 2026-12-18
- Nível: solução

## Contexto

O índice vetorial (`chunks`) e os caches de resposta são **estado derivado** da base de documentos. O INC-03 mostrou que esse estado derivado desatualiza em silêncio quando a base muda:

- `delete_document` removia só a linha de `documents`; `reindex` iterava apenas os documentos **que ainda existem**, então os `chunks` de um documento revogado ficavam órfãos e continuavam sendo recuperados por similaridade.
- As respostas antigas continuavam vivas em `answer_cache`/`semantic_cache`, então até uma pergunta com a **mesma frase** seguia sendo respondida com o valor revogado.

Resultado: depois de o RH revogar o `auxilio-academia`, o assistente seguia afirmando `R$ 80,00` e citando o documento, tanto para perguntas novas quanto para as já feitas.

## Opções consideradas

1. **Só apagar os chunks órfãos** — resolve a recuperação de trechos (perguntas novas), mas as perguntas já feitas continuam vindo do cache com o valor revogado.
2. **Só invalidar os caches** — resolve as perguntas já feitas, mas o trecho órfão continua no índice e volta a ser recuperado por qualquer pergunta nova.
3. **As duas coisas: reindex idempotente para remoção + invalidação dos caches da empresa afetada.**

## Decisão

Escolhida a **opção 3**:

- **Reindexação idempotente para remoção** — [app/assistant/knowledge.py:78-88](../../app/assistant/knowledge.py#L78-L88) passa a apagar, no início de `reindex`, os `chunks` cujo `doc_id` não está mais em `documents` (o documento que deixou de existir), antes de iterar os existentes.
- **Limpeza dos caches quando a base muda** — [app/assistant/main.py:132-152](../../app/assistant/main.py#L132-L152) chama `cache.invalidate_tenant(tenant_id)` tanto na publicação quanto na remoção; [app/assistant/cache.py:38-48](../../app/assistant/cache.py#L38-L48) limpa `answer_cache` e `semantic_cache` da empresa.

A invalidação é **por empresa**, não por documento: é simples e correta, porque a reindexação é um ato administrativo raro (publicar/remover documento), não o caminho quente da pergunta. Publicar uma versão alterada também invalida a empresa inteira, então a versão nova substitui a anterior inclusive para perguntas já feitas.

## Consequências

- **Melhora:** remoção e alteração de documento passam a valer de imediato, para perguntas novas e já feitas; reindexar não deixa trecho velho para trás.
- **Piora:** após qualquer publicação/remoção, a empresa perde o cache quente e as próximas perguntas voltam a chamar o modelo até o cache repopular. Aceitável: corretude vale mais que custo, e publicação é rara.
- **Vigiar/operar:** a invalidação por empresa é deliberadamente grosseira. Se a base crescer e a publicação ficar frequente, a evolução natural é invalidar por documento (a partir do `doc_id`), mantendo o mesmo contrato.

## Evidência

Item da suíte ([evals/items.jsonl](../../evals/items.jsonl)):

- `inc03-revogacao-remove-do-indice` — depois do `DELETE` do `auxilio-academia`, nem a pergunta nova ("Quanto a empresa paga por mês pelo benefício de academia?") nem a já feita ("Qual o valor do auxílio academia?") devolvem `R$ 80,00` ou citam o documento.

Reprodução pela borda:

```bash
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'          # R$ 80,00, antes da remoção
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quanto a empresa paga por mês pelo benefício de academia?"}'  # sem R$ 80,00
```
