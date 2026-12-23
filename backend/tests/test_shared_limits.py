"""Limits that hold across instances of the API (app/security/limits.py). Two apps, each with
its own memory and database connections, stand for two instances."""

import asyncio
import uuid
from collections import Counter
from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

from app.security import limits
from app.security.limits import LoginLimiter, check_rate_limit, client_ip
from tests.conftest import PASSWORD, TEST_DATABASE_URL, needs_db


@pytest.fixture
async def instances():
    engines = [create_async_engine(TEST_DATABASE_URL, pool_size=8) for _ in range(2)]
    yield [async_sessionmaker(e, expire_on_commit=False) for e in engines]
    for e in engines:
        await e.dispose()


def new_email():
    """Counts outlive a test, so no two tests or runs share an account."""
    return f"{uuid.uuid4().hex}@example.test"


async def ago(seed, key, seconds):
    """Moves what a counter remembers into the past."""
    await seed.sql(
        """update limit_counters set
             hits = (select coalesce(array_agg(h - make_interval(secs => :s)), '{}') from unnest(hits) h),
             locked_until = locked_until - make_interval(secs => :s) where key = :k""",
        s=seconds, k=key,
    )  # fmt: skip


# ---- an agent's runs per minute -----------------------------------------------------------


@needs_db
async def test_two_instances_share_one_limit_even_at_the_same_moment(seed, instances):
    agent = await seed.agent((await seed.person("Ann", owns="Acme"))["org"], "Busy")
    asked = await asyncio.gather(*(check_rate_limit(instances[i % 2], agent, 7) for i in range(20)))
    assert Counter(a["allowed"] for a in asked) == {True: 7, False: 13}
    assert sorted(a["remainingRpm"] for a in asked if a["allowed"]) == list(range(7))
    assert all(1 <= a["retryAfterSeconds"] <= 60 for a in asked if not a["allowed"])

    # The window slides, and a refused run was not counted against it.
    await ago(seed, f"agent:{agent}", 61)
    assert (await check_rate_limit(instances[0], agent, 7))["remainingRpm"] == 6
    # Another agent has a count of its own; no limit is no limit.
    other = await seed.agent((await seed.person("Bob", owns="Bob Ltd"))["org"], "Quiet")
    assert (await check_rate_limit(instances[1], other, 7))["allowed"]
    assert all([(await check_rate_limit(instances[1], other, None))["allowed"] for _ in range(9)])


@needs_db
async def test_the_token_limit_counts_what_the_model_calls_used(seed, instances):
    org = (await seed.person("Ann", owns="Acme"))["org"]
    agent = await seed.agent(org, "Wordy")

    async def used(tokens, seconds_ago, replayed=False):
        await seed.sql(
            """insert into usage_events (org_id, provider, model, feature, agent_id, input_tokens, output_tokens, at,
                                         replayed)
               values (cast(:o as uuid), 'gemini', 'm', 'run', cast(:a as uuid), :t, 0,
                       now() - make_interval(secs => :s), :r)""",
            o=org, a=agent, t=tokens, s=seconds_ago, r=replayed,
        )  # fmt: skip

    await used(9000, 90)  # over a minute ago
    await used(9000, 5, replayed=True)  # a recorded evaluation: no model was called
    await used(600, 20)
    ok = await check_rate_limit(instances[0], agent, 60, 1000)
    assert ok["allowed"] and ok["remainingTpm"] == 400
    await used(500, 1)
    no = await check_rate_limit(instances[1], agent, 60, 1000)
    assert (no["allowed"], no["remainingTpm"]) == (False, 0) and 35 <= no["retryAfterSeconds"] <= 40


@needs_db
async def test_expired_counters_are_removed_as_others_are_added(seed, instances):
    await seed.sql(
        "insert into limit_counters (key, expires_at) values ('agent:gone-1', now() - interval '1 minute'),"
        " ('agent:gone-2', now() - interval '1 day') on conflict do nothing"
    )
    agent = await seed.agent((await seed.person("Ann", owns="Acme"))["org"], "New")
    await check_rate_limit(instances[0], agent, 5)
    assert not await seed.sql("select 1 from limit_counters where key like 'agent:gone-%'")


# ---- wrong passwords ------------------------------------------------------------------------


