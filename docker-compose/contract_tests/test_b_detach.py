"""
B. detach_ancestor.

Topology: parent P (writer), and branches of P:
  S_early  at L0 < L1   (sibling, earlier)
  C        at L1        (the timeline we detach; writer; logical replication
                         subscriber of P)
  S_same   at L1        (sibling, same LSN)
  S_late   at L2 > L1   (sibling, later)
  G        child of C

B1: is C's compute interrupted / must it restart?
B2: which timelines are reparented?
B3: does the logical replication subscription P -> C survive; is the slot on
    P still valid?
B4: effect on P (I0: no interruption, no commit slower than 1 s).
"""

from __future__ import annotations

import re
import time
from typing import Any

from harness import Env, Writer, wait_until


def lsn_now(c) -> str:
    return str(c.sql("select pg_current_wal_flush_lsn()::text")[0][0])


def test_b_detach_ancestor(env_a: Env, rec):
    ps = env_a.pageserver
    t = env_a.new_tenant()
    P = env_a.new_timeline(t)
    pc = env_a.compute("parent", t, P).start()
    pc.sql("create table lr(id bigint primary key, v text)")
    pc.sql("create publication pub for table lr")
    w_parent = Writer(pc).setup()
    w_parent.start()
    time.sleep(2)

    def branch(at: str) -> str:
        ps.wait_ingested(t, P, at)
        return env_a.new_timeline(t, P, at)

    S_early = branch(lsn_now(pc))
    time.sleep(1)
    L1 = lsn_now(pc)
    C = branch(L1)
    S_same = branch(L1)
    time.sleep(1)
    S_late = branch(lsn_now(pc))

    cc = env_a.compute("child", t, C).start()
    G_lsn = cc.sql("select pg_current_wal_flush_lsn()::text")[0][0]
    G = env_a.new_timeline(t, C, G_lsn)

    # logical replication P -> C (CDC-like: no initial copy)
    cc.sql("truncate lr")
    cc.sql(
        "create subscription sub connection 'host=parent port=55433 user=cloud_admin "
        "password=cloud_admin dbname=postgres' publication pub with (copy_data = false)"
    )
    stop_lr = False
    import threading

    lr_seq = [0]

    def lr_writer():
        conn = pc.connect()
        while not stop_lr:
            lr_seq[0] += 1
            try:
                conn.cursor().execute("insert into lr values (%s, 'x')", (lr_seq[0],))
            except Exception:  # noqa: BLE001
                conn = pc.connect()
            time.sleep(0.01)

    th = threading.Thread(target=lr_writer, daemon=True)
    th.start()
    wait_until(
        lambda: cc.sql("select count(*) from lr")[0][0] > 10, what="subscription to replicate"
    )

    w_child = Writer(cc, table="child_log").setup().start()
    time.sleep(3)
    slot_before = pc.sql(
        "select slot_name, active, restart_lsn::text, confirmed_flush_lsn::text, wal_status from pg_replication_slots"
    )
    child_start_before = cc.sql("select pg_postmaster_start_time()::text")[0][0]

    t0 = time.time()
    res = ps.put(f"/v1/tenant/{t}/timeline/{C}/detach_ancestor", timeout=600)
    t1 = time.time()
    time.sleep(8)
    rows_lr_before = cc.sql("select count(*) from lr")[0][0]
    time.sleep(3)
    rows_lr_after = cc.sql("select count(*) from lr")[0][0]
    stop_lr = True
    th.join(5)
    w_parent.stop()
    w_child.stop()

    out: dict[str, Any] = {"detach_response": res, "detach_s": round(t1 - t0, 3)}
    # B4: parent
    out["parent_writer_during_detach"] = w_parent.stats(t0 - 0.5, t1 + 2)
    out["parent_writer_baseline"] = w_parent.stats(t0 - 4, t0 - 0.5)
    # B1: detached child
    out["child_writer_during_detach"] = w_child.stats(t0 - 0.5, t1 + 2)
    out["child_postmaster_restarted"] = (
        cc.sql("select pg_postmaster_start_time()::text")[0][0] != child_start_before
    )
    out["child_compute_status"] = cc.status()["status"]
    out["child_compute_pageserver_reconnects"] = [
        line[:300]
        for line in cc.logs().splitlines()
        if re.search(r"pageserver|reconnect|getpage", line, re.I)
        and re.search(r"ERROR|WARN|LOG", line)
    ][-6:]
    out["parent_compute_pageserver_log"] = [
        line[:300]
        for line in pc.logs().splitlines()
        if re.search(r"pageserver", line, re.I) and re.search(r"ERROR|WARN|LOG", line)
    ][-6:]
    # B2: ancestry after the detach
    tls = {x["timeline_id"]: x for x in ps.timelines(t)}
    names: dict[Any, Any] = {
        P: "P",
        C: "C",
        S_early: "S_early",
        S_same: "S_same",
        S_late: "S_late",
        G: "G",
    }
    out["ancestry_after"] = {
        names[k]: {
            "ancestor": names.get(v.get("ancestor_timeline_id"), v.get("ancestor_timeline_id")),
            "ancestor_lsn": v.get("ancestor_lsn"),
        }
        for k, v in tls.items()
        if k in names
    }
    out["reparented"] = sorted(names.get(x, x) for x in res.get("reparented_timelines", []))
    # B3: logical replication
    out["slot_on_parent_before"] = slot_before
    out["slot_on_parent_after"] = pc.sql(
        "select slot_name, active, restart_lsn::text, confirmed_flush_lsn::text, wal_status from pg_replication_slots"
    )
    out["subscription_rows_8s_after_detach"] = rows_lr_before
    out["subscription_rows_11s_after_detach"] = rows_lr_after
    out["subscription_still_receiving"] = rows_lr_after > rows_lr_before
    out["subscription_state"] = cc.sql(
        "select s.subname, s.subenabled, st.pid is not null from pg_subscription s left join pg_stat_subscription st on st.subid = s.oid"
    )
    # pageserver: was the tenant reset?
    plog = subprocess_logs(env_a)
    out["pageserver_log"] = [
        line[:300]
        for line in plog.splitlines()
        if t in line and re.search(r"tenant_reset|shutdown|Shutting down|reset|detach", line, re.I)
    ][:12]
    rec["results"] = out
    assert out["parent_writer_during_detach"]["errors"] == 0
    assert out["parent_writer_during_detach"].get("max_ms", 0) < 1000, "I0 violated on the parent"


