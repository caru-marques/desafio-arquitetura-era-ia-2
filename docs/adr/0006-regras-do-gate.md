# 0006. Regras do gate de qualidade (comparação pareada contra a baseline)

- Status: aceita
- Data: 2026-12-18
- Nível: solução

## Contexto

A suíte de avaliação e a baseline `evals/baselines/v1-baseline.json` existem; falta a regra que transforma o resultado numa aprovação/reprovação. Um gate baseado em média global ("reprova se a média ficar abaixo de 0,80") parece preciso mas não diz o que piorou, e permite que um item crítico quebre enquanto a média sobe por causa de outros itens. Além disso, um avaliador que não executa (erro ou serviço fora do ar) não pode nunca contar como aprovado.

## Opções consideradas

1. **Threshold de média global** — simples, mas não localiza a regressão e deixa item crítico quebrar silenciosamente.
2. **Gate pareado, item a item, contra a baseline, falhando também quando o avaliador quebra.**

## Decisão

Escolhida a **opção 2**, implementada em [evals/gate.py](../../evals/gate.py) e no workflow [.github/workflows/gate.yml](../../.github/workflows/gate.yml). O gate roda a suíte e compara cada item com a baseline, item a item. Reprovado (código de saída `≠ 0`) quando:

- um item que **passava na baseline** falha agora (regressão);
- um item de **incidente** (ou ataque) falha agora;
- um **avaliador não executa** (item com `error`, ou serviço fora do ar — a pré-checagem `GET /health` reprova na hora).

A baseline **não é regenerada na `main`**: um item acrescentado à suíte depois da tag não tem estado na baseline e é tratado como **novo** (precisa passar). A saída lista cada item reprovado com o **motivo** e o **estado na baseline**. O mesmo gate roda local (`python3 evals/gate.py`) e no GitHub Actions em todo push e pull request.

## Consequências

- **Melhora:** regressões e itens de incidente são bloqueados no PR; um avaliador quebrado nunca conta como aprovado; a saída diz exatamente o que piorou.
- **Piora:** acrescentar item à suíte sem atualizar a baseline o trata como novo e exige que passe — é intencional, e a baseline só muda por decisão explícita (tag), nunca na `main`.
- **Vigiar/operar:** itens presentes na baseline mas ausentes da suíte atual geram `WARN` (cobertura), sem reprovar — a regra do gate é sobre itens que regridem, não sobre remoção.

## Evidência

Execuções de referência do workflow ([.github/workflows/gate.yml](../../.github/workflows/gate.yml)):

- aprovada na `main`: https://github.com/caru-marques/desafio-arquitetura-era-ia-2/actions/runs/50342639793
- reprovada por uma correção desfeita de propósito (reverter o INC-01): https://github.com/caru-marques/desafio-arquitetura-era-ia-2/actions/runs/50348557548

Local, o gate roda com um único comando a partir de ambiente limpo:

```bash
docker compose down -v && docker compose up -d --build --wait
python3 evals/gate.py
```
