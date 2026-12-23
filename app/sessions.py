"""Conversation state, the per-conversation lock, rate counters and today's spend. Redis in deployment; in memory for tests
and evals."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import uuid

log = logging.getLogger("relay")
TTL = 24 * 3600


def new_state(customer: str, engine: str) -> dict:
    return {"customer": customer, "engine": engine, "state": "open", "failed": 0, "turns": 0, "ticket_id": None,
            "previous_question": "", "alerted": [], "last": None}


class Busy(RuntimeError):
    """Another message of this conversation is still being processed."""


class _Keys:
    """Counter names. They hold a keyed hash of the visitor, never the address: a plain hash of an IPv4 address can be
    reversed by trying them all."""

    def __init__(self, secret: str = ""):
        self._secret = hashlib.sha256(f"relay-visitor:{secret or secrets.token_hex(16)}".encode()).digest()

    def _hash(self, value: str) -> str:
        return hmac.new(self._secret, value.encode(), hashlib.sha256).hexdigest()[:24]

    def _visitor_key(self, visitor: str, day: str) -> str:
        return f"relay:live:{day}:{self._hash(visitor)}"

    def _rate_key(self, key: str) -> str:
        return f"relay:rate:{self._hash(key)}:{int(time.time() // 60)}"


class MemorySessions(_Keys):
    def __init__(self, secret: str = ""):
        super().__init__(secret)
        self._data: dict[str, str] = {}
        self._locks: set[str] = set()
        self._counts: dict[str, int] = {}
        self._spend: dict[str, float] = {}
        self._mutex = threading.Lock()

    def load(self, sid: str) -> dict | None:
        raw = self._data.get(sid)
        return json.loads(raw) if raw else None

    def save(self, sid: str, state: dict) -> None:
        self._data[sid] = json.dumps(state)

    @contextlib.contextmanager
    def lock(self, sid: str):
        with self._mutex:
            if sid in self._locks:
                raise Busy(sid)
            self._locks.add(sid)
        try:
            yield
        finally:
            with self._mutex:
                self._locks.discard(sid)

    def _count(self, key: str) -> int:
        with self._mutex:
            self._counts[key] = self._counts.get(key, 0) + 1
            return self._counts[key]

    def hit(self, key: str) -> int:
        return self._count(self._rate_key(key))

    def day_hit(self, visitor: str, day: str) -> int:
        return self._count(self._visitor_key(visitor, day))

    def day_count(self, visitor: str, day: str) -> int:
        return self._counts.get(self._visitor_key(visitor, day), 0)

    def add_spend(self, day: str, usd: float) -> None:
        with self._mutex:
            self._spend[day] = self._spend.get(day, 0.0) + usd

    def spend(self, day: str) -> float:
        return self._spend.get(day, 0.0)

    def ping(self) -> None:
        return None


class RedisSessions(_Keys):
    _RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
    _RENEW = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('expire', KEYS[1], ARGV[2]) else return 0 end"

    def __init__(self, url: str, secret: str = "", lock_ttl: int = 60):
        import redis

        super().__init__(secret)
        self.r = redis.Redis.from_url(url, decode_responses=True, socket_timeout=3)
        self.lock_ttl = lock_ttl  # seconds; how long a crashed process can block a conversation

    def load(self, sid: str) -> dict | None:
        raw = self.r.get(f"relay:s:{sid}")
        return json.loads(raw) if raw else None

    def save(self, sid: str, state: dict) -> None:
        self.r.set(f"relay:s:{sid}", json.dumps(state), ex=TTL)

    @contextlib.contextmanager
    def lock(self, sid: str):
        """Renewed while the turn runs: a slow model must not let a second message start and act twice."""
        key, token, done = f"relay:lock:{sid}", uuid.uuid4().hex, threading.Event()
        if not self.r.set(key, token, nx=True, ex=self.lock_ttl):
            raise Busy(sid)

        def renew() -> None:
            while not done.wait(self.lock_ttl / 3):
                try:
                    self.r.eval(self._RENEW, 1, key, token, self.lock_ttl)
                except Exception as exc:  # try again at the next tick
                    log.warning("could not renew a conversation lock: %s", type(exc).__name__)

        threading.Thread(target=renew, daemon=True).start()
        try:
            yield
        finally:
            done.set()
            self.r.eval(self._RELEASE, 1, key, token)

    def _count(self, key: str, ttl: int) -> int:
        pipe = self.r.pipeline()
        pipe.incr(key)
        pipe.expire(key, ttl)
        return pipe.execute()[0]

    def hit(self, key: str) -> int:
        return self._count(self._rate_key(key), 120)

    def day_hit(self, visitor: str, day: str) -> int:
        return self._count(self._visitor_key(visitor, day), 2 * TTL)

    def day_count(self, visitor: str, day: str) -> int:
        return int(self.r.get(self._visitor_key(visitor, day)) or 0)

    def add_spend(self, day: str, usd: float) -> None:
        pipe = self.r.pipeline()
        pipe.incrbyfloat(f"relay:spend:{day}", usd)
        pipe.expire(f"relay:spend:{day}", 2 * TTL)
        pipe.execute()

    def spend(self, day: str) -> float:
        return float(self.r.get(f"relay:spend:{day}") or 0)

    def ping(self) -> None:
        self.r.ping()
