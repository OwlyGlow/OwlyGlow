"""
A commit that a majority of safekeepers has not confirmed is not durable: once
the compute is fenced, a new primary would not have it. Whatever interrupts the
wait for the safekeepers, the client must never be told that such a commit
succeeded.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

import psycopg2
import psycopg2.errors
import pytest
from fixtures.log_helper import log
from fixtures.pg_version import PgVersion
from fixtures.utils import run_only_on_postgres, wait_until

if TYPE_CHECKING:
    from typing import Any

    from fixtures.neon_fixtures import Endpoint, NeonEnv, NeonEnvBuilder


ONLY_V17 = run_only_on_postgres(
    [PgVersion.V17], "the cancelled-commit fix is only in the Postgres 17 fork for now"
)


def _start(neon_env_builder: NeonEnvBuilder) -> tuple[NeonEnv, Endpoint]:
    neon_env_builder.num_safekeepers = 3
    env = neon_env_builder.init_start()
    endpoint = env.endpoints.create_start("main")
    endpoint.safe_psql("create table t(id int)")
    return env, endpoint


def _backend_gone(endpoint: Endpoint, pid: int):
    rows = endpoint.safe_psql(f"select count(*) from pg_stat_activity where pid = {pid}")
    assert rows[0][0] == 0, f"backend {pid} still exists"


@ONLY_V17
@pytest.mark.parametrize(
    "interrupt", ["pg_cancel_backend", "client_cancel", "statement_timeout", "pg_terminate_backend"]
)
def test_unconfirmed_commit_not_acknowledged(neon_env_builder: NeonEnvBuilder, interrupt: str):
    env, endpoint = _start(neon_env_builder)
    postmaster_start = endpoint.safe_psql("select pg_postmaster_start_time()")[0][0]

    # A session opened before, which must not be affected.
    bystander = endpoint.connect()

    # Without a majority of safekeepers, a commit waits for them forever.
    for sk in env.safekeepers[1:]:
        sk.stop()

    writer = endpoint.connect()
    with writer.cursor() as cur:
        cur.execute("select pg_backend_pid()")
        row = cur.fetchone()
        assert row is not None
        pid = int(row[0])
        if interrupt == "statement_timeout":
            cur.execute("set statement_timeout = '3s'")

    outcome: dict[str, Any] = {}

    def write():
        try:
            with writer.cursor() as cur:
                cur.execute("insert into t values (1)")
            outcome["acknowledged"] = True
        except psycopg2.Error as e:
            outcome["error"] = e

    thread = threading.Thread(target=write, daemon=True)
    thread.start()

    def waiting_for_safekeepers():
        rows = endpoint.safe_psql(f"select wait_event from pg_stat_activity where pid = {pid}")
        assert rows == [("SyncRep",)], rows

    wait_until(waiting_for_safekeepers)

    if interrupt == "pg_cancel_backend":
        endpoint.safe_psql(f"select pg_cancel_backend({pid})")
    elif interrupt == "client_cancel":
        writer.cancel()
    elif interrupt == "pg_terminate_backend":
        endpoint.safe_psql(f"select pg_terminate_backend({pid})")
    # statement_timeout fires by itself

    thread.join(timeout=60)
    assert not thread.is_alive(), "the commit is still waiting"
    log.info(f"outcome after {interrupt}: {outcome}")
    assert "acknowledged" not in outcome, (
        f"{interrupt}: a commit not confirmed by the safekeepers was acknowledged"
    )
    assert isinstance(outcome["error"], psycopg2.OperationalError), outcome
    wait_until(lambda: _backend_gone(endpoint, pid))
    if interrupt != "pg_terminate_backend":
        assert endpoint.log_contains(
            "canceling the wait for the safekeepers and terminating connection due to user request"
        )

    # Other sessions and the postmaster are not affected.
    with bystander.cursor() as cur:
        cur.execute("select count(*) from pg_stat_activity")
    assert endpoint.safe_psql("select pg_postmaster_start_time()")[0][0] == postmaster_start
    assert not endpoint.log_contains("terminated by signal|server process .* was terminated")

    # Once the safekeepers are back, commits are confirmed again.
    for sk in env.safekeepers[1:]:
        sk.start()
    endpoint.safe_psql("insert into t values (2)")
    with bystander.cursor() as cur:
        cur.execute("insert into t values (3)")
    assert endpoint.safe_psql("select pg_postmaster_start_time()")[0][0] == postmaster_start


@ONLY_V17
def test_cancel_outside_safekeeper_wait_unchanged(neon_env_builder: NeonEnvBuilder):
    """A cancel that does not interrupt a wait for the safekeepers keeps the session."""
    _env, endpoint = _start(neon_env_builder)

    conn = endpoint.connect()
    with conn.cursor() as cur:
        cur.execute("select pg_backend_pid()")
        row = cur.fetchone()
        assert row is not None
        pid = int(row[0])

    def sleep_then_cancel():
        def sleeping():
            rows = endpoint.safe_psql(f"select wait_event from pg_stat_activity where pid = {pid}")
            assert rows == [("PgSleep",)], rows

        wait_until(sleeping)
        endpoint.safe_psql(f"select pg_cancel_backend({pid})")

    canceller = threading.Thread(target=sleep_then_cancel, daemon=True)
    canceller.start()
    with pytest.raises(psycopg2.errors.QueryCanceled):
        with conn.cursor() as cur:
            cur.execute("select pg_sleep(60)")
    canceller.join()

    with conn.cursor() as cur:
        cur.execute("set statement_timeout = '1s'")
        with pytest.raises(psycopg2.errors.QueryCanceled):
            cur.execute("select pg_sleep(60)")
        cur.execute("reset statement_timeout")
        # The session is still usable, and commits as before.
        cur.execute("insert into t values (1)")
        cur.execute("select pg_backend_pid()")
        assert cur.fetchone() == (pid,)
    assert endpoint.safe_psql("select count(*) from t") == [(1,)]
    assert not endpoint.log_contains("canceling the wait for the safekeepers")
