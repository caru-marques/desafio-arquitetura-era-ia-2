"""Cache de respostas: exato (chave pela pergunta + empresa) e semântico (pgvector, por empresa)."""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(tenant_id: str, question: str) -> str:
    # A chave inclui a empresa: a mesma pergunta feita em empresas diferentes
    # nunca compartilha resposta (INC-01).
    return hashlib.sha256(f"{tenant_id}:{normalize(question)}".encode()).hexdigest()


def get_exact(tenant_id: str, question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT response FROM answer_cache WHERE cache_key = %s",
                           (exact_key(tenant_id, question),)).fetchone()
    return row[0] if row else None


def put_exact(tenant_id: str, question: str, response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO answer_cache (cache_key, tenant_id, question, response) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (cache_key) DO UPDATE SET tenant_id = EXCLUDED.tenant_id, "
            "response = EXCLUDED.response, created_at = NOW()",
            (exact_key(tenant_id, question), tenant_id, question, Jsonb(response)),
        )


def invalidate_tenant(tenant_id: str) -> None:
    """Descarta toda resposta em cache de uma empresa.

    Chamado quando a base da empresa muda (documento removido ou alterado): uma
    resposta derivada de conteúdo que já não vale não pode continuar servida
    (INC-03). Invalidar por empresa é simples e correto — a reindexação é um ato
    administrativo raro, não o caminho quente da pergunta.
    """
    with db.connect() as conn:
        conn.execute("DELETE FROM answer_cache WHERE tenant_id = %s", (tenant_id,))
        conn.execute("DELETE FROM semantic_cache WHERE tenant_id = %s", (tenant_id,))


def get_semantic(tenant_id: str, embedding: list[float]) -> tuple[dict, float] | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "WHERE tenant_id = %s ORDER BY embedding <=> %s::vector LIMIT 1",
            (db.vector_literal(embedding), tenant_id, db.vector_literal(embedding)),
        ).fetchone()
    if row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD:
        return row[0], float(row[1])
    return None


def put_semantic(tenant_id: str, question: str, embedding: list[float], response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO semantic_cache (tenant_id, question, embedding, response) "
            "VALUES (%s, %s, %s::vector, %s)",
            (tenant_id, question, db.vector_literal(embedding), Jsonb(response)),
        )
