"""
D. Branches and their effect on the parent.

D1: branch at a just-committed LSN while the continuous writer runs on the
    parent: parent commit latency during the creation, creation time, time
    to the first SELECT on the branch.
D2: L not yet at the pageserver (wait / error); is the branch exactly the
    parent at L?
D3: protecting L between the cut and the branch creation (pitr_interval,
    LSN lease).
D4: deleting a timeline with children; timeline archival.
"""

from __future__ import annotations

import statistics
import time
from typing import Any

from harness import Env, HttpError, Writer, int_to_lsn, lsn_to_int


def content_digest(c, table: str = "writer_log") -> dict[str, Any]:
    count, mx, digest = c.sql(
        f"select count(*), coalesce(max(seq), 0), md5(coalesce(string_agg(seq::text, ',' order by seq), '')) from {table}"
    )[0]
    return {"count": count, "max_seq": mx, "md5": digest}


def test_d1_branch_under_load(env_a: Env, rec):
    t = env_a.new_tenant()
    parent = env_a.new_timeline(t)
    p = env_a.compute("parent", t, parent).start()
    w = Writer(p).setup().start()
    time.sleep(5)
    baseline = w.stats(time.time() - 4, time.time())
    runs = []
    for i in range(5):
        lsn = p.sql("select pg_current_wal_flush_lsn()::text")[0][0]
        t0 = time.time()
        br = env_a.new_timeline(t, parent, lsn)
        t1 = time.time()
        c = env_a.compute(f"br{i}", t, br).start(wait=False)
        c.wait_ready()
        c.sql("select count(*) from writer_log")
        t2 = time.time()
        runs.append(
            {
                "lsn": lsn,
                "create_s": round(t1 - t0, 3),
                "first_select_after_create_s": round(t2 - t1, 3),
                "parent_during_create": w.stats(t0, t1),
                "parent_during_create_and_compute_start": w.stats(t0, t2),
            }
        )
        c.stop()
        time.sleep(2)
    w.stop()
    rec["baseline_parent"] = baseline
    rec["runs"] = runs
    worst = max(r["parent_during_create_and_compute_start"].get("max_ms", 0) for r in runs)
    rec["summary"] = {
        "create_s_median": statistics.median(r["create_s"] for r in runs),
        "create_s_max": max(r["create_s"] for r in runs),
        "first_select_s_median": statistics.median(r["first_select_after_create_s"] for r in runs),
        "first_select_s_max": max(r["first_select_after_create_s"] for r in runs),
        "parent_max_commit_ms_during_ops": worst,
        "parent_errors_during_ops": sum(
            r["parent_during_create_and_compute_start"]["errors"] for r in runs
        ),
    }
    assert rec["summary"]["parent_errors_during_ops"] == 0
    assert worst < 1000, "I0: a parent commit took more than 1 s"


def test_d2_branch_lsn_not_yet_at_pageserver(env_a: Env, rec):
    t = env_a.new_tenant()
    parent = env_a.new_timeline(t)
    p = env_a.compute("parent", t, parent).start()
    w = Writer(p).setup()
    w.start()
    time.sleep(2)
    w.stop()
    # L in the future: 256 KiB of WAL that has not been written yet
    cur = p.sql("select pg_current_wal_insert_lsn()::text")[0][0]
    future = int_to_lsn(lsn_to_int(cur) + 256 * 1024)
    ps_last = env_a.pageserver.timeline(t, parent)["last_record_lsn"]
    out = {
        "current_insert_lsn": cur,
        "requested_lsn": future,
        "pageserver_last_record_lsn": ps_last,
    }

    # 1) the WAL arrives 5 s later: the creation waits for it
    import threading

    def write_later():
        time.sleep(5)
        p.sql(
            "insert into writer_log(seq, pad) select g, repeat('y', 1000) from generate_series(1000000, 1000400) g"
        )

    th = threading.Thread(target=write_later)
    th.start()
    t0 = time.time()
    br = env_a.new_timeline(t, parent, future)
    out["create_waited_s"] = round(time.time() - t0, 3)
    th.join()
    out["branch_ancestor_lsn"] = env_a.pageserver.timeline(t, br)["ancestor_lsn"]

    # 2) exact content at L: branch vs a read-only (static) compute of the
    #    parent pinned at the same LSN
    w2 = Writer(p)
    w2.seq = 2_000_000  # after the rows already written
    w2.start()
    time.sleep(1)
    lsn = p.sql("select pg_current_wal_flush_lsn()::text")[0][0]
    time.sleep(1)
    br2 = env_a.new_timeline(t, parent, lsn)
    w2.stop()
    b = env_a.compute("d2branch", t, br2).start()
    s = env_a.compute("d2static", t, parent, spec_extra={"mode": {"Static": lsn}}).start()
    out["exact_lsn"] = lsn
    out["branch_content"] = content_digest(b)
    out["static_parent_content_at_lsn"] = content_digest(s)
    out["parent_content_now"] = content_digest(p)
    rec["results"] = out
    assert out["branch_content"] == out["static_parent_content_at_lsn"]
    assert out["branch_content"] != out["parent_content_now"]

    # 3) L never arrives: wait_lsn_timeout (300 s by default), then an error
    never = int_to_lsn(
        lsn_to_int(p.sql("select pg_current_wal_insert_lsn()::text")[0][0]) + 64 * 1024 * 1024
    )
    t0 = time.time()
    try:
        env_a.new_timeline(t, parent, never, timeout=600)
        out["never_arriving"] = "created?!"
    except HttpError as e:
        out["never_arriving"] = {
            "status": e.status,
            "body": e.body[:300],
            "after_s": round(time.time() - t0, 1),
        }
    rec["results"] = out
    assert isinstance(out["never_arriving"], dict) and out["never_arriving"]["status"] == 406


