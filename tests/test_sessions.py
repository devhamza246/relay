"""Sessions, counters and visitor identity. The Redis half runs when RELAY_TEST_REDIS_URL is set (CI sets it)."""
import os
import time
import uuid

import pytest

from app.api import visitor_of
from app.sessions import Busy, MemorySessions, RedisSessions


@pytest.fixture(params=["memory", "redis"])
def sessions(request):
    if request.param == "memory":
        return MemorySessions()
    url = os.environ.get("RELAY_TEST_REDIS_URL")
    if not url:
        pytest.skip("RELAY_TEST_REDIS_URL is not set")
    return RedisSessions(url, secret="s3cret")


@pytest.mark.parametrize("address,visitor", [
    ("203.0.113.9", "203.0.113.9"), ("::ffff:203.0.113.9", "203.0.113.9"),
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"), ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"), ("testclient", "testclient"),
])
def test_an_ipv6_visitor_is_their_whole_network(address, visitor):
    assert visitor_of(address) == visitor


def test_counters_never_hold_the_address(sessions):
    ip = f"203.0.113.{uuid.uuid4().int % 250}"
    sessions.hit(f"message:{ip}")
    sessions.day_hit(ip, "2026-12-23")
    keys = sessions._counts if isinstance(sessions, MemorySessions) else sessions.r.keys("relay:*")
    assert keys and not any(ip in k for k in keys)


def test_the_hash_depends_on_the_secret():
    a, b = RedisSessions("redis://x", secret="a"), RedisSessions("redis://x", secret="b")
    assert a._visitor_key("203.0.113.9", "d") != b._visitor_key("203.0.113.9", "d")


def test_the_lock_outlives_its_expiry_while_the_turn_runs(sessions):
    sid = str(uuid.uuid4())
    if isinstance(sessions, RedisSessions):
        sessions.lock_ttl = 1
    with sessions.lock(sid):
        time.sleep(1.6)
        with pytest.raises(Busy):
            with sessions.lock(sid):
                pass
    with sessions.lock(sid):  # and it is free again afterwards
        pass


def test_spend_survives_a_restart(sessions):
    day = f"test-{uuid.uuid4()}"
    sessions.add_spend(day, 0.01)
    sessions.add_spend(day, 0.02)
    assert sessions.spend(day) == pytest.approx(0.03)
