import asyncio
import hashlib
import json
import re
import time
import numpy as np
from sqlalchemy import select, text, update
from .models import CacheEntry
from .security import digest


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def cache_identity(tenant, body, scope, routing):
    context = body["messages"][:-1]
    question = body["messages"][-1]["content"]
    options = {k: v for k, v in body.items() if k != "messages"}
    partition = digest(canonical([tenant, scope if scope else context, options, routing]))
    # Exact match always includes complete messages, even with an explicit scope.
    exact = digest(canonical([partition, body["messages"]]))
    return partition, exact, question


def cacheable(body, control):
    if any(x in control.lower() for x in ("no-cache", "no-store")):
        return False, "Client bypass"
    if body.get("temperature", 0) != 0:
        return False, "Nonzero temperature"
    if body["messages"][-1]["role"] != "user":
        return False, "Final message is not a user question"
    if re.search(r"\b(today|latest|now|current|yesterday|tomorrow|this week|this month|this year|real.time)\b", canonical(body["messages"]), re.I):
        return False, "Time-sensitive prompt"
    return True, "Deterministic request"


class Embedder:
    def __init__(self, demo):
        self.demo = demo
        self.model = None
        self.lock = asyncio.Lock()

    @staticmethod
    def load_model():
        from sentence_transformers import SentenceTransformer
        return SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")

    async def encode(self, question):
        if self.demo:
            # Explicitly synthetic demo embeddings; never used in production.
            q = question.lower()
            if q.strip() in {"what is semantic caching?", "explain semantic caching in simple terms", "how does semantic caching work?"}:
                q = "semantic cache meaning reuse similar questions"
            vector = np.zeros(384)
            for word in re.findall(r"\w+", q):
                h = hashlib.sha256(word.encode()).digest()
                vector[int.from_bytes(h[:2]) % 384] += 1 if h[2] % 2 else -1
            norm = np.linalg.norm(vector)
            return (vector / (norm or 1)).tolist()
        async with self.lock:
            if self.model is None:
                self.model = await asyncio.to_thread(self.load_model)
            vector = await asyncio.to_thread(self.model.encode, question, normalize_embeddings=True)
        return vector.tolist()


class SemanticCache:
    def __init__(self, db, threshold, ttl):
        self.db, self.threshold, self.ttl = db, threshold, ttl

    async def find(self, tenant, partition, vector):
        async with self.db.session() as s:
            if self.db.postgres:
                row = (await s.execute(text("""
                    SELECT id, response_json, prompt_text, expires_at,
                           1 - (vector_embedding <=> CAST(:v AS vector)) AS similarity
                    FROM semantic_cache
                    WHERE tenant_id=:tenant AND partition=:partition AND expires_at>:now
                    ORDER BY vector_embedding <=> CAST(:v AS vector) LIMIT 1
                """), {"v": canonical(vector), "tenant": tenant, "partition": partition, "now": time.time()})).mappings().first()
                if not row or row["similarity"] < self.threshold:
                    return None
                result = dict(row)
            else:
                rows = (await s.scalars(select(CacheEntry).where(CacheEntry.tenant_id == tenant, CacheEntry.partition == partition, CacheEntry.expires_at > time.time()))).all()
                scored = [(float(np.dot(vector, r.embedding)), r) for r in rows]
                if not scored:
                    return None
                similarity, row = max(scored, key=lambda x: x[0])
                if similarity < self.threshold:
                    return None
                result = dict(id=row.id, response_json=row.response_json, prompt_text=row.prompt_text, expires_at=row.expires_at, similarity=similarity)
            await s.execute(update(CacheEntry).where(CacheEntry.id == result["id"]).values(hit_count=CacheEntry.hit_count+1))
            await s.commit()
            return result

    async def put(self, tenant, partition, question, vector, response):
        async with self.db.session() as s:
            entry = CacheEntry(tenant_id=tenant, partition=partition, prompt_text=question, embedding=vector, response_json=response, expires_at=time.time()+self.ttl)
            s.add(entry)
            await s.flush()
            if self.db.postgres:
                await s.execute(text("UPDATE semantic_cache SET vector_embedding=CAST(:v AS vector) WHERE id=:id"), {"v": canonical(vector), "id": entry.id})
            await s.commit()