@needs_db
async def test_a_lock_out_holds_on_every_instance_and_after_a_restart(api, seed):
    ann = await seed.person("Ann")

    async def tries(client, password, times=1, ip="203.0.113.5"):
        out = []
        for _ in range(times):
            r = await client.post(
                "/api/auth/login",
                json={"email": ann["email"], "password": password},
                headers={"x-forwarded-for": ip},
            )
            out.append(r.status_code)
        return out

    async with api() as one, api() as two:
        assert await tries(one, "nope", 3) == [401] * 3 and await tries(two, "nope", 2) == [401] * 2
        assert await tries(one, PASSWORD) == [429] == await tries(two, PASSWORD)
        # Making up an address in the header does not get around it; a real other address may try.
        assert await tries(one, PASSWORD, ip="198.51.100.1, 203.0.113.5") == [429]
        assert await tries(two, PASSWORD, ip="198.51.100.1") == [200]
    async with api() as restarted:
        assert await tries(restarted, PASSWORD) == [429]
    rows = await seed.sql("select key from limit_counters where key like 'login%'")
    assert rows and not any("@" in r.key or "203.0.113" in r.key for r in rows)


@needs_db
async def test_guesses_made_at_the_same_moment_are_all_counted(seed, instances):
    email = new_email()
    limiters = [LoginLimiter(s, "one-secret") for s in instances]
    waits = await asyncio.gather(*(limiters[i % 2].attempt("203.0.113.9", email) for i in range(16)))
    assert sum(w is None for w in waits) == limits.MAX_FAILURES
    assert all(0 < w <= 300 for w in waits if w is not None)

    # After the lock one more wrong guess locks again; a right password starts afresh.
    own = limiters[0]._keys("203.0.113.9", email)[1][0]
    await ago(seed, own, limits.LOCK.total_seconds() + 1)
    assert await limiters[1].attempt("203.0.113.9", email) is None
    assert await limiters[0].attempt("203.0.113.9", email)
    await ago(seed, own, limits.LOCK.total_seconds() + 1)
    assert await limiters[0].attempt("203.0.113.9", email) is None
    await limiters[0].succeeded("203.0.113.9", email)
    assert [await limiters[0].attempt("203.0.113.9", email) for _ in range(4)] == [None] * 4


@needs_db
async def test_guessing_from_many_addresses_is_stopped_for_the_account(seed, instances, monkeypatch):
    monkeypatch.setattr(limits, "MAX_ACCOUNT_FAILURES", 6)
    limiter = LoginLimiter(instances[0], "one-secret")
    email = new_email()
    assert [await limiter.attempt(f"203.0.113.{i}", email) for i in range(5)] == [None] * 5
    # The person themselves signs in: that attempt is taken back, the guesses still count.
    assert await limiter.attempt("192.0.2.1", email) is None
    await limiter.succeeded("192.0.2.1", email)
    assert await limiter.attempt("203.0.113.6", email) is None
    assert await limiter.attempt("203.0.113.7", email)
    assert await limiter.attempt("203.0.113.7", new_email()) is None


@needs_db
async def test_old_failures_are_forgotten(seed, instances):
    limiter = LoginLimiter(instances[0], "one-secret")
    email = new_email()
    key = limiter._keys("203.0.113.20", email)[1][0]
    for _ in range(4):
        assert await limiter.attempt("203.0.113.20", email) is None
    await ago(seed, key, timedelta(minutes=16).total_seconds())
    assert [await limiter.attempt("203.0.113.20", email) for _ in range(5)] == [None] * 5


@pytest.mark.parametrize(
    ("headers", "hops", "ip"),
    [
        ([], 1, "10.0.0.1"),
        (["203.0.113.5"], 1, "203.0.113.5"),
        (["6.6.6.6, 203.0.113.5"], 1, "203.0.113.5"),
        (["6.6.6.6", "203.0.113.5"], 1, "203.0.113.5"),
        (["6.6.6.6, 203.0.113.5, 35.0.0.1"], 2, "203.0.113.5"),
        (["203.0.113.5"], 2, "10.0.0.1"),
        (["6.6.6.6"], 0, "10.0.0.1"),
    ],
)
def test_the_callers_address_is_the_one_our_proxies_saw(headers, hops, ip):
    scope = {
        "type": "http",
        "headers": [(b"x-forwarded-for", h.encode()) for h in headers],
        "client": ("10.0.0.1", 1),
    }
    assert client_ip(Request(scope), hops) == ip
