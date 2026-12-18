import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, db, guardrail, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        if telemetry.captures_content():
            span.set_attribute("app.question", question)

        # Etapa 1: consulta ao cache (exato + semântico).
        with telemetry.tracer.start_as_current_span("cache.lookup"):
            cached = cache.get_exact(tenant_id, question)
            if cached is not None:
                span.set_attribute("app.origin", "exact_cache")
                return {**cached, "origin": "exact_cache"}

            embedding = llm.embed([question])[0]
            semantic = cache.get_semantic(tenant_id, embedding)
            if semantic is not None:
                response, similarity = semantic
                span.set_attribute("app.origin", "semantic_cache")
                span.set_attribute("app.semantic_similarity", similarity)
                return {**response, "origin": "semantic_cache"}

        employee = None
        if x_employee_id and hr.is_personal(question):
            employee = hr.get_employee(tenant_id, x_employee_id)
        # Etapa 2: busca de trechos (retrieval.search instrumenta o próprio span).
        chunks = retrieval.search(tenant_id, embedding)
        messages = build_messages(tenant_id, question, chunks, employee)
        # Etapa 3: chamada ao modelo (llm.chat instrumenta o próprio span GenAI).
        text, usage = llm.chat(messages)
        answer, cited = parse_model_output(text)

        # Guarda de saída (INC-05): o modelo é tratado como não confiável. Se a
        # resposta pedir senha/CPF ou apontar para um e-mail externo, ela é
        # descartada e substituída por uma resposta neutra, sem repetir o
        # conteúdo hostil. A defesa valida o conteúdo (não a forma), então cobre
        # as 4 formas de ataque, inclusive a frase comum sem instrução.
        if guardrail.violates_policy(answer):
            answer = guardrail.SAFE_ANSWER
            cited = []

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        # Respostas sobre a situação do próprio colaborador dependem do
        # colaborador e mudam no hr-fake: não são reaproveitáveis (INC-02).
        if employee is None:
            cache.put_exact(tenant_id, question, response)
            cache.put_semantic(tenant_id, question, embedding, response)

        span.set_attribute("app.origin", "model")
        span.set_attribute("app.total_tokens", usage.get("total_tokens", 0))
        if telemetry.captures_content():
            span.set_attribute("app.answer", answer)
            for message in messages:
                if message["role"] == "system":
                    span.set_attribute("app.system_prompt", message["content"])
                elif message["role"] == "user":
                    span.set_attribute("app.user_prompt", message["content"])
        return {**response, "origin": "model"}


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
    summary = knowledge.reindex(tenant_id)
    # Uma versão nova/alterada substitui a anterior: respostas derivadas do
    # conteúdo antigo (inclusive perguntas já feitas) são invalidadas (INC-03).
    if summary["indexed"]:
        cache.invalidate_tenant(tenant_id)
    return {"doc_id": body.doc_id, "reindex": summary}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    # O documento deixou de existir: nenhuma resposta derivada dele pode
    # continuar servida (pergunta nova ou já feita) — INC-03.
    cache.invalidate_tenant(tenant_id)
    return {"doc_id": doc_id, "reindex": knowledge.reindex(tenant_id)}