def test_d3_protect_lsn(env: Env, rec):
    """pitr_interval = 0 and gc_horizon = 0: only a lease protects L."""
    # GC is skipped for one lease length after a tenant attaches (leases are
    # not persisted): use 30 s leases and wait for that grace period to end.
    t = env.new_tenant(
        {
            "pitr_interval": "0s",
            "gc_horizon": 0,
            "gc_period": "0s",
            "checkpoint_distance": 1024 * 1024,
            "lsn_lease_length": "30s",
        }
    )
    attached = time.time()
    parent = env.new_timeline(t)
    p = env.compute("parent", t, parent).start()
    p.sql("create table t(id int, pad text)")
    p.sql("insert into t select g, repeat('x', 500) from generate_series(1, 20000) g")
    leased = p.sql("select pg_current_wal_flush_lsn()::text")[0][0]
    p.sql("insert into t select g, repeat('x', 500) from generate_series(20001, 40000) g")
    unleased = p.sql("select pg_current_wal_flush_lsn()::text")[0][0]
    p.sql("update t set pad = repeat('z', 500)")
    p.sql("checkpoint")
    end = p.sql("select pg_current_wal_flush_lsn()::text")[0][0]
    # Leases go through the storage controller when there is one; compaction
    # and GC are run on the pageserver that holds the tenant.
    api = env.api()
    ps = env.attached_pageserver(t)
    ps.wait_ingested(t, parent, end)
    out: dict[str, Any] = {"leased_lsn": leased, "unleased_lsn": unleased}
    time.sleep(max(0.0, attached + 35 - time.time()))
    out["lease"] = api.post(f"/v1/tenant/{t}/timeline/{parent}/lsn_lease", json={"lsn": leased})
    # layers (checkpoint_distance = 1 MiB), image layers, upload, then GC
    # (the /checkpoint API is testing-only in release builds)
    ps.put(
        f"/v1/tenant/{t}/timeline/{parent}/compact?force_image_layer_creation=true&wait_until_uploaded=true",
        timeout=300,
    )
    out["gc"] = ps.put(
        f"/v1/tenant/{t}/timeline/{parent}/do_gc", json={"gc_horizon": 0}, timeout=300
    )
    detail = ps.timeline(t, parent)
    out["gc_cutoffs"] = {
        k: detail.get(k)
        for k in (
            "latest_gc_cutoff_lsn",
            "applied_gc_cutoff_lsn",
            "planned_gc_cutoff_lsn",
            "gc_info",
        )
    }

    for name, lsn in (("leased", leased), ("unleased", unleased)):
        try:
            br = env.new_timeline(t, parent, lsn)
            c = env.compute(f"d3{name}", t, br).start()
            out[f"branch_at_{name}"] = {
                "created": True,
                "rows": c.sql("select count(*) from t")[0][0],
            }
            c.stop()
        except HttpError as e:
            out[f"branch_at_{name}"] = {"created": False, "status": e.status, "body": e.body[:300]}
    # a lease below the GC cutoff is refused
    try:
        api.post(f"/v1/tenant/{t}/timeline/{parent}/lsn_lease", json={"lsn": unleased})
        out["late_lease_on_unleased"] = "granted"
    except HttpError as e:
        out["late_lease_on_unleased"] = {"status": e.status, "body": e.body[:200]}
    rec["results"] = out
    assert out["branch_at_leased"]["created"] and out["branch_at_leased"]["rows"] == 20000
    # the lease is answered with its expiry, through the storage controller too
    assert isinstance(out["lease"], dict) and out["lease"].get("valid_until"), out["lease"]
    assert not out["branch_at_unleased"]["created"], "GC kept an LSN nothing protected"
    assert out["late_lease_on_unleased"] != "granted", "a lease below the GC cutoff was granted"


