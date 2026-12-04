import asyncio
import logging
import time
from sqlalchemy import text, delete
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from .models import Base, CacheEntry, RequestLog, Session

logger = logging.getLogger("promptgate")


class Database:
    def __init__(self, url):
        self.engine = create_async_engine(url, pool_pre_ping=True)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.postgres = url.startswith("postgresql")
        self.queue = asyncio.Queue(maxsize=10000)
        self.dropped_logs = 0

    async def start(self):
        async with self.engine.begin() as conn:
            if self.postgres:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)
            if self.postgres:
                await conn.execute(text("ALTER TABLE semantic_cache ADD COLUMN IF NOT EXISTS vector_embedding vector(384)"))
                await conn.execute(text("CREATE INDEX IF NOT EXISTS cache_hnsw ON semantic_cache USING hnsw (vector_embedding vector_cosine_ops)"))
        self.worker = asyncio.create_task(self.write_logs())
        self.cleaner = asyncio.create_task(self.cleanup())

    def log(self, record):
        try:
            self.queue.put_nowait(record)
        except asyncio.QueueFull:
            self.dropped_logs += 1
            logger.warning("request_log_queue_full")

    async def write_logs(self):
        while True:
            batch = [await self.queue.get()]
            await asyncio.sleep(0.02)
            while not self.queue.empty() and len(batch) < 100:
                batch.append(self.queue.get_nowait())
            for attempt in range(3):
                try:
                    async with self.session() as s:
                        s.add_all([RequestLog(**row) for row in batch])
                        await s.commit()
                    break
                except Exception:
                    if attempt == 2:
                        self.dropped_logs += len(batch)
                        logger.error("request_log_batch_failed")
                    else:
                        await asyncio.sleep(0.2 * (attempt + 1))
            for _ in batch:
                self.queue.task_done()

    async def cleanup(self):
        while True:
            await asyncio.sleep(3600)
            try:
                async with self.session() as s:
                    await s.execute(delete(CacheEntry).where(CacheEntry.expires_at < time.time()))
                    await s.execute(delete(Session).where(Session.expires_at < time.time()))
                    await s.commit()
            except Exception:
                logger.warning("expired_state_cleanup_failed")

    async def stop(self):
        try:
            await asyncio.wait_for(self.queue.join(), timeout=5)
        except TimeoutError:
            pass
        for task in (self.worker, self.cleaner):
            task.cancel()
        await asyncio.gather(self.worker, self.cleaner, return_exceptions=True)
        await self.engine.dispose()
