"""
E. Instance identity: current_setting('neon.timeline_id').
"""

from __future__ import annotations

from typing import Any

import psycopg2
from harness import Env, docker, md5_password

ROLE = {
    "name": "app_user",
    "encrypted_password": md5_password("app_user", "app_pw"),
    "options": None,
}


def read_as(c, user="app_user", password="app_pw") -> tuple[str, str, bool]:
    superuser = c.sql(
        "select rolsuper from pg_roles where rolname = current_user", user=user, password=password
    )[0][0]
    tl, t = c.sql(
        "select current_setting('neon.timeline_id'), current_setting('neon.tenant_id')",
        user=user,
        password=password,
    )[0]
    return tl, t, superuser


def test_e1_timeline_id(env_a: Env, rec):
    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    c = env_a.compute("e1", t, tl, roles=[ROLE]).start()
    c.sql("select 1")
    tl_seen, t_seen, superuser = read_as(c)
    rec["non_superuser_reads"] = {
        "timeline_id": tl_seen,
        "tenant_id": t_seen,
        "rolsuper": superuser,
    }
    assert (tl_seen, t_seen, superuser) == (tl, t, False)

    # restart: same container (compute_ctl recreates PGDATA), then a new one
    c.docker_restart()
    after_restart = read_as(c)[0]
    c.restart()
    after_move = read_as(c)[0]
    rec["after_restart"] = after_restart
    rec["after_new_container"] = after_move
    assert after_restart == after_move == tl

    # a branch reports its own timeline id
    br = env_a.new_timeline(t, tl)
    cb = env_a.compute("e1b", t, br, roles=[ROLE]).start()
    on_branch = read_as(cb)[0]
    rec["on_branch"] = on_branch
    assert on_branch == br and on_branch != tl


def test_e2_timeline_id_cannot_be_changed(env_a: Env, rec):
    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    other = "0" * 31 + "1"
    c = env_a.compute("e2", t, tl, roles=[ROLE]).start()
    out: dict[str, Any] = {}
    out["pg_settings"] = c.sql(
        "select context, source from pg_settings where name = 'neon.timeline_id'"
    )[0]

    for who, kw in (("cloud_admin", {}), ("app_user", {"user": "app_user", "password": "app_pw"})):
        for stmt in (
            f"set neon.timeline_id = '{other}'",
            f"set session neon.timeline_id = '{other}'",
            f"select set_config('neon.timeline_id', '{other}', false)",
            f"alter system set neon.timeline_id = '{other}'",
            f"alter role {who} set neon.timeline_id = '{other}'",
            f"alter database postgres set neon.timeline_id = '{other}'",
        ):
            try:
                c.sql(stmt, **kw)
                out[f"{who}: {stmt}"] = "accepted"
            except psycopg2.Error as e:
                out[f"{who}: {stmt}"] = (
                    f"refused: {e.pgerror.strip().splitlines()[0] if e.pgerror else e}"
                )
    c.sql("select pg_reload_conf()")
    out["value_after_reload_new_session"] = c.sql("show neon.timeline_id")[0][0]
    out["value_seen_by_app_user"] = read_as(c)[0]
    # what ALTER SYSTEM wrote, if anything
    out["postgresql.auto.conf"] = docker(
        "exec", c.container, "sh", "-c", "cat /var/db/postgres/compute/postgresql.auto.conf || true"
    )
    rec["results"] = out
    # restart of the same container: compute_ctl rebuilds PGDATA from a basebackup
    try:
        c.docker_restart()
    except Exception:
        rec["restart_failure_log"] = [
            line[:400]
            for line in c.logs().splitlines()
            if "FATAL" in line or "ERROR" in line or "LOG:  parameter" in line
        ][-15:]
        raise
    out["value_after_restart"] = c.sql("show neon.timeline_id")[0][0]
    out["value_after_restart_app_user"] = read_as(c)[0]
    rec["results"] = out
    assert out["value_after_reload_new_session"] == tl
    assert out["value_seen_by_app_user"] == tl
    assert out["value_after_restart"] == tl
    assert out["value_after_restart_app_user"] == tl
    for k, v in out.items():
        if k.startswith(
            ("cloud_admin: set", "app_user: set", "cloud_admin: select", "app_user: select")
        ):
            assert v.startswith("refused"), (k, v)
