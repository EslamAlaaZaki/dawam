"""The live side of a chat answer: its events in Redis, and the threads that run answers
(ADR 0015).

An answer runs in a thread the app owns (``AnswerRunner``), not in the request that asked
for it, so closing the page never stops it. Its events go to a Redis Stream per
conversation (``LiveEvents``), which any number of readers replay and then follow: a reload,
a second tab, another member of a shared conversation. The database stays the record: a
run's row says whether it is running, and its answer is saved there before ``done`` is
published. While it runs, the runner keeps a heartbeat key alive; a ``running`` run without
one was lost with its process.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from contextvars import copy_context
from typing import Any

import redis
import redis.asyncio

logger = logging.getLogger(__name__)

KEY_PREFIX = "dawam:assistant"
DONE_TTL_SECONDS = 10
"""How long a finished answer's events stay after ``done``, so a late reader still sees it."""
BEAT_SECONDS = 5.0
"""How often a running answer's heartbeat is renewed."""
BEAT_TTL_SECONDS = 20
"""A heartbeat not renewed for this long is gone: its run was lost."""
STREAM_TTL_SECONDS = 24 * 3600
"""A safety net: the events of a run whose process died without finishing expire."""

Event = tuple[str, dict[str, Any]]
"""An event's name (``started``, ``text``, ``reasoning``, ``step``, ``tool``, ``done``) and
its data; every event's data carries ``run_id``."""


class LiveEvents:
    """Each conversation's current answer as a Redis Stream, and running answers'
    heartbeats."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._redis = redis.Redis.from_url(url, decode_responses=True)

    @classmethod
    def from_url(cls, url: str) -> LiveEvents:
        return cls(url)

    def reader(self) -> LiveReader:
        """An async reader for one open stream, so a waiting reader holds no thread."""
        return LiveReader(redis.asyncio.Redis.from_url(self._url, decode_responses=True))

    @staticmethod
    def _beat_key(run_id: uuid.UUID) -> str:
        return f"{KEY_PREFIX}:beat:{run_id}"

    def begin(self, conversation_id: uuid.UUID, run_id: uuid.UUID) -> None:
        """Start a run's heartbeat and clear the previous run's events, before the run is
        saved: no reader may take it for a lost one."""
        self.beat(run_id)
        self._redis.delete(_events_key(conversation_id))

    def publish(self, conversation_id: uuid.UUID, name: str, data: dict[str, Any]) -> None:
        key = _events_key(conversation_id)
        payload = json.dumps(data, ensure_ascii=False, default=str)
        with self._redis.pipeline() as pipe:
            pipe.xadd(key, {"event": name, "data": payload})
            pipe.expire(key, STREAM_TTL_SECONDS)
            pipe.execute()

    def finish(self, conversation_id: uuid.UUID, run_id: uuid.UUID) -> None:
        """The run's answer is saved and ``done`` published: its events expire shortly."""
        self._redis.expire(_events_key(conversation_id), DONE_TTL_SECONDS)
        self._redis.delete(self._beat_key(run_id))

    def forget(self, conversation_id: uuid.UUID) -> None:
        self._redis.delete(_events_key(conversation_id))

    def text_so_far(self, conversation_id: uuid.UUID, run_id: uuid.UUID) -> str:
        """What the run had written, as its ``text`` events say."""
        events = [_event(f) for _, f in self._redis.xrange(_events_key(conversation_id))]
        return "".join(
            str(data.get("text", ""))
            for name, data in events
            if name == "text" and data.get("run_id") == str(run_id)
        )

    def beat(self, run_id: uuid.UUID) -> None:
        self._redis.set(self._beat_key(run_id), "1", ex=BEAT_TTL_SECONDS)

    def alive(self, run_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """The runs among ``run_ids`` whose heartbeat is still there."""
        if not run_ids:
            return set()
        found = self._redis.exists(*[self._beat_key(r) for r in run_ids])
        if found == len(run_ids):
            return set(run_ids)
        return {r for r in run_ids if self._redis.exists(self._beat_key(r))}


class LiveReader:
    """One open stream's reads of a conversation's events, on its own async connection."""

    def __init__(self, client: redis.asyncio.Redis) -> None:
        self._redis = client

    async def replay(self, conversation_id: uuid.UUID) -> tuple[list[Event], str]:
        """Every event so far, and the id to follow from."""
        entries = await self._redis.xrange(_events_key(conversation_id))
        last = entries[-1][0] if entries else "0-0"
        return [_event(fields) for _, fields in entries], last

    async def follow(
        self, conversation_id: uuid.UUID, after: str, block_ms: int
    ) -> tuple[list[Event], str]:
        """The events after ``after``, waiting up to ``block_ms`` for one."""
        found = await self._redis.xread({_events_key(conversation_id): after}, block=block_ms)
        entries = found[0][1] if found else []
        last = entries[-1][0] if entries else after
        return [_event(fields) for _, fields in entries], last

    async def close(self) -> None:
        await self._redis.aclose()


def _events_key(conversation_id: uuid.UUID) -> str:
    return f"{KEY_PREFIX}:events:{conversation_id}"


def _event(fields: dict[str, str]) -> Event:
    return fields["event"], json.loads(fields["data"])


class AnswerRunner:
    """Runs chat answers in threads owned by the app process, several at once (one per
    conversation), and renews each one's heartbeat while it runs."""

    def __init__(self, live: LiveEvents, *, beat_seconds: float = BEAT_SECONDS) -> None:
        self._live = live
        self._beat_seconds = beat_seconds
        self._threads: dict[uuid.UUID, threading.Thread] = {}
        self._lock = threading.Lock()
        self._ticker: threading.Thread | None = None

    def start(self, run_id: uuid.UUID, answer: Callable[[], None]) -> None:
        """Run ``answer`` in its own thread; it never raises into the caller."""
        context = copy_context()  # the request's log fields go with the answer
        thread = threading.Thread(
            target=lambda: context.run(self._run, run_id, answer),
            name=f"assistant-answer-{run_id}",
            daemon=True,
        )
        with self._lock:
            self._threads[run_id] = thread
            if self._ticker is None:
                self._ticker = threading.Thread(
                    target=self._tick, name="assistant-heartbeats", daemon=True
                )
                self._ticker.start()
        thread.start()

    def _run(self, run_id: uuid.UUID, answer: Callable[[], None]) -> None:
        try:
            answer()
        except Exception:
            logger.exception("assistant answer crashed", extra={"run_id": str(run_id)})
        finally:
            with self._lock:
                self._threads.pop(run_id, None)

    def _tick(self) -> None:
        while True:
            time.sleep(self._beat_seconds)
            with self._lock:
                running = list(self._threads)
            for run_id in running:
                try:
                    self._live.beat(run_id)
                except redis.RedisError:
                    logger.warning("assistant heartbeat failed", extra={"run_id": str(run_id)})

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for every running answer to end; ``False`` when some are still running."""
        with self._lock:
            threads = list(self._threads.values())
        for thread in threads:
            thread.join(timeout)
        return not any(t.is_alive() for t in threads)
