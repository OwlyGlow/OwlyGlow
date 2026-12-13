from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fixtures.neon_fixtures import (
        NeonEnvBuilder,
    )

from fixtures.neon_fixtures import wait_for_last_flush_lsn


def test_pageserver_reldir_v2(
    neon_env_builder: NeonEnvBuilder,
):
    env = neon_env_builder.init_start(
        initial_tenant_conf={
            "rel_size_v2_enabled": "false",
        }
    )

    endpoint = env.endpoints.create_start("main")
    # Create a relation in v1
    endpoint.safe_psql("CREATE TABLE foo1 (id INTEGER PRIMARY KEY, val text)")
    endpoint.safe_psql("CREATE TABLE foo2 (id INTEGER PRIMARY KEY, val text)")

    assert (
        env.pageserver.http_client().timeline_detail(env.initial_tenant, env.initial_timeline)[
            "rel_size_migration"
        ]
        == "legacy"
    )

    # Ensure the pageserver accepts the table creation SQLs before the migration. In theory, we can also do
    # a "wait_flush_lsn" here, but it's easier to just do a restart.
    env.pageserver.restart()

    # Switch to v2
    env.pageserver.http_client().update_tenant_config(
        env.initial_tenant,
        {
            "rel_size_v2_enabled": True,
        },
    )

    assert (
        env.pageserver.http_client().timeline_detail(env.initial_tenant, env.initial_timeline)[
            "rel_size_migration"
        ]
        == "legacy"
    )

    # Check if both relations are still accessible
    endpoint.safe_psql("SELECT * FROM foo1")
    endpoint.safe_psql("SELECT * FROM foo2")

    # Restart the endpoint
    endpoint.stop()
    endpoint.start()

    # Check if both relations are still accessible again after restart
    endpoint.safe_psql("SELECT * FROM foo1")
    endpoint.safe_psql("SELECT * FROM foo2")

    # Create a relation in v2
    endpoint.safe_psql("CREATE TABLE foo3 (id INTEGER PRIMARY KEY, val text)")
    endpoint.safe_psql("CREATE TABLE foo4 (id INTEGER PRIMARY KEY, val text)")
    # Delete a relation in v1
    endpoint.safe_psql("DROP TABLE foo1")
    # wait pageserver to apply the LSN
    wait_for_last_flush_lsn(env, endpoint, env.initial_tenant, env.initial_timeline)

    # Check if both relations are still accessible
    endpoint.safe_psql("SELECT * FROM foo2")
    endpoint.safe_psql("SELECT * FROM foo3")
    endpoint.safe_psql("SELECT * FROM foo4")

    # Restart the endpoint
    endpoint.stop()
    # This will acquire a basebackup, which lists all relations.
    endpoint.start()

    # Check if both relations are still accessible after restart
    endpoint.safe_psql("DROP TABLE IF EXISTS foo1")
    endpoint.safe_psql("SELECT * FROM foo2")
    endpoint.safe_psql("SELECT * FROM foo3")
    endpoint.safe_psql("SELECT * FROM foo4")
    endpoint.safe_psql("DROP TABLE foo3")
    # wait pageserver to apply the LSN
    wait_for_last_flush_lsn(env, endpoint, env.initial_tenant, env.initial_timeline)

    # Restart the endpoint again
    endpoint.stop()
    endpoint.start()

    # Check if relations are still accessible
    endpoint.safe_psql("DROP TABLE IF EXISTS foo1")
    endpoint.safe_psql("SELECT * FROM foo2")
    endpoint.safe_psql("DROP TABLE IF EXISTS foo3")
    endpoint.safe_psql("SELECT * FROM foo4")

    # Set the config to false to emulate the case where the config is not persisted when the tenant gets detached/attached.
    env.pageserver.http_client().update_tenant_config(
        env.initial_tenant,
        {
            "rel_size_v2_enabled": False,
        },
    )

    endpoint.stop()
    endpoint.start()

    # Check if the relation is still accessible
    endpoint.safe_psql("SELECT * FROM foo2")
    endpoint.safe_psql("SELECT * FROM foo4")

    env.pageserver.restart()

    assert (
        env.pageserver.http_client().timeline_detail(env.initial_tenant, env.initial_timeline)[
            "rel_size_migration"
        ]
        == "migrating"
    )

    assert (
        env.pageserver.http_client().timeline_detail(env.initial_tenant, env.initial_timeline)[
            "rel_size_migrated_at"
        ]
        is not None
    )


def test_rel_size_v2_database_dropped_and_made_again(neon_env_builder: NeonEnvBuilder):
    """
    OwlyGlow: dropping a database must also remove its relations from the rel_size_v2
    keyspace. A database made again under the same (tablespace, OID) used to find its old
    relations still marked as existing: CREATE DATABASE copies the template's relations with
    their relfilenodes, so every one of them met a stale entry (a warning while migrating, a
    failed ingest once migrated). Peat found it with PostgreSQL 19's tablespace regression
    test (ALTER DATABASE ... SET TABLESPACE away and back); Neon refuses CREATE TABLESPACE
    outside regression mode, so this test reuses the OID with CREATE DATABASE ... OID.
    """
    env = neon_env_builder.init_start(initial_tenant_conf={"rel_size_v2_enabled": "true"})
    endpoint = env.endpoints.create_start("main")

    for attempt in range(2):
        endpoint.safe_psql("CREATE DATABASE reusedb OID 60000")
        endpoint.safe_psql_many(
            [
                "CREATE TABLE t (id int PRIMARY KEY, val text)",
                f"INSERT INTO t SELECT g, 'r{attempt}-' || g FROM generate_series(1, 1000) g",
            ],
            dbname="reusedb",
        )
        wait_for_last_flush_lsn(env, endpoint, env.initial_tenant, env.initial_timeline)

        # Read it back from the pageserver.
        endpoint.stop()
        endpoint.start()
        assert endpoint.safe_psql("SELECT count(*) FROM t", dbname="reusedb")[0][0] == 1000
        if attempt == 0:
            endpoint.safe_psql("DROP DATABASE reusedb")
