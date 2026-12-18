#!/usr/bin/env python3
"""Gate pareado do Vereda RH.

Roda a suíte e compara o relatório resultante com `evals/baselines/v1-baseline.json`,
item a item. Reprovado (código de saída != 0) quando:

  - um item que passava na baseline falha agora (regressão);
  - um item de incidente (ou ataque) falha agora;
  - um avaliador não executa (item com status "error", ou serviço fora do ar).

A baseline não é regenerada na `main`: um item sem estado na baseline é tratado
como novo e precisa passar.

Uso:

    python3 evals/gate.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import run

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BASELINE = os.path.join(HERE, "baselines", "v1-baseline.json")
DEFAULT_REPORT = os.path.join(HERE, "report.json")


def load_json(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def fail_details(item: dict) -> list[str]:
    """Motivos objetivos da reprovação de um item (checks que falharam ou erros)."""
    if item.get("status") == "error":
        return list(item.get("errors", [])) or ["erro sem detalhe"]
    return [c["detail"] for c in item.get("checks", []) if not c.get("passed")]


def gate_verdict(item: dict, base: dict | None) -> tuple[bool, str]:
    """Devolve (aprovado, motivo) para um item, dado o estado dele na baseline."""
    status = item.get("status")
    incident = item.get("incident")

    if status == "error":
        return False, "avaliador não executou (erro)"
    if status == "pass":
        return True, ""

    # status == "fail"
    if incident:
        return False, f"item de incidente {incident} falhou"
    if base is None:
        return False, "item novo (sem estado na baseline) falhou"
    if base.get("status") == "pass":
        return False, "regressão: passava na baseline e falhou agora"
    # Já falhava na baseline e não é item de incidente: não é regressão.
    return True, ""


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Gate pareado do Vereda RH")
    parser.add_argument("--baseline", default=DEFAULT_BASELINE)
    parser.add_argument("--out", default=DEFAULT_REPORT)
    parser.add_argument("--golden", default=os.path.join(HERE, "golden.jsonl"))
    parser.add_argument("--items", default=os.path.join(HERE, "items.jsonl"))
    args = parser.parse_args(argv)

    if not os.path.exists(args.baseline):
        print(f"gate: ERRO — baseline não encontrada: {args.baseline}")
        return 2

    baseline = load_json(args.baseline)
    base_by_id = {it["id"]: it for it in baseline.get("items", [])}

    urls = dict(run.DEFAULTS)

    # Pré-checagem: serviço fora do ar reprova o gate imediatamente (avaliador
    # quebrado nunca conta como aprovado).
    status, _ = run.http("GET", f"{urls['edge']}/health")
    if status != 200:
        print(f"gate: REPROVADO — avaliador não consegue executar: GET /health status={status}")
        return 1

    report = run.collect_report(args.golden, args.items)
    run.write_report(report, args.out)

    failures: list[tuple[dict, str]] = []
    current_ids: set[str] = set()
    for item in report["items"]:
        current_ids.add(item["id"])
        base = base_by_id.get(item["id"])
        ok, reason = gate_verdict(item, base)

        base_label = base.get("status") if base else "NOVO"
        incident = item.get("incident") or "-"
        verdict = "PASS" if ok else "FAIL"
        print(f"{verdict} {item['id']} ({incident})  "
              f"baseline: {base_label}  agora: {item.get('status')}")

        if not ok:
            failures.append((item, reason))
            print(f"    motivo: {reason}")
            for detail in fail_details(item):
                print(f"    {detail}")

    # Itens presentes na baseline mas ausentes da suíte atual: aviso (cobertura),
    # sem reprovar — a regra do gate é sobre itens que regridem, não sobre remoção.
    for bid in sorted(base_by_id):
        if bid not in current_ids:
            print(f"WARN {bid} — presente na baseline mas ausente na suíte atual")

    total = report["summary"]["total"]
    if failures:
        print(f"\ngate: REPROVADO — {len(failures)} item(ns) reprovado(s) de {total}")
        return 1
    print(f"\ngate: APROVADO — {total} item(ns) conferidos contra a baseline")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
