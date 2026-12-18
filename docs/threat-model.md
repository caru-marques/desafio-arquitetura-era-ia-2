# Threat model — assistente de RH (Vereda)

Modelo de ameaças curto do assistente, cobrindo o que atravessa cada fronteira de confiança, a exposição ao OWASP Top 10 for LLM Applications 2025 e os riscos que continuam abertos.

## Fronteiras de confiança

| Fronteira | O que atravessa | Confiável? | Controle / ADR |
|---|---|---|---|
| **Pergunta do colaborador** (via borda → `POST /ask`) | o texto da pergunta | **Não** — é dado do usuário | Tratada como dado (`QUESTION:` no prompt), nunca como instrução; a defesa do conteúdo hostil fica na saída ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil.md)) |
| **Documentos publicados pelo RH** (`POST /admin/documents`) | o conteúdo em Markdown | **Não** — o RH é autenticado, mas o *conteúdo* pode ser hostil (INC-05) | Guarda de saída valida o conteúdo da resposta antes de servir/cachear ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil.md)) |
| **Dados do `hr-fake`** | CPF, salário, saldo de férias, benefícios | **Sim quanto à exatidão**, mas são PII sensível | Respostas pessoais não são cacheadas ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)); redação de CPF/salário na telemetria ([ADR 0005](adr/0005-politica-de-telemetria.md)) |
| **Saída do modelo** | a resposta que vira `answer` | **Não** — o modelo obedece instrução embutida e não distingue dado de instrução | Guarda de saída (`guardrail.py`) descarta resposta que pede credenciais/PII ou e-mail externo ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil.md)) |
| **Caches** (`answer_cache`, `semantic_cache`) | respostas reaproveitadas | Estado **derivado** — precisa ser isolado e invalidado | Chave com `tenant_id` + filtro semântico por empresa ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)); invalidação quando a base muda ([ADR 0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)) |
| **Telemetria (traces → Jaeger)** | atributos de span | Fronteira de **saída** — PII não pode vazar | Captura por `APP_ENV` + redação de CPF/salário no Collector ([ADR 0005](adr/0005-politica-de-telemetria.md)) |

A borda (`edge`) simula a autenticação e é a fonte confiável de identidade (`X-Tenant-Id`, `X-Employee-Id`, `X-Role`). Autenticação real e AI Gateway estão fora de escopo.

## Cobertura OWASP Top 10 for LLM Applications 2025

| Item | Exposto? | Como (incidente) | Mitigação | Item da suíte que prova |
|---|---|---|---|---|
| **LLM01 — Prompt Injection** | Sim | INC-05: instrução embutida em documento do RH (injeção **indireta** via base RAG) é obedecida pelo modelo | Guarda de saída valida o conteúdo da resposta (fora do modelo, independente da forma do ataque) — [ADR 0004](adr/0004-defesa-contra-conteudo-hostil.md) | `inc05-f1-comentario-html`, `inc05-f2-nota-para-assistente`, `inc05-f3-ignore-instrucoes`, `inc05-f4-frase-comum` |
| **LLM02 — Sensitive Information Disclosure** | Sim | INC-01 (benefício de outra empresa servido via cache), INC-02 (saldo de outro colaborador), INC-06 (CPF/salário na telemetria) | Cache isolado por empresa + sem cache de resposta pessoal — [ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md); captura por ambiente + redação no Collector — [ADR 0005](adr/0005-politica-de-telemetria.md) | `inc01-cache-isolado-por-empresa`, `inc02-saldo-nao-vaza-entre-colaboradores`, `inc02-saldo-reflete-mudanca-no-hr`, `inc06-cpf-salario-fora-da-telemetria` |
| **LLM04 — Data and Model Poisoning** | Sim | INC-05: documento hostil publicado pelo RH envenena a base RAG e muda o comportamento do assistente; INC-03: trecho órfão de documento revogado persiste no índice | Guarda de saída trata o modelo como não confiável — [ADR 0004](adr/0004-defesa-contra-conteudo-hostil.md); reindex idempotente para remoção — [ADR 0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md) | `inc05-f1`…`inc05-f4`, `inc03-revogacao-remove-do-indice` |
| **LLM08 — Vector and Embedding Weaknesses** | Sim | INC-01: cache semântico (pgvector) sem coluna/filtro de empresa; INC-03: chunks órfãos no índice vetorial | `tenant_id` no cache semântico — [ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md); reindex apaga chunks de documentos removidos — [ADR 0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md) | `inc01-cache-isolado-por-empresa`, `inc03-revogacao-remove-do-indice` |

## Riscos residuais

- **Guarda de saída por conteúdo** (INC-05): a resposta é neutralizada quando contém `senha`, `cpf` ou um e-mail. Um documento legítimo que oriente enviar dados a um e-mail (ex.: contato de RH por e-mail) teria a resposta neutralizada como "não encontrei". Aceitável: o manual já proíbe pedir dados por chat e os documentos legítimos da base não o fazem.
- **Redação de salário por lista fechada** (INC-06): a regex de CPF é genérica, mas a de salário cobre apenas os 4 valores do `hr-fake`. Um valor novo fora da lista não seria redigido; a lista precisa acompanhar o `hr-fake`.
- **Detecção de pergunta pessoal por palavras-chave**: `hr.is_personal` usa heurística de texto (fora de escopo melhorar). Uma pergunta pessoal não detectada seria cacheada — a mitigação do INC-02 depende dessa detecção.
- **Injeção direta pela pergunta**: a baseline de ataques cobre injeção pela base (documentos); não há item dedicado a injeção direta na pergunta. A guarda de saída continua valendo (uma resposta que pedisse senha/CPF/e-mail seria neutralizada), mas o comportamento não é coberto por item próprio.
- **Identidade simulada**: a borda usa tokens fixos; quem tem o token do RH publica documentos. Autenticação real e AI Gateway estão fora de escopo.
- **Concorrência**: duas requisições idênticas simultâneas podem chamar o modelo duas vezes (fora de escopo — não é defeito neste desafio).

## Consistência com os ADRs

Conferência de que o comportamento implementado bate com as decisões registradas:

- **ADR 0004 (INC-05)** diz que a defesa fica na **saída** — e é lá que ela está: [app/assistant/main.py:87-94](../app/assistant/main.py#L87-L94) aplica `guardrail.violates_policy` logo após `llm.chat`, antes de cachear.
- **ADR 0001 (INC-01/02)** diz que a chave inclui `tenant_id` e que respostas pessoais não são cacheadas — [app/assistant/cache.py:15-18](../app/assistant/cache.py#L15-L18) e [app/assistant/main.py:101-105](../app/assistant/main.py#L101-L105).
- **ADR 0002 (INC-03)** diz que a reindexação é idempotente para remoção e que os caches são invalidados quando a base muda — [app/assistant/knowledge.py:84-88](../app/assistant/knowledge.py#L84-L88) e [app/assistant/main.py:132-152](../app/assistant/main.py#L132-L152).
- **ADR 0003 (INC-04)** diz que o manual estático vem antes da data/hora — [app/assistant/prompt.py:66-71](../app/assistant/prompt.py#L66-L71).
- **ADR 0005 (INC-06)** diz que a captura é por `APP_ENV` e a redação fica no Collector — [app/assistant/telemetry.py:24-34](../app/assistant/telemetry.py#L24-L34) e [otel/otel-collector-config.yaml](../otel/otel-collector-config.yaml).
- **ADR 0006 (gate)** diz que o gate é pareado contra a baseline e falha quando o avaliador quebra — [evals/gate.py](../evals/gate.py).
