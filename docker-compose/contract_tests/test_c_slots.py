"""
C. Logical replication slots and WAL retention.

C1: where the WAL held by an inactive slot is retained (compute pg_wal,
    safekeeper disk, remote storage).
C2: does max_slot_wal_keep_size bound the retention (slot -> unreserved ->
    lost), and does the invalidation survive a compute restart?
    It must not bound walproposer's own slot: WAL the safekeepers have not
    received is kept past the limit.
C3: does a slot survive a compute restart and a move to a new container,
    keeping its position (restart_lsn, confirmed_flush_lsn)?
C4: the logical replication monitor (neon.logical_replication_max_snap_files,
    neon.logical_replication_max_logicalsnapdir_size).
C5: drop_subscriptions_before_start on a branch.
C6: pg_create_logical_replication_slot under load, behind a long transaction,
    and how to interrupt it.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any

import psycopg2
import pytest
from fence import committed_lsn
from harness import Env, Writer, docker, lsn_to_int, wait_until

MiB = 1024 * 1024


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def gen_wal(c, mib: int) -> None:
    """Write about `mib` MiB of WAL (non-transactional logical messages: no
    table data, so only the WAL grows)."""
    conn = c.connect()
    cur = conn.cursor()
    for _ in range(mib):
        cur.execute(
            "select pg_logical_emit_message(false, 'fill', repeat(md5(random()::text), 32768))"
        )
    conn.close()


def du_k(container: str, path: str) -> int | None:
    out = docker("exec", container, "sh", "-c", f"du -sk {path} 2>/dev/null | cut -f1", check=False)
    return int(out) if out and out.isdigit() else None


def storage_usage(env: Env, c, t: str, tl: str) -> dict[str, Any]:
    pg_wal = c.sql(
        "select count(*), coalesce(sum(size), 0)::bigint, min(name), max(name) from pg_ls_waldir() where name ~ '^[0-9A-F]{24}$'"
    )[0]
    return {
        "compute_pg_wal": {
            "files": pg_wal[0],
            "mib": round(pg_wal[1] / MiB, 1),
            "oldest": pg_wal[2],
            "newest": pg_wal[3],
        },
        "safekeepers_local_kib": {
            sk.id: du_k(f"{env.project}-safekeeper{sk.id}-1", f"/data/{t}/{tl}")
            for sk in env.safekeepers
        },
        "remote_storage_safekeeper_wal_kib": du_k(
            f"{env.project}-minio-1", f"/data/neon/safekeeper/{t}/{tl}"
        ),
        "remote_storage_pageserver_kib": du_k(
            f"{env.project}-minio-1", f"/data/neon/pageserver/tenants/{t}"
        ),
        "pageserver_local_kib": du_k(f"{env.project}-pageserver-1", f"/data/.neon/tenants/{t}"),
    }


def slots(c) -> list[dict[str, Any]]:
    cols = [
        "slot_name",
        "active",
        "restart_lsn",
        "confirmed_flush_lsn",
        "wal_status",
        "safe_wal_size",
        "invalidation_reason",
    ]
    rows = c.sql(
        "select slot_name, active, restart_lsn::text, confirmed_flush_lsn::text, wal_status, safe_wal_size, "
        "invalidation_reason from pg_replication_slots order by slot_name"
    )
    return [dict(zip(cols, r, strict=False)) for r in rows]


def slot(c, name: str) -> dict[str, Any] | None:
    for s in slots(c):
        if s["slot_name"] == name:
            return s
    return None


def wait_safekeepers(
    env: Env, c, t: str, tl: str, out: dict[str, Any], timeout: float = 60
) -> None:
    """Wait until a majority of safekeepers has the compute's WAL up to its
    flush LSN. Non-transactional WAL (gen_wal) does not wait for them; if
    they fall more than max_slot_wal_keep_size behind, the compute keeps that
    WAL past the limit (test_c2_walproposer_slot_kept), which would blur what
    the limit does to the slot under test."""
    flush_lsn = c.sql("select pg_current_wal_flush_lsn()::text")[0][0]

    def majority_at_flush_lsn() -> bool:
        out["safekeepers"] = [
            {k: s.get(k) for k in ("sk_id", "flush_lsn", "commit_lsn", "error")}
            for s in env.sk_statuses(t, tl)
        ]
        return lsn_to_int(committed_lsn(env, t, tl)) >= lsn_to_int(flush_lsn)

    try:
        wait_until(
            majority_at_flush_lsn, timeout=timeout, what=f"a majority of safekeepers at {flush_lsn}"
        )
    except TimeoutError as e:
        raise TimeoutError(f"{e}; safekeepers: {out['safekeepers']}") from None


def changes(c, name: str, consume: bool = False, upto: int | None = None) -> list[str]:
    fn = "pg_logical_slot_get_changes" if consume else "pg_logical_slot_peek_changes"
    rows = c.sql(f"select data from {fn}(%s, null, %s)", (name, upto))
    return [r[0] for r in rows]


def inserted_ids(chs: list[str], table: str) -> list[int]:
    out = []
    for d in chs:
        if d.startswith(f"table public.{table}: INSERT:"):
            out.append(int(d.split("id[integer]:", 1)[1].split()[0]))
    return out


# ---------------------------------------------------------------------------
# C1
# ---------------------------------------------------------------------------


def test_c1_inactive_slot_retention(env_a: Env, rec):
    # small checkpoint_distance: the pageserver uploads layers soon, so the
    # safekeepers may remove their local WAL (their horizon ignores slots)
    t = env_a.new_tenant({"checkpoint_distance": 4 * MiB})
    tl = env_a.new_timeline(t)
    c = env_a.compute("c1", t, tl).start()
    out: dict[str, Any] = {}

    # control: 64 MiB without any slot
    gen_wal(c, 64)
    c.sql("checkpoint")
    time.sleep(5)  # let safekeepers / pageserver / backup catch up
    out["no_slot_after_64MiB"] = storage_usage(env_a, c, t, tl)

    c.sql("select pg_create_logical_replication_slot('c1_slot', 'test_decoding')")
    out["slot_created"] = slot(c, "c1_slot")
    gen_wal(c, 128)
    c.sql("checkpoint")
    time.sleep(5)
    out["inactive_slot_after_128MiB"] = storage_usage(env_a, c, t, tl)
    out["slot_after_128MiB"] = slot(c, "c1_slot")
    out["retained_by_slot_mib"] = round(
        c.sql(
            "select pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn) from pg_replication_slots where slot_name='c1_slot'"
        )[0][0]
        / MiB,
        1,
    )
    out["slot_restart_segment"] = c.sql(
        "select pg_walfile_name(restart_lsn) from pg_replication_slots where slot_name='c1_slot'"
    )[0][0]
    # safekeeper horizons: the slot is not one of them
    out["safekeeper_status"] = [
        {
            k: s.get(k)
            for k in (
                "sk_id",
                "commit_lsn",
                "flush_lsn",
                "backup_lsn",
                "remote_consistent_lsn",
                "peer_horizon_lsn",
            )
        }
        for s in env_a.sk_statuses(t, tl)
    ]

    # after a restart: pg_wal only holds WAL since the basebackup; can the slot
    # still be decoded from its restart_lsn?
    c.sql("create table c1t(id int)")
    c.sql("insert into c1t values (1)")
    c.restart()
    out["after_restart_usage"] = storage_usage(env_a, c, t, tl)
    out["after_restart_slot"] = slot(c, "c1_slot")
    try:
        chs = changes(c, "c1_slot")
        out["after_restart_decoding"] = {
            "ok": True,
            "changes": len(chs),
            "c1t_inserts": inserted_ids(chs, "c1t"),
        }
    except psycopg2.Error as e:
        out["after_restart_decoding"] = {"ok": False, "error": str(e).strip()[:300]}

    # C1-bis: make the pageserver upload everything, wait for the safekeepers
    # to drop the local segments the slot still needs, restart the compute
    # again and decode the slot from its restart_lsn
    env_a.pageserver.put(
        f"/v1/tenant/{t}/timeline/{tl}/compact?force_image_layer_creation=true&wait_until_uploaded=true",
        timeout=300,
    )
    need_seg = out["slot_restart_segment"]

    def sk_has_needed_segment() -> list[Any]:
        res = []
        for sk in env_a.safekeepers:
            files = docker(
                "exec", f"{env_a.project}-safekeeper{sk.id}-1", "ls", f"/data/{t}/{tl}", check=False
            ).split()
            segs = sorted(f for f in files if f[:24].isalnum() and len(f) >= 24)
            res.append(
                {
                    "sk_id": sk.id,
                    "oldest_local_segment": segs[0] if segs else None,
                    "segments": len(segs),
                }
            )
        return res

    try:
        wait_until(
            lambda: all(
                (x["oldest_local_segment"] or "Z") > need_seg for x in sk_has_needed_segment()
            ),
            timeout=180,
            interval=5,
            what="safekeepers to remove the segment the slot needs",
        )
        out["sk_removed_needed_segment"] = True
    except Exception:  # noqa: BLE001
        out["sk_removed_needed_segment"] = False
    out["sk_local_segments"] = sk_has_needed_segment()
    out["safekeeper_status_bis"] = [
        {k: s.get(k) for k in ("sk_id", "commit_lsn", "backup_lsn", "remote_consistent_lsn")}
        for s in env_a.sk_statuses(t, tl)
    ]
    c.restart()
    out["bis_usage"] = storage_usage(env_a, c, t, tl)
    try:
        chs = changes(c, "c1_slot")
        out["bis_decoding_from_remote_wal"] = {
            "ok": True,
            "changes": len(chs),
            "c1t_inserts": inserted_ids(chs, "c1t"),
        }
    except psycopg2.Error as e:
        out["bis_decoding_from_remote_wal"] = {"ok": False, "error": str(e).strip()[:300]}
    out["bis_compute_walreader_log"] = [
        ln[:250]
        for ln in c.logs().splitlines()
        if re.search(r"walreader|remote|safekeeper.*read", ln, re.I)
    ][-6:]
    rec["results"] = out
    assert (
        out["slot_restart_segment"] >= out["inactive_slot_after_128MiB"]["compute_pg_wal"]["oldest"]
    )
    assert out["after_restart_decoding"]["ok"]


# ---------------------------------------------------------------------------
# C2
# ---------------------------------------------------------------------------


def test_c2_max_slot_wal_keep_size(env: Env, rec):
    t = env.new_tenant()
    tl = env.new_timeline(t)
    c = env.compute(
        "c2", t, tl, settings={"max_slot_wal_keep_size": "32MB", "max_wal_size": "64MB"}
    ).start()
    out: dict[str, Any] = {
        "setting": c.sql(
            "select setting, unit, context from pg_settings where name='max_slot_wal_keep_size'"
        )
    }
    c.sql("create table c2t(id int)")
    c.sql("select pg_create_logical_replication_slot('c2_slot', 'test_decoding')")
    c.sql("insert into c2t values (1)")
    out["slot_initial"] = slot(c, "c2_slot")
    history = []
    for i in range(8):
        gen_wal(c, 16)
        # keep the safekeepers within max_slot_wal_keep_size, or the
        # checkpoint removes WAL they have not received (walproposer's slot is
        # bound by the same limit): only c2_slot should fall behind
        wait_safekeepers(env, c, t, tl, {})
        c.sql("checkpoint")
        s = slot(c, "c2_slot")
        assert s is not None
        wp = slot(c, "wal_proposer_slot")
        history.append(
            {
                "wal_mib_written": 16 * (i + 1),
                "wal_status": s["wal_status"],
                "safe_wal_size": s["safe_wal_size"],
                "wal_proposer_slot": wp and wp["wal_status"],
            }
        )
        assert wp is None or wp["wal_status"] != "lost", wp
        if s["wal_status"] == "lost":
            break
    out["status_history"] = history
    out["slot_after"] = slot(c, "c2_slot")
    out["compute_pg_wal_after"] = storage_usage(env, c, t, tl)["compute_pg_wal"]
    try:
        changes(c, "c2_slot")
        out["decode_after_lost"] = "ok"
    except psycopg2.Error as e:
        out["decode_after_lost"] = str(e).strip()[:300]

    # does the invalidation survive a restart (same container: docker restart)?
    # docker restart is a hard stop: compute_ctl, PID 1, forwards the signal
    # to Postgres and exits at once, so WAL that a majority of safekeepers has
    # not received yet is lost, here the invalidated slot's state (written
    # after the last commit, nobody waits for it). Wait for that majority
    # first: the question is whether a saved invalidation survives.
    out["flush_lsn_before_restart"] = c.sql("select pg_current_wal_flush_lsn()::text")[0][0]
    sk: dict[str, Any] = {}
    try:
        wait_safekeepers(env, c, t, tl, sk)
    finally:
        out["sk_before_restart"] = sk.get("safekeepers")
    c.docker_restart()
    out["slot_after_docker_restart"] = slot(c, "c2_slot")
    # and a new container (basebackup from the pageserver)
    c.restart()
    out["slot_after_new_container"] = slot(c, "c2_slot")
    try:
        chs = changes(c, "c2_slot")
        out["decode_after_new_container"] = {
            "ok": True,
            "changes": len(chs),
            "c2t_inserts": inserted_ids(chs, "c2t"),
        }
    except psycopg2.Error as e:
        out["decode_after_new_container"] = {"ok": False, "error": str(e).strip()[:300]}
    rec["results"] = out
    assert out["slot_after"]["wal_status"] == "lost"
    # the invalidation survives both kinds of restart
    for when in ("slot_after_docker_restart", "slot_after_new_container"):
        assert out[when] is not None and out[when]["wal_status"] == "lost", (when, out[when])
    assert not out["decode_after_new_container"]["ok"], "an invalidated slot is decodable again"


# ---------------------------------------------------------------------------
# C3
# ---------------------------------------------------------------------------


def test_c2_walproposer_slot_kept(env_a: Env, rec):
    """max_slot_wal_keep_size must not bound walproposer's own slot. When the
    safekeepers fall further behind than that (here: cut off the network while
    non-transactional WAL is written; in production: a large transaction or a
    bulk load while they are slow or unreachable), the compute keeps the WAL
    they have not received, past the limit, and never invalidates
    wal_proposer_slot. Once they are back they catch up and a commit
    completes.

    Without that (1.0.0), the checkpoint invalidated the slot (wal_removed)
    and removed that WAL: the safekeepers could never catch up and every later
    commit on the compute waited forever."""
    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    c = env_a.compute(
        "wpslot", t, tl, settings={"max_slot_wal_keep_size": "32MB", "max_wal_size": "64MB"}
    ).start()
    c.sql("create table t(id int)")
    out: dict[str, Any] = {"slot_before": slot(c, "wal_proposer_slot")}
    sks = [f"{env_a.project}-safekeeper{i}-1" for i in (1, 2, 3)]
    for sk in sks:
        docker("network", "disconnect", env_a.network, sk)
    try:
        for _ in range(4):
            gen_wal(c, 16)
            c.sql("checkpoint")
        out["compute_flush_lsn"] = c.sql("select pg_current_wal_flush_lsn()::text")[0][0]
        out["slot_after_wal"] = slot(c, "wal_proposer_slot")
        # the price of the fix: pg_wal holds more than max_slot_wal_keep_size
        # while a majority of safekeepers is behind
        out["pg_wal_mib_while_behind"] = int(
            c.sql("select coalesce(sum(size), 0) / 1048576 from pg_ls_waldir()")[0][0]
        )
    finally:
        for i, sk in enumerate(sks, 1):
            docker(
                "network", "connect", "--alias", f"safekeeper{i}", env_a.network, sk, check=False
            )
        # they listen on the address they resolved at start, which changed
        docker("restart", *sks)

    # a commit after the safekeepers are back
    try:
        conn = c.connect()
    except psycopg2.OperationalError as e:
        # Postgres is gone: say why in the failure itself (CI logs are not
        # readable without credentials)
        log = c.logs().splitlines()
        out["compute_running"] = c.is_running()
        out["compute_log_tail"] = log[-40:]
        c.save_logs()
        rec["results"] = out
        why = [
            line[:300]
            for line in log
            if any(w in line for w in ("PANIC", "FATAL", "terminated by signal", "exited with"))
        ]
        raise AssertionError(
            f"compute not reachable ({e}); running: {out['compute_running']}; {why[-12:]}"
        ) from None
    result: dict[str, Any] = {}

    def insert():
        t0 = time.time()
        try:
            with conn.cursor() as cur:
                cur.execute("insert into t values (1)")
            result["outcome"] = "success"
        except Exception as e:  # noqa: BLE001
            result["outcome"] = f"error: {e}"
        result["seconds"] = round(time.time() - t0, 2)

    th = threading.Thread(target=insert)
    th.start()
    th.join(120)
    out["commit_outcome"] = result.get("outcome")
    out["commit_seconds"] = result.get("seconds")
    out["safekeepers_after_commit"] = [
        {k: s.get(k) for k in ("sk_id", "flush_lsn", "commit_lsn")}
        for s in env_a.sk_statuses(t, tl)
    ]
    out["committed_lsn_after_commit"] = committed_lsn(env_a, t, tl)
    out["walproposer_log"] = [
        line[:300]
        for line in c.logs().splitlines()
        if "wal_proposer_slot" in line or "has been removed" in line or "PANIC" in line
    ][:6]
    if th.is_alive():
        c.kill("KILL")
        th.join(10)
    else:
        c.sql("checkpoint")
        out["slot_after_catch_up"] = slot(c, "wal_proposer_slot")
        out["pg_wal_mib_after_catch_up"] = int(
            c.sql("select coalesce(sum(size), 0) / 1048576 from pg_ls_waldir()")[0][0]
        )
    rec["results"] = out

    assert out["slot_before"]["wal_status"] == "reserved", out["slot_before"]
    assert out["slot_after_wal"] is not None
    assert out["slot_after_wal"]["wal_status"] != "lost", out["slot_after_wal"]
    assert out["slot_after_wal"]["invalidation_reason"] is None, out["slot_after_wal"]
    assert out["commit_outcome"] == "success", out
    assert lsn_to_int(out["committed_lsn_after_commit"]) >= lsn_to_int(out["compute_flush_lsn"])
    assert out["slot_after_catch_up"]["wal_status"] != "lost", out["slot_after_catch_up"]


def test_c3_slot_survives_restart_and_move(env_a: Env, rec):
    """For each way of stopping the compute: consume everything (the slot's
    confirmed_flush_lsn moves to the end), insert one marker row, stop, start
    a compute again, and look at what the slot would deliver next.
    Kept position: only the marker. Position lost: rows already consumed
    come back (duplicates for the consumer)."""
    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    c = env_a.compute("c3", t, tl).start()
    out: dict[str, Any] = {}
    c.sql("create table c3t(id int primary key)")
    c.sql("select pg_create_logical_replication_slot('c3_slot', 'test_decoding')")
    out["slot_created"] = slot(c, "c3_slot")
    next_id = [1]

    def rows(n: int) -> list[int]:
        ids = list(range(next_id[0], next_id[0] + n))
        next_id[0] += n
        c.sql("insert into c3t select unnest(%s::int[])", (ids,))
        return ids

    def scenario(label: str, stop, before_stop=None):
        ids = rows(100)
        consumed = inserted_ids(changes(c, "c3_slot", consume=True), "c3t")
        assert ids[-1] in consumed
        if before_stop:
            before_stop()
        marker = rows(1)[0]
        s_before = slot(c, "c3_slot")
        t0 = time.time()
        stop_res = stop()
        s_after = slot(c, "c3_slot")
        pending = inserted_ids(changes(c, "c3_slot"), "c3t") if s_after else None
        out[label] = {
            "stop_result": stop_res,
            "stop_and_start_s": round(time.time() - t0, 2),
            "slot_before_stop": s_before,
            "slot_after_start": s_after,
            "marker": marker,
            "pending_after_start": [min(pending), max(pending), len(pending)]
            if pending
            else pending,
            "position_kept": pending == [marker],
            "redelivered_rows": (len(pending) - 1) if pending else None,
        }
        # reset the baseline for the next scenario
        changes(c, "c3_slot", consume=True)
        c.sql("checkpoint")

    def docker_restart():
        return {"seconds": round(c.docker_restart(), 2)}

    def terminate_new_container():
        r = c.graceful_stop()
        c.start()
        return r

    def kill_new_container():
        c.stop()
        c.start()

    # 0) a slot whose restart_lsn has not moved since its creation: consuming
    #    only moves confirmed_flush_lsn, which Postgres writes out at the next
    #    checkpoint (or when restart_lsn / catalog_xmin move), not right away
    c.sql("select pg_create_logical_replication_slot('c3_fresh', 'test_decoding')")
    rows(100)
    consumed = inserted_ids(changes(c, "c3_fresh", consume=True), "c3t")
    fresh_before = slot(c, "c3_fresh")
    kill_new_container()
    fresh_after = slot(c, "c3_fresh")
    pend = inserted_ids(changes(c, "c3_fresh"), "c3t")
    out["fresh_slot_consume_then_SIGKILL"] = {
        "consumed": len(consumed),
        "slot_before": fresh_before,
        "slot_after": fresh_after,
        "redelivered_rows": len(pend),
        "position_kept": len(pend) == 0,
    }
    c.sql("select pg_drop_replication_slot('c3_fresh')")
    changes(c, "c3_slot", consume=True)
    c.sql("checkpoint")

    scenario("docker_restart_SIGTERM", docker_restart)
    scenario("terminate_then_new_container", terminate_new_container)
    scenario("SIGKILL_then_new_container", kill_new_container)
    scenario(
        "checkpoint_then_SIGKILL_new_container",
        kill_new_container,
        before_stop=lambda: c.sql("checkpoint"),
    )
    rec["results"] = out
    for k in (
        "docker_restart_SIGTERM",
        "terminate_then_new_container",
        "SIGKILL_then_new_container",
        "checkpoint_then_SIGKILL_new_container",
    ):
        assert out[k]["slot_after_start"] is not None, f"slot lost: {k}"


# ---------------------------------------------------------------------------
# C4
# ---------------------------------------------------------------------------


class Consumer:
    """Streams a logical slot over the replication protocol (like a CDC
    connector). `lag` > 0: confirm only what was received `lag` seconds ago."""

    def __init__(self, c, slot_name: str, confirm: bool = True):
        self.c = c
        self.slot = slot_name
        self.confirm = confirm
        self.received = 0
        self.error: str | None = None
        self._last: Any = None
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        import psycopg2.extras

        try:
            conn = psycopg2.connect(
                self.c.connstr(), connection_factory=psycopg2.extras.LogicalReplicationConnection
            )
            cur = conn.cursor()
            cur.start_replication(slot_name=self.slot, decode=True)
            while not self._stop.is_set():
                msg = cur.read_message()
                if msg is None:
                    time.sleep(0.05)
                    if self.confirm and self.received:
                        cur.send_feedback(flush_lsn=self._last, reply=True)
                    continue
                self.received += 1
                self._last = msg.data_start
                if self.confirm:
                    cur.send_feedback(flush_lsn=msg.data_start)
            conn.close()
        except Exception as e:  # noqa: BLE001
            self.error = str(e).strip()[:300]

    def start(self):
        self._t.start()
        return self

    def stop(self):
        self._stop.set()
        self._t.join(10)


def snap_files(c) -> int:
    return int(c.sql("select count(*) from pg_ls_logicalsnapdir()")[0][0])


def monitor_log(c) -> list[str]:
    return [ln[:250] for ln in c.logs().splitlines() if "ls_monitor" in ln][-10:]


def run_monitor_case(
    env: Env, name: str, settings: dict[str, Any], wait_s: float = 25
) -> dict[str, Any]:
    t = env.new_tenant()
    tl = env.new_timeline(t)
    c = env.compute(name, t, tl, settings=settings).start()
    c.sql("create table m(id serial, v text)")
    c.sql("select pg_create_logical_replication_slot('inactive_slot', 'test_decoding')")
    c.sql("select pg_create_logical_replication_slot('active_slot', 'test_decoding')")
    c.sql("select pg_create_logical_replication_slot('lagging_slot', 'test_decoding')")
    active = Consumer(c, "active_slot").start()
    lagging = Consumer(c, "lagging_slot", confirm=False).start()
    # produce snapshot files: each xl_running_xacts decoded by a walsender is
    # serialized to pg_logical/snapshots
    w = Writer(c, sleep=0.01).setup().start()
    t_end = time.time() + wait_s
    snaps = []
    while time.time() < t_end:
        c.sql("select pg_log_standby_snapshot()")
        snaps.append(snap_files(c))
        time.sleep(1)
    time.sleep(12)  # monitor period is 10 s
    w.stop()
    res = {
        "settings": c.sql(
            "select name, setting, unit from pg_settings where name like 'neon.logical_replication_max%' order by 1"
        ),
        "snap_files_max_seen": max(snaps),
        "snap_dir_kib": c.sql("select coalesce(sum(size), 0) / 1024 from pg_ls_logicalsnapdir()")[
            0
        ][0],
        "slots_left": [s["slot_name"] for s in slots(c)],
        "active_consumer_error": active.error,
        "lagging_consumer_error": lagging.error,
        "writer": w.stats(),
        "monitor_log": monitor_log(c),
        "compute_running": c.is_running(),
    }
    active.stop()
    lagging.stop()
    c.stop()
    return res


def test_c4_logical_replication_monitor(env_a: Env, rec):
    out = {
        # defaults (10000 files, 8000 kB)
        "defaults": run_monitor_case(env_a, "c4def", {}),
        # small file limit: which slots are dropped, active ones included?
        "max_snap_files_3": run_monitor_case(
            env_a, "c4files", {"neon.logical_replication_max_snap_files": "3"}
        ),
        # tiny size limit, file limit disabled: does the size limit fire?
        "max_size_1kB_files_off": run_monitor_case(
            env_a,
            "c4size",
            {
                "neon.logical_replication_max_snap_files": "-1",
                "neon.logical_replication_max_logicalsnapdir_size": "1",
            },
        ),
        # tiny size limit, file limit high
        "max_size_1kB_files_10000": run_monitor_case(
            env_a, "c4size2", {"neon.logical_replication_max_logicalsnapdir_size": "1"}
        ),
        # both off
        "both_off": run_monitor_case(
            env_a,
            "c4off",
            {
                "neon.logical_replication_max_snap_files": "-1",
                "neon.logical_replication_max_logicalsnapdir_size": "-1",
            },
        ),
    }
    rec["results"] = out
    assert {"inactive_slot", "active_slot", "lagging_slot"} <= set(out["defaults"]["slots_left"])


def test_c4_monitor_zero_files(env_a: Env, rec):
    """neon.logical_replication_max_snap_files = 0 reads index -1."""
    rec["results"] = run_monitor_case(
        env_a, "c4zero", {"neon.logical_replication_max_snap_files": "0"}
    )


# ---------------------------------------------------------------------------
# C5
# ---------------------------------------------------------------------------


def test_c5_drop_subscriptions_before_start(env: Env, rec):
    # remote publisher (a different tenant), like the source of a CDC pipeline
    tx = env.new_tenant()
    pub = env.compute("publisher", tx, env.new_timeline(tx)).start()
    pub.sql("create table src(id int primary key)")
    pub.sql("create publication pub for table src")

    t = env.new_tenant()
    P = env.new_timeline(t)
    pc = env.compute("c5parent", t, P).start()
    pc.sql("create database appdb")
    conninfo = "host=publisher port=55433 user=cloud_admin password=cloud_admin dbname=postgres"
    for db, sub in (("appdb", "sub_app"), ("postgres", "sub_pg")):
        pc.sql("create table src(id int primary key)", dbname=db)
        pc.sql(
            f"create subscription {sub} connection '{conninfo}' publication pub with (copy_data = false)",
            dbname=db,
        )
    pub.sql("insert into src select generate_series(1, 10)")
    wait_until(
        lambda: pc.sql("select count(*) from src", dbname="appdb")[0][0] == 10
        and pc.sql("select count(*) from src")[0][0] == 10,
        what="parent subscriptions to receive",
    )
    # Apply workers commit asynchronously (synchronous_commit = off by default
    # for subscriptions): rows can be visible before their commit is flushed.
    # The insert LSN covers them; the pageserver waits until it has them.
    L = pc.sql("select pg_current_wal_insert_lsn()::text")[0][0]
    env.attached_pageserver(t).wait_ingested(t, P, L)

    def pub_slots():
        return pub.sql(
            "select slot_name, active, active_pid, confirmed_flush_lsn::text from pg_replication_slots order by 1"
        )

    def subs(c):
        out = {}
        for db in ("appdb", "postgres"):
            out[db] = c.sql(
                "select subname, subenabled, subslotname from pg_subscription where subdbid = "
                "(select oid from pg_database where datname = current_database())",
                dbname=db,
            )
        return out

    out: dict[str, Any] = {"publisher_slots_before": pub_slots()}
    cases = {
        "databases_empty": [],
        "databases_appdb": [{"name": "appdb", "owner": "cloud_admin", "options": None}],
    }
    for label, dbs in cases.items():
        B = env.new_timeline(t, P, L)
        bc = env.compute(
            f"c5{label.split('_')[1]}", t, B, spec_extra={"drop_subscriptions_before_start": True}
        )
        spec_cluster_dbs = dbs
        orig_spec = bc.spec

        def spec_with_dbs(orig=orig_spec, d=spec_cluster_dbs):
            s = orig()
            s["cluster"]["databases"] = d
            return s

        bc.spec = spec_with_dbs  # type: ignore[method-assign]
        bc.start()
        res = {
            "branch_subscriptions": subs(bc),
            "disable_subscribers_setting": bc.sql(
                "show neon.disable_logical_replication_subscribers"
            )[0][0],
            "drop_subscriptions_done": bc.sql(
                "select timeline_id from neon.drop_subscriptions_done", dbname="postgres"
            )
            if bc.sql("select to_regclass('neon.drop_subscriptions_done') is not null")[0][0]
            else None,
            "publisher_slots": pub_slots(),
        }
        # the control plane turns the flag off again (as it must, or the
        # branch's own future subscriptions never run)
        spec = bc.spec()
        spec["drop_subscriptions_before_start"] = False
        bc.configure(spec)
        time.sleep(6)
        pub.sql(
            "insert into src select generate_series((select max(id) from src) + 1, (select max(id) from src) + 5)"
        )
        time.sleep(4)
        res["after_flag_off"] = {
            "disable_subscribers_setting": bc.sql(
                "show neon.disable_logical_replication_subscribers"
            )[0][0],
            "branch_subscriptions": subs(bc),
            "branch_rows": {
                db: bc.sql("select count(*) from src", dbname=db)[0][0]
                for db in ("appdb", "postgres")
            },
            "parent_rows": {
                db: pc.sql("select count(*) from src", dbname=db)[0][0]
                for db in ("appdb", "postgres")
            },
            "publisher_slots": pub_slots(),
            "branch_worker_errors": [
                ln[:250]
                for ln in bc.logs().splitlines()
                if "replication slot" in ln or "apply worker" in ln
            ][-4:],
        }
        if label == "databases_appdb":
            # The branch still has an enabled subscription on the parent's
            # slot sub_pg (database postgres is never cleaned). While the
            # parent's subscriber is down, the branch's worker takes the slot.
            pc.stop()
            n_pub = pub.sql("select max(id) from src")[0][0]
            time.sleep(12)
            pub.sql(f"insert into src select generate_series({n_pub + 1}, {n_pub + 50})")
            time.sleep(8)
            res["takeover_while_parent_down"] = {
                "publisher_slots": pub_slots(),
                "branch_rows_postgres": bc.sql("select count(*) from src")[0][0],
                "publisher_rows": pub.sql("select count(*) from src")[0][0],
            }
            bc.stop()
            pc.start()
            time.sleep(10)
            res["parent_after_restart"] = {
                "parent_rows": {
                    db: pc.sql("select count(*) from src", dbname=db)[0][0]
                    for db in ("appdb", "postgres")
                },
                "publisher_rows": pub.sql("select count(*) from src")[0][0],
                "publisher_slots": pub_slots(),
            }
        out[label] = res
        bc.stop()
    out["publisher_slots_end"] = pub_slots()
    out["parent_rows_end"] = {
        db: pc.sql("select count(*) from src", dbname=db)[0][0] for db in ("appdb", "postgres")
    }
    out["publisher_rows_end"] = pub.sql("select count(*) from src")[0][0]
    rec["results"] = out
    names = [r[0] for r in out["publisher_slots_end"]]
    assert "sub_app" in names and "sub_pg" in names, "a parent slot on the publisher was dropped"
    # Inherited subscriptions are dropped in every database, whether or not
    # the spec lists it, and the parent loses nothing.
    for label in cases:
        assert out[label]["branch_subscriptions"] == {"appdb": [], "postgres": []}, (
            label,
            out[label]["branch_subscriptions"],
        )
    assert out["parent_rows_end"] == {
        "appdb": out["publisher_rows_end"],
        "postgres": out["publisher_rows_end"],
    }, (out["parent_rows_end"], out["publisher_rows_end"])


# ---------------------------------------------------------------------------
# C6
# ---------------------------------------------------------------------------


def test_c6_create_slot_under_load(env_a: Env, rec):
    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    c = env_a.compute("c6", t, tl).start()
    w = Writer(c).setup().start()
    time.sleep(3)
    out: dict[str, Any] = {}

    def create(name: str, timeout: str | None = None) -> dict[str, Any]:
        conn = c.connect()
        cur = conn.cursor()
        if timeout:
            cur.execute(f"set statement_timeout = '{timeout}'")
        t0 = time.time()
        try:
            cur.execute(
                "select lsn::text from pg_create_logical_replication_slot(%s, 'pgoutput')", (name,)
            )
            row = cur.fetchone()
            assert row is not None
            r = {"ok": True, "lsn": row[0]}
        except psycopg2.Error as e:
            r = {"ok": False, "error": str(e).strip()[:200]}
        r["seconds"] = round(time.time() - t0, 3)
        r["t0"], r["t1"] = t0, time.time()
        conn.close()
        return r

    # 1) plain, under write load
    r = create("s_load")
    out["under_load"] = {k: v for k, v in r.items() if k not in ("t0", "t1")}
    out["writer_during_create"] = w.stats(r["t0"] - 0.2, r["t1"] + 0.5)

    # 2) behind a long open transaction holding an xid
    long_conn = c.connect(autocommit=False)
    long_conn.cursor().execute("insert into writer_log(seq, pad) values (-1, 'long')")
    time.sleep(0.5)
    r = create("s_long", timeout="5s")
    out["behind_long_tx_statement_timeout_5s"] = {
        k: v for k, v in r.items() if k not in ("t0", "t1")
    }
    out["writer_during_blocked_create"] = w.stats(r["t0"], r["t1"])
    out["slot_left_after_timeout"] = slot(c, "s_long")

    # 3) same, interrupted with pg_cancel_backend from another session
    res: dict[str, Any] = {}

    def bg():
        res.update(create("s_cancel"))

    th = threading.Thread(target=bg)
    th.start()
    time.sleep(2)
    pid = c.sql(
        "select pid, wait_event_type, wait_event from pg_stat_activity where query like '%pg_create_logical_replication_slot%' and pid <> pg_backend_pid()"
    )
    out["blocked_backend_wait"] = pid
    if pid:
        c.sql("select pg_cancel_backend(%s)", (pid[0][0],))
    th.join(30)
    out["behind_long_tx_cancelled"] = {k: v for k, v in res.items() if k not in ("t0", "t1")}
    out["slot_left_after_cancel"] = slot(c, "s_cancel")

    # 4) the creation completes once the long transaction ends
    res2: dict[str, Any] = {}
    th = threading.Thread(target=lambda: res2.update(create("s_after")))
    th.start()
    time.sleep(2)
    t_commit = time.time()
    long_conn.commit()
    long_conn.close()
    th.join(30)
    out["completes_after_long_tx_commit"] = {
        "ok": res2.get("ok"),
        "seconds_total": res2.get("seconds"),
        "seconds_after_commit": round(res2["t1"] - t_commit, 3) if "t1" in res2 else None,
    }
    w.stop()
    out["writer_whole_test"] = w.stats()
    rec["results"] = out
    assert out["under_load"]["ok"]
    assert out["writer_whole_test"]["errors"] == 0
    assert out["writer_whole_test"]["max_ms"] < 1000


if __name__ == "__main__":
    pytest.main([__file__])