def subprocess_logs(env: Env) -> str:
    import subprocess

    r = subprocess.run(
        ["docker", "logs", "--since", "3m", f"{env.project}-pageserver-1"],
        capture_output=True,
        text=True,
    )
    return r.stdout + r.stderr


def _reset_window(plog: str, tenant: str) -> dict[str, Any]:
    """Pageserver log timestamps: first timeline shutdown -> tenant re-activated."""
    shut = [
        ln.split()[0] for ln in plog.splitlines() if tenant in ln and "shutdown_mode=Reload" in ln
    ]
    act = [
        ln.split()[0]
        for ln in plog.splitlines()
        if tenant in ln and "activation attempt finished" in ln
    ]
    if not shut:
        return {"reset_seen": False}
    first = shut[0]
    after = [a for a in act if a > first]
    return {"reset_seen": True, "first_shutdown": first, "reactivated": after[0] if after else None}


def test_b4_detach_parent_cache_misses(env_a: Env, rec):
    """B4 under the worst case: the parent reads pages that are not in its
    shared_buffers (no local file cache), so every read goes to the pageserver
    while the tenant is reset by the detach."""
    import random
    import threading

    ps = env_a.pageserver
    t = env_a.new_tenant()
    P = env_a.new_timeline(t)
    pc = env_a.compute("parent", t, P, settings={"shared_buffers": "16MB"}).start()
    pc.sql("create table big(id int primary key, pad text)")
    pc.sql("alter table big alter column pad set storage plain")
    # incompressible ~1 kB rows: ~60 MB heap, far above shared_buffers
    pc.sql(
        "insert into big select g, (select string_agg(md5(random()::text || g || i), '') "
        "from generate_series(1, 28) i) from generate_series(1, 60000) g"
    )
    pc.sql("checkpoint")
    w_parent = Writer(pc).setup().start()

    stop = [False]
    reads: list[tuple[float, float, str | None]] = []  # (t_start, ms, error)

    def reader():
        conn = pc.connect()
        cur = conn.cursor()
        while not stop[0]:
            k = random.randint(1, 60000)
            s = time.time()
            err = None
            try:
                cur.execute("select length(pad) from big where id = %s", (k,))
                cur.fetchall()
            except Exception as e:  # noqa: BLE001
                err = str(e).splitlines()[0]
                conn = pc.connect()
                cur = conn.cursor()
            reads.append((s, (time.time() - s) * 1000, err))

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    time.sleep(1)
    L = lsn_now(pc)
    ps.wait_ingested(t, P, L)
    C = env_a.new_timeline(t, P, L)
    time.sleep(4)

    t0 = time.time()
    res = ps.put(f"/v1/tenant/{t}/timeline/{C}/detach_ancestor", timeout=600)
    t1 = time.time()
    time.sleep(4)
    stop[0] = True
    th.join(10)
    w_parent.stop()

    def rstats(a, b):
        sel = [r for r in reads if a <= r[0] <= b]
        ms = sorted(r[1] for r in sel if r[2] is None)
        return {
            "reads": len(sel),
            "errors": sorted({r[2] for r in sel if r[2]}),
            "p50_ms": round(ms[len(ms) // 2], 2) if ms else None,
            "max_ms": round(ms[-1], 2) if ms else None,
        }

    hits = pc.sql("select blks_read, blks_hit from pg_stat_database where datname = 'postgres'")[0]
    rel_size = pc.sql("select pg_size_pretty(pg_relation_size('big'))")[0][0]
    out = {
        "detach_s": round(t1 - t0, 3),
        "reparented": res.get("reparented_timelines"),
        "reader_baseline": rstats(t0 - 4, t0 - 0.2),
        "reader_during_detach": rstats(t0 - 0.2, t1 + 2),
        "writer_baseline": w_parent.stats(t0 - 4, t0 - 0.2),
        "writer_during_detach": w_parent.stats(t0 - 0.2, t1 + 2),
        "pg_stat_database_blks_read_hit": hits,
        "table_size": rel_size,
        "lfc": pc.sql(
            "select name, setting from pg_settings where name like 'neon.file_cache%' or name = 'shared_buffers'"
        ),
        "pageserver_reset_window": _reset_window(subprocess_logs(env_a), t),
        "parent_compute_pageserver_log": [
            line[:300]
            for line in pc.logs().splitlines()
            if re.search(r"pageserver|getpage", line, re.I) and re.search(r"ERROR|WARN|LOG", line)
        ][-8:],
    }
    rec["results"] = out
    assert out["writer_during_detach"]["errors"] == 0
    assert out["reader_during_detach"]["errors"] == []
    assert out["reader_during_detach"]["max_ms"] < 1000, "I0 violated on parent reads"
    assert out["writer_during_detach"].get("max_ms", 0) < 1000, "I0 violated on parent writes"
