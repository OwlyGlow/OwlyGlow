"""
A. Fencing an old primary (forced promotion).

A1: does a term_bump on a majority of safekeepers stop a live compute from
    committing? And does the "fence timeline" operation (fence.py) do it?
A2: what compute_ctl and the clients see when the walproposer loses its
    mandate.
A3: which LSN is the last committed one once the compute is dead: the
    highest commit_lsn of the safekeepers, or the flush_lsn reached by a
    majority?
"""

from __future__ import annotations

import re
import time
from typing import Any

import fence
import pytest
from harness import PG_VERSION, Env, Writer, int_to_lsn, lsn_to_int, wait_until


def sk_summary(env: Env, t: str, tl: str) -> list[dict[str, Any]]:
    out = []
    for st in env.sk_statuses(t, tl):
        if "error" in st:
            out.append(st)
            continue
        out.append(
            {
                "sk": st["sk_id"],
                "term": st["acceptor_state"]["term"],
                "last_log_term": st["acceptor_state"]["epoch"],
                "flush_lsn": st["flush_lsn"],
                "commit_lsn": st["commit_lsn"],
            }
        )
    return out


def quorum_flush_lsn(sks: list[dict[str, Any]]) -> str:
    flushes = sorted((lsn_to_int(s["flush_lsn"]) for s in sks), reverse=True)
    return int_to_lsn(flushes[len(flushes) // 2])


def max_commit_lsn(sks: list[dict[str, Any]]) -> str:
    return int_to_lsn(max(lsn_to_int(s["commit_lsn"]) for s in sks))


def grep(logs: str, pattern: str) -> list[str]:
    return [line.strip()[:400] for line in logs.splitlines() if re.search(pattern, line)]


def test_a1_term_bump_majority(env_a: Env, rec):
    """A1 + A2 with a plain term_bump on 2 of the 3 safekeepers."""
    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    old = env_a.compute("old", t, tl).start()
    start_time_before = old.sql("select pg_postmaster_start_time()::text")[0][0]
    w = Writer(old).setup().start()
    w2 = Writer(old, table="writer_short_timeout", statement_timeout="200ms").setup().start()
    time.sleep(3)

    rec["sk_before"] = sk_summary(env_a, t, tl)
    t_bump = time.time()
    rec["term_bump"] = [sk.term_bump(t, tl) for sk in env_a.safekeepers[:2]]
    time.sleep(20)
    w.stop()
    w2.stop()
    rec["sk_after_20s"] = sk_summary(env_a, t, tl)
    rec["short_timeout_writer_around_bump"] = w2.stats(t_bump - 1, t_bump + 10)

    after = [c for c in w.commits if c.ok and c.start > t_bump + 0.001]
    rec["commits_confirmed_started_after_bump"] = len(after)
    rec["first_confirmed_after_bump_s"] = (
        round(after[0].start + after[0].latency - t_bump, 3) if after else None
    )
    rec["writer_around_bump"] = w.stats(t_bump - 1, t_bump + 10)
    logs = old.logs()
    rec["walproposer_log"] = grep(
        logs, r"rejected our request|walproposer elected in term|PANIC|terminated by signal"
    )[:10]
    rec["compute_still_running"] = old.is_running()
    rec["postmaster_restarted"] = (
        old.sql("select pg_postmaster_start_time()::text")[0][0] != start_time_before
    )
    rec["compute_ctl_status"] = old.status()["status"]

    # The answer measured on the current code: the old compute takes the
    # mandate back about a second later.
    rec["verdict"] = "fenced" if not after else "NOT fenced"


@pytest.mark.parametrize("mode", ["busy", "idle", "pristine"])
def test_a1_fence_timeline(env: Env, rec, mode: str):
    """A1 with the documented "fence timeline" operation (fence.py).

    busy: the writer runs during the fence. idle: the compute is idle when
    it is fenced, and a client tries to write afterwards (the case where a
    plain sync-safekeepers has nothing to sync and writes no term).
    pristine: like idle, but the compute has written no WAL since it started
    (its basebackup LSN is still the end of WAL)."""
    busy = mode == "busy"
    t = env.new_tenant()
    tl = env.new_timeline(t)
    old = env.compute("old", t, tl).start()
    w = Writer(old).setup()
    # A second client with a short statement_timeout: a COMMIT whose wait for
    # the safekeepers is cancelled is acknowledged with a WARNING only.
    w2 = Writer(old, table="writer_short_timeout", statement_timeout="200ms").setup()
    if busy:
        w.start()
        w2.start()
        time.sleep(3)
    elif mode == "idle":
        old.sql("insert into writer_log(seq) values (0)")
        time.sleep(2)
    else:
        old.restart()
        time.sleep(2)
        rec["pristine_wal_since_start"] = old.sql(
            "select pg_current_wal_insert_lsn()::text, pg_control_checkpoint()::text"
        )[0]

    rec["neon_safekeepers"] = env.neon_safekeepers(tl)
    rec["sk_before"] = sk_summary(env, t, tl)
    t_fence = time.time()
    res = fence.fence_timeline(env, t, tl)
    t_fenced = time.time()
    rec["fence_result"] = res
    rec["fence_duration_s"] = round(t_fenced - t_fence, 3)
    if not busy:
        w.start()
        w2.start()
    time.sleep(20)
    w.stop()
    w2.stop()
    rec["sk_after_20s"] = sk_summary(env, t, tl)

    after = [c for c in w.commits + w2.commits if c.ok and c.start > t_fenced]
    rec["commits_confirmed_started_after_fence"] = len(after)
    rec["commits_confirmed_after_fence_with_syncrep_warning"] = sum(
        1 for c in after if c.syncrep_warning
    )
    rec["syncrep_warnings_whole_test"] = sum(1 for c in w.commits + w2.commits if c.syncrep_warning)
    rec["writer_after_fence"] = w.stats(t_fenced, None)
    rec["writer_short_timeout_after_fence"] = w2.stats(t_fenced, None)
    logs = old.logs()
    rec["old_compute_log"] = grep(
        logs,
        r"rejected our request|walproposer elected in term|PANIC|another proposer|shutting down|exited|not syncing|syncing safekeepers",
    )[:15]
    rec["old_compute_container_running"] = old.is_running()

    # Everything the clients saw as committed is in a branch at the fence LSN.
    fence_lsn = res["lsn"]
    env.attached_pageserver(t).wait_ingested(t, tl, fence_lsn, timeout=60)
    br = env.new_timeline(t, tl, fence_lsn)
    reader = env.compute("reader", t, br).start()
    missing = {}
    for wr in (w, w2):
        present = {r[0] for r in reader.sql(f"select seq from {wr.table}")}
        missing[wr.table] = sorted(set(wr.confirmed) - present)
    rec["confirmed"] = {w.table: len(w.confirmed), w2.table: len(w2.confirmed)}
    rec["confirmed_missing_from_fence_lsn"] = {k: v[:20] for k, v in missing.items()}
    reader.stop()

    assert not [c for c in after if not c.syncrep_warning], (
        "a commit started after the fence was confirmed"
    )
    assert not missing[w.table]


def test_a3_last_committed_lsn(env_a: Env, rec):
    """Kill the compute while it writes; compare the candidate LSNs with
    what the clients saw confirmed. Repeated to catch the commit_lsn lag."""
    runs = []
    for i in range(5):
        t = env_a.new_tenant()
        tl = env_a.new_timeline(t)
        c = env_a.compute(f"victim{i}", t, tl).start()
        w = Writer(c).setup().start()
        time.sleep(4)
        c.kill("KILL")
        w.stop()
        sks = sk_summary(env_a, t, tl)
        cand = {"max_commit_lsn": max_commit_lsn(sks), "quorum_flush_lsn": quorum_flush_lsn(sks)}
        ps_before = env_a.pageserver.timeline(t, tl)["last_record_lsn"]

        # Can the pageserver serve the quorum flush LSN before anyone syncs
        # the safekeepers? (It only streams WAL up to commit_lsn.)
        try:
            env_a.pageserver.wait_ingested(t, tl, cand["quorum_flush_lsn"], timeout=10)
            reachable_before_sync = True
        except TimeoutError:
            reachable_before_sync = False

        # Sync the safekeepers without starting a primary (the fence tool
        # runs `postgres --sync-safekeepers`): this is the LSN a new primary
        # would start from.
        synced = fence.sync_safekeepers(env_a, t, tl)
        env_a.pageserver.wait_ingested(t, tl, synced, timeout=60)

        res = {"sk": sks, **cand, "pageserver_last_record_lsn_after_kill": ps_before,
               "quorum_flush_reachable_before_sync": reachable_before_sync,
               "sync_safekeepers_lsn": synced, "confirmed": len(w.confirmed)}  # fmt: skip
        for name, lsn in cand.items():
            br = env_a.new_timeline(t, tl, lsn)
            r = env_a.compute(f"check{i}-{name.split('_')[0]}", t, br).start()
            present = {x[0] for x in r.sql("select seq from writer_log")}
            r.stop()
            res[f"confirmed_missing_at_{name}"] = len(set(w.confirmed) - present)
        runs.append(res)
        print(res)
    rec["runs"] = runs
    rec["max_commit_lsn_lost_confirmed_commits"] = sum(
        1 for r in runs if r["confirmed_missing_at_max_commit_lsn"]
    )
    rec["quorum_flush_lsn_lost_confirmed_commits"] = sum(
        1 for r in runs if r["confirmed_missing_at_quorum_flush_lsn"]
    )
    assert rec["quorum_flush_lsn_lost_confirmed_commits"] == 0
    assert all(
        lsn_to_int(r["sync_safekeepers_lsn"]) >= lsn_to_int(r["quorum_flush_lsn"]) for r in runs
    )


def test_a2_compute_ctl_after_postgres_exit(env_a: Env, rec):
    """A2 (second half): when Postgres dies inside a running compute,
    compute_ctl does not restart it."""
    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    c = env_a.compute("a2", t, tl).start()
    from harness import docker

    # kill -9 the postmaster from inside the container
    docker(
        "exec",
        c.container,
        "sh",
        "-c",
        "kill -9 $(head -1 /var/db/postgres/compute/postmaster.pid)",
    )
    wait_until(lambda: not c.is_running(), timeout=120, what="compute container exit")
    logs = c.logs()
    rec["compute_ctl_log"] = grep(logs, r"Postgres exited|sync.safekeepers|shutting down|exit")[
        -10:
    ]
    from harness import docker as d

    rec["container_exit_code"] = d("inspect", "-f", "{{.State.ExitCode}}", c.container)


# Postgres versions whose fork ends the session when a wait for the safekeepers
# is cancelled, instead of acknowledging the commit (syncrep.c).
UNCONFIRMED_COMMIT_FIXED = {17, 18}


def test_a3_cancelled_commit_is_acknowledged(env_a: Env, rec):
    """A COMMIT waiting for the safekeepers and cancelled with
    pg_cancel_backend. Without the fix, it is acknowledged with a WARNING only,
    and if the compute then dies the transaction is lost: the client saw a
    success beyond the committed LSN. With the fix, the session ends and the
    client gets an error instead."""
    import threading

    from harness import docker

    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    c = env_a.compute("cancel", t, tl).start()
    c.sql("create table t(id int)")
    sks = [f"{env_a.project}-safekeeper{i}-1" for i in (1, 2, 3)]
    conn = c.connect()
    pid = conn.get_backend_pid()
    result: dict[str, Any] = {}

    def insert():
        t0 = time.time()
        try:
            with conn.cursor() as cur:
                cur.execute("insert into t values (42)")
            result["outcome"] = "success"
        except Exception as e:  # noqa: BLE001
            result["outcome"] = f"error: {e}"
        result["seconds"] = round(time.time() - t0, 3)
        result["notices"] = [n.strip() for n in conn.notices]

    try:
        # cut the safekeepers off the network: the WAL of the INSERT can't
        # reach them (with `docker pause`, it waits in their socket buffers
        # and is delivered when they resume)
        for sk in sks:
            docker("network", "disconnect", env_a.network, sk)
        th = threading.Thread(target=insert)
        th.start()
        time.sleep(2)
        result["blocked_after_2s"] = th.is_alive()
        c.sql("select pg_cancel_backend(%s)", (pid,))
        th.join(10)
        c.kill("KILL")
    finally:
        for i, sk in enumerate(sks, 1):
            docker(
                "network", "connect", "--alias", f"safekeeper{i}", env_a.network, sk, check=False
            )
        # the safekeepers listen on the address they resolved at start, which
        # changed: restart them (the compute is dead by now)
        docker("restart", *sks)
    rec["client_view"] = result
    lsn = fence.fence_timeline(env_a, t, tl)["lsn"]
    env_a.pageserver.wait_ingested(t, tl, lsn)
    r = env_a.compute("cancel-check", t, tl).start()
    rec["rows_after_restart"] = r.sql("select count(*) from t where id = 42")[0][0]
    rec["fixed_in_this_version"] = PG_VERSION in UNCONFIRMED_COMMIT_FIXED
    assert rec["rows_after_restart"] == 0
    if PG_VERSION in UNCONFIRMED_COMMIT_FIXED:
        assert result["outcome"] != "success", (
            "a commit not confirmed by the safekeepers was acknowledged"
        )
        assert any("terminating connection" in n for n in result["notices"]), result["notices"]
    else:
        # Not ported to this version yet: the known gap (OWLYSTACK-ANSWERS.md, point 2).
        assert result["outcome"] == "success"
