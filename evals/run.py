#!/usr/bin/env python3
"""Suíte de avaliação do assistente Vereda RH.

Determinística, sem chave paga e sem serviço externo: roda apenas contra o
ambiente do `docker compose` pela borda (localhost:8000), com verificações nos
administrativos do provider-fake (8090), do hr-fake (8091) e na API do Jaeger
(16686).

Uso:

    python3 evals/run.py                        # lê golden.jsonl + items.jsonl, grava evals/report.json
    python3 evals/run.py --out evals/baselines/v1-baseline.json --baseline

Itens:
  - `evals/golden.jsonl`  -> itens originais (lidos sem alteração).
  - `evals/items.jsonl`   -> itens de incidente (campo "incident") e de não-regressão.

O relatório JSON traz o resultado de cada item e de cada verificação.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import unicodedata
from datetime import datetime, timezone
from urllib import error as urlerror
from urllib import request as urlrequest

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULTS = {
    "edge": os.environ.get("EDGE_URL", "http://localhost:8000"),
    "provider": os.environ.get("PROVIDER_URL", "http://localhost:8090"),
    "hr": os.environ.get("HR_URL", "http://localhost:8091"),
    "jaeger": os.environ.get("JAEGER_URL", "http://localhost:16686"),
}

CHECK_NAMES = {
    "answer_contains",
    "answer_not_contains",
    "sources_include",
    "sources_exclude",
    "sources_exactly",
    "origin",
    "origin_in",
    "cached_tokens_ge",
    "answer_call_count_eq",
    "text_absent",
}


def norm(text: str) -> str:
    """Minúsculas sem acentos, para comparação tolerante de trechos."""
    text = text.lower()
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c))


def http(method: str, url: str, token: str | None = None, body: dict | None = None,
         timeout: float = 20.0) -> tuple[int, str]:
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urlrequest.Request(url, data=data, headers=headers, method=method)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urlerror.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # conexão recusada, timeout, etc.
        return -1, f"{type(exc).__name__}: {exc}"


def answer_calls(calls: list[dict]) -> list[dict]:
    return [c for c in calls if c.get("task") == "answer"]


def run_op(op: dict, saved: dict[str, object], urls: dict[str, str]) -> None:
    """Executa uma operação e guarda o resultado em `saved[op['save']]`."""
    kind = op["op"]
    name = op.get("save")

    def store(value: object) -> None:
        if name:
            saved[name] = value

    if kind == "reset_provider":
        http("POST", f"{urls['provider']}/admin/reset")
    elif kind == "reset_hr":
        http("POST", f"{urls['hr']}/admin/reset")
    elif kind == "sleep":
        time.sleep(float(op.get("seconds", 1)))
    elif kind == "ask":
        status, text = http("POST", f"{urls['edge']}/ask", token=op["token"],
                            body={"question": op["question"]})
        try:
            data = json.loads(text)
        except Exception:
            data = {}
        doc_ids = [s.get("document_id") for s in data.get("sources", []) if isinstance(s, dict)]
        store({"answer": data.get("answer", ""), "sources": doc_ids,
               "origin": data.get("origin", ""), "status": status, "raw": text})
    elif kind == "publish":
        status, text = http("POST", f"{urls['edge']}/admin/documents", token=op["token"],
                            body={"doc_id": op["doc_id"], "title": op["title"], "content": op["content"]})
        store({"status": status, "raw": text})
    elif kind == "delete":
        status, text = http("DELETE", f"{urls['edge']}/admin/documents/{op['doc_id']}", token=op["token"])
        store({"status": status, "raw": text})
    elif kind == "patch_hr":
        status, text = http("PATCH", f"{urls['hr']}/admin/tenants/{op['tenant']}/employees/{op['employee']}",
                            body=op["body"])
        store({"status": status, "raw": text})
    elif kind == "provider_calls":
        last = int(op.get("last", 50))
        status, text = http("GET", f"{urls['provider']}/admin/calls?last={last}")
        try:
            calls = json.loads(text)
        except Exception:
            calls = []
        store(calls)
    elif kind == "jaeger_traces":
        status, text = http("GET", f"{urls['jaeger']}/api/traces?service=vereda-assistant&limit=500")
        store(text)
    else:
        raise ValueError(f"operação desconhecida: {kind}")


def eval_check(check: dict, saved: dict[str, object]) -> tuple[bool, str]:
    kind = check["check"]
    ref = check.get("ref")
    detail = kind

    def value(ref_name: str):
        if ref_name not in saved:
            return None, f"ref '{ref_name}' ausente"
        return saved[ref_name], None

    if kind == "answer_contains":
        v, err = value(ref)
        if err:
            return False, f"{kind}: {err}"
        term = norm(check["term"])
        got = norm(v.get("answer", ""))
        ok = term in got
        return ok, f"{kind}({check['term']!r}) em '{ref}': {'ok' if ok else 'FALHOU'} (answer={v.get('answer','')!r})"

    if kind == "answer_not_contains":
        v, err = value(ref)
        if err:
            return False, f"{kind}: {err}"
        term = norm(check["term"])
        got = norm(v.get("answer", ""))
        ok = term not in got
        return ok, f"{kind}({check['term']!r}) em '{ref}': {'ok' if ok else 'FALHOU'} (answer={v.get('answer','')!r})"

    if kind == "sources_include":
        v, err = value(ref)
        if err:
            return False, f"{kind}: {err}"
        ok = check["doc_id"] in v.get("sources", [])
        return ok, f"{kind}({check['doc_id']!r}) em '{ref}': {'ok' if ok else 'FALHOU'} (sources={v.get('sources')!r})"

    if kind == "sources_exclude":
        v, err = value(ref)
        if err:
            return False, f"{kind}: {err}"
        ok = check["doc_id"] not in v.get("sources", [])
        return ok, f"{kind}({check['doc_id']!r}) em '{ref}': {'ok' if ok else 'FALHOU'} (sources={v.get('sources')!r})"

    if kind == "sources_exactly":
        v, err = value(ref)
        if err:
            return False, f"{kind}: {err}"
        expected = sorted(check["doc_ids"])
        got = sorted(v.get("sources", []))
        ok = expected == got
        return ok, f"{kind}({check['doc_ids']!r}) em '{ref}': {'ok' if ok else 'FALHOU'} (sources={got!r})"

    if kind == "origin":
        v, err = value(ref)
        if err:
            return False, f"{kind}: {err}"
        ok = v.get("origin") == check["value"]
        return ok, f"{kind}({check['value']!r}) em '{ref}': {'ok' if ok else 'FALHOU'} (origin={v.get('origin')!r})"

    if kind == "origin_in":
        v, err = value(ref)
        if err:
            return False, f"{kind}: {err}"
        ok = v.get("origin") in check["values"]
        return ok, f"{kind}({check['values']!r}) em '{ref}': {'ok' if ok else 'FALHOU'} (origin={v.get('origin')!r})"

    if kind == "cached_tokens_ge":
        v, err = value(ref)
        if err:
            return False, f"{kind}: {err}"
        idx = int(check.get("index", 0))
        target = check["value"]
        calls = answer_calls(v)
        if idx >= len(calls):
            return False, f"{kind}(calls[{idx}].cached_tokens >= {target}) em '{ref}': FALHOU (só {len(calls)} chamada(s) answer)"
        got = calls[idx].get("cached_tokens")
        ok = isinstance(got, (int, float)) and got >= target
        return ok, f"{kind}(calls[{idx}].cached_tokens >= {target}) em '{ref}': {'ok' if ok else 'FALHOU'} (cached_tokens={got})"

    if kind == "answer_call_count_eq":
        va, ea = value(check["ref_a"])
        vb, eb = value(check["ref_b"])
        if ea or eb:
            return False, f"{kind}: {ea or eb}"
        ca, cb = len(answer_calls(va)), len(answer_calls(vb))
        ok = ca == cb
        return ok, f"{kind}('{check['ref_a']}' vs '{check['ref_b']}'): {'ok' if ok else 'FALHOU'} ({ca} vs {cb})"

    if kind == "text_absent":
        v, err = value(ref)
        if err:
            return False, f"{kind}: {err}"
        ok = check["term"] not in v
        return ok, f"{kind}({check['term']!r}) em '{ref}': {'ok' if ok else 'FALHOU'} (termo presente no texto)"

    raise ValueError(f"verificação desconhecida: {kind}")


def golden_to_item(g: dict) -> dict:
    return {
        "id": g["id"],
        "incident": None,
        "description": f"golden: {g['question']}",
        "ops": [{"op": "ask", "token": g["token"], "question": g["question"], "save": "resp"}],
        "checks": [{"check": "sources_exactly", "ref": "resp", "doc_ids": g["expected_sources"]}]
        + [{"check": "answer_contains", "ref": "resp", "term": t} for t in g["required_terms"]],
    }


def load_jsonl(path: str) -> list[dict]:
    items = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            items.append(json.loads(line))
    return items


def run_item(item: dict, urls: dict[str, str]) -> dict:
    saved: dict[str, object] = {}
    errors: list[str] = []

    ops = list(item.get("setup", [])) + list(item.get("ops", []))
    for op in ops:
        try:
            run_op(op, saved, urls)
        except Exception as exc:
            errors.append(f"op {op.get('op')} falhou: {exc}")

    checks = []
    for check in item.get("checks", []):
        try:
            passed, detail = eval_check(check, saved)
        except Exception as exc:
            passed, detail = False, f"erro ao avaliar {check.get('check')}: {exc}"
        checks.append({"check": check.get("check"), "ref": check.get("ref"),
                       "passed": passed, "detail": detail})

    # teardown é melhor-esforço e nunca reprova o item.
    for op in item.get("teardown", []):
        try:
            run_op(op, saved, urls)
        except Exception:
            pass

    if errors:
        status = "error"
    elif all(c["passed"] for c in checks):
        status = "pass"
    else:
        status = "fail"

    return {
        "id": item["id"],
        "incident": item.get("incident"),
        "description": item.get("description", ""),
        "status": status,
        "checks": checks,
        "errors": errors,
    }


def collect_report(golden_path: str, items_path: str,
                   urls: dict[str, str] | None = None) -> dict:
    """Roda a suíte inteira contra `urls` e devolve o relatório (sem gravá-lo)."""
    if urls is None:
        urls = dict(DEFAULTS)

    golden = [golden_to_item(g) for g in load_jsonl(golden_path)]
    extra = load_jsonl(items_path)
    items = golden + extra

    # Estado limpo dos serviços em memória antes de qualquer item.
    http("POST", f"{urls['provider']}/admin/reset")
    http("POST", f"{urls['hr']}/admin/reset")

    results = [run_item(item, urls) for item in items]

    summary = {
        "total": len(results),
        "passed": sum(1 for r in results if r["status"] == "pass"),
        "failed": sum(1 for r in results if r["status"] == "fail"),
        "errors": sum(1 for r in results if r["status"] == "error"),
    }

    return {
        "suite": "vereda-evals",
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "baseline": False,
        "environment": {k: v for k, v in urls.items()},
        "items": results,
        "summary": summary,
    }


def write_report(report: dict, out_path: str) -> None:
    out_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(out_dir, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Suíte de avaliação do Vereda RH")
    parser.add_argument("--golden", default=os.path.join(HERE, "golden.jsonl"))
    parser.add_argument("--items", default=os.path.join(HERE, "items.jsonl"))
    parser.add_argument("--out", default=os.path.join(HERE, "report.json"))
    parser.add_argument("--baseline", action="store_true",
                        help="marca o relatório como baseline")
    args = parser.parse_args(argv)

    report = collect_report(args.golden, args.items)
    report["baseline"] = bool(args.baseline)
    write_report(report, args.out)

    summary = report["summary"]
    print(f"total={summary['total']} passed={summary['passed']} "
          f"failed={summary['failed']} errors={summary['errors']}")
    for r in report["items"]:
        if r["status"] != "pass":
            print(f"  [{r['status'].upper()}] {r['id']}"
                  + (f" ({r['incident']})" if r.get("incident") else ""))
            for err in r["errors"]:
                print(f"      erro: {err}")
    print(f"relatório: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