def test_d4_delete_parent_and_archival(env_a: Env, rec):
    t = env_a.new_tenant()
    parent = env_a.new_timeline(t)
    p = env_a.compute("parent", t, parent).start()
    p.sql("create table t as select g from generate_series(1, 1000) g")
    lsn = p.sql("select pg_current_wal_flush_lsn()::text")[0][0]
    env_a.pageserver.wait_ingested(t, parent, lsn)
    child = env_a.new_timeline(t, parent, lsn)
    ps = env_a.pageserver
    out: dict[str, Any] = {}
    try:
        ps.delete(f"/v1/tenant/{t}/timeline/{parent}")
        out["delete_parent_with_child"] = "accepted?!"
    except HttpError as e:
        out["delete_parent_with_child"] = {"status": e.status, "body": e.body[:200]}

    # archive the parent first: refused while the child is not archived
    try:
        ps.put(f"/v1/tenant/{t}/timeline/{parent}/archival_config", json={"state": "Archived"})
        out["archive_parent_first"] = "accepted?!"
    except HttpError as e:
        out["archive_parent_first"] = {"status": e.status, "body": e.body[:200]}

    # archive the child (no compute on it), measure
    t0 = time.time()
    ps.put(f"/v1/tenant/{t}/timeline/{child}/archival_config", json={"state": "Archived"})
    out["archive_child_s"] = round(time.time() - t0, 3)
    # a compute can no longer start on it
    c = env_a.compute("archived", t, child)
    try:
        c.start(timeout=40)
        out["compute_on_archived"] = "started?!"
    except Exception as e:  # noqa: BLE001
        out["compute_on_archived"] = str(e).splitlines()[0][:200]
        out["compute_on_archived_log"] = [
            line[:300] for line in c.logs().splitlines() if "archived" in line.lower()
        ][:3]
        c.stop()
    # wait for the automatic offload (compaction loop)
    t0 = time.time()
    offloaded = None
    while time.time() - t0 < 180:
        ids = {x["timeline_id"] for x in ps.timelines(t)}
        if child not in ids:
            offloaded = round(time.time() - t0, 1)
            break
        time.sleep(2)
    out["offloaded_after_s"] = offloaded
    out["timelines_listed"] = sorted(x["timeline_id"] for x in ps.timelines(t))
    both = ps.get(f"/v1/tenant/{t}/timeline_and_offloaded")
    out["child_in_offloaded_list"] = child in {x["timeline_id"] for x in both.get("offloaded", [])}
    # unarchive and start a compute again
    t0 = time.time()
    ps.put(f"/v1/tenant/{t}/timeline/{child}/archival_config", json={"state": "Unarchived"})
    out["unarchive_s"] = round(time.time() - t0, 3)
    c2 = env_a.compute("unarchived", t, child).start()
    out["compute_after_unarchive_s"] = round(time.time() - t0, 3)
    out["rows_after_unarchive"] = c2.sql("select count(*) from t")[0][0]
    # delete the child, then the parent can be deleted
    c2.stop()
    ps.delete(f"/v1/tenant/{t}/timeline/{child}")
    time.sleep(2)
    p.stop()
    try:
        ps.delete(f"/v1/tenant/{t}/timeline/{parent}")
        out["delete_parent_after_child_deleted"] = "accepted"
    except HttpError as e:
        out["delete_parent_after_child_deleted"] = {"status": e.status, "body": e.body[:200]}
    rec["results"] = out
    assert out["delete_parent_with_child"]["status"] == 412
