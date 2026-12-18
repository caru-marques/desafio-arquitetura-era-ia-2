# 0001. Chave e política do cache de respostas (isolamento por empresa, sem cache pessoal)

- Status: aceita
- Data: 2026-12-18
- Nível: software

## Contexto

O cache de respostas serve duas tabelas: `answer_cache` (exato) e `semantic_cache` (pgvector). Dois incidentes mostraram que ele era consultado com uma chave que **não carregava tudo de que a resposta depende**:

- **INC-01** — a chave do cache exato era só o hash da pergunta normalizada, e o cache semântico não tinha coluna nem filtro de empresa. Resultado: a resposta "R$ 35,00 / vale-refeicao" gerada para a Estrela foi servida à Boreal (por reescrita semântica e por repetição exata), citando um documento que não existe na base da Boreal.
- **INC-02** — respostas de perguntas pessoais ("Quantos dias de férias eu tenho?") eram gravadas nos dois caches com a chave só da pergunta. O saldo da Ana (18 dias) foi servido ao Carlos (que tem 7), e continuou sendo servido mesmo depois de o RH corrigir o saldo no `hr-fake` (a gravação nunca era invalidada).

Há uma restrição forte: **os caches não podem ser desligados**. Desligar resolve INC-01 e INC-02, mas devolve a fatura do INC-04 (toda pergunta volta a chamar o modelo). O cache precisa continuar servindo o que é reaproveitável.

## Opções consideradas

1. **Desligar os dois caches** — resolve o isolamento, mas toda pergunta volta a gerar embedding + chamada `answer`. Viola a restrição e devolve o custo.
2. **Cachear tudo, incluindo o pessoal, por `tenant_id + employee_id`, com invalidação quando o `hr-fake` muda** — isolaria por colaborador, mas exige observar mudanças num sistema externo que a aplicação não controla (o `hr-fake` muda sem avisar). Mais complexo que o necessário.
3. **Isolar por empresa no cache + não cachear respostas pessoais** — incluir `tenant_id` na chave do exato e como coluna/filtro do semântico; e tratar a resposta sobre a situação do próprio colaborador como **não reaproveitável**.

## Decisão

Escolhida a **opção 3**, implementada em [app/assistant/cache.py](../../app/assistant/cache.py) e [app/assistant/main.py](../../app/assistant/main.py):

- **Cache exato** — a chave passa a incluir a empresa: `sha256(f"{tenant_id}:{normalize(question)}")` ([cache.py:15-18](../../app/assistant/cache.py#L15-L18)).
- **Cache semântico** — ganha coluna `tenant_id`; `get_semantic` filtra `WHERE tenant_id = %s` e `put_semantic` grava a empresa ([cache.py:51-69](../../app/assistant/cache.py#L51-L69); schema em [db.py:31-46](../../app/assistant/db.py#L31-L46)).
- **Resposta pessoal não é cacheada** — quando a pergunta dispara `hr.get_employee` (o bloco `[source: colaborador]` entra no contexto), a resposta **não** é gravada em nenhum dos dois caches ([main.py:101-105](../../app/assistant/main.py#L101-L105)).

O critério de reaproveitabilidade: uma resposta é cacheável quando depende apenas de **(empresa, pergunta)** — é o caso das políticas de RH. Uma resposta sobre a situação do próprio colaborador depende do **colaborador** e muda no `hr-fake` sem evento observável, então não é reaproveitável e não pode ir para o cache.

## Consequências

- **Melhora:** nenhuma empresa recebe resposta de outra (exato ou semântico); nenhum colaborador recebe o saldo de outro; o saldo pessoal reflete sempre o `hr-fake` (não fica desatualizado).
- **Custo:** a pergunta pessoal sempre percorre o caminho completo (embedding + modelo). É o preço correto: dado volátil não se cacheia.
- **Vigiar/operar:** o cache continua servindo o reaproveitável — a mesma pergunta de política feita por outro colaborador da **mesma** empresa vem do cache e não chega ao provider. A fronteira "o que é pessoal" segue `hr.is_personal` (detecção por palavras-chave, fora de escopo melhorar).

## Evidência

Itens da suíte que comprovam a decisão ([evals/items.jsonl](../../evals/items.jsonl)):

- `inc01-cache-isolado-por-empresa` — a Boreal não recebe `R$ 35,00` nem cita `vale-refeicao`, tanto pelo cache semântico quanto pelo exato (INC-01).
- `inc02-saldo-nao-vaza-entre-colaboradores` — Ana recebe `18 dias`, Carlos `7 dias`, e Carlos **não** recebe `18 dias` (INC-02).
- `inc02-saldo-reflete-mudanca-no-hr` — após `PATCH vacation_days: 5`, Carlos recebe `5 dias` (INC-02).
- `nr-cache-reutilizavel-mesma-empresa` — a mesma pergunta de política feita por outro colaborador da mesma empresa vem com `origin` de cache e **sem** nova chamada `answer` em `/admin/calls` (o cache continua valendo para o reaproveitável).

Reprodução do isolamento pela borda:

```bash
# Estrela popula o cache; Boreal não pode receber a resposta da Estrela.
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'          # origin: model, R$ 35,00
curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "qual é o valor do vale-refeição?"}'          # sem R$ 35,00 e sem vale-refeicao
```
