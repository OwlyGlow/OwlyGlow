"""
F. Topology, storage controller notifications, sharding, /configure.

F1: detect the topology through the APIs (topology a and b).
F2: with a storage controller: the notify-attach and notify-safekeepers
    requests (payload, retries, what a failing answer does), what the compute
    gets through compute_ctl /configure, and whether it restarts.
F3: sharding: pageserver_connstring per shard, and a shard move / split.
F4: /configure: what applies without a restart; suspend_timeout_seconds.

Topology b: contract_tests/docker-compose.storcon.yml. The tests play the
control plane: a HookReceiver on the host receives the storage controller's
notifications and forwards the change to the compute with POST /configure.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest
from harness import (
    PG_VERSION,
    Env,
    HookReceiver,
    HttpError,
    Writer,
    register_safekeepers,
    wait_until,
)


def try_get(api, path):
    try:
        return {"status": 200, "body": api.get(path, timeout=5)}
    except HttpError as e:
        return {"status": e.status, "body": str(e)[:300]}
    except Exception as e:  # noqa: BLE001
        return {"status": None, "error": type(e).__name__ + ": " + str(e)[:200]}


# ---------------------------------------------------------------------------
# F1
# ---------------------------------------------------------------------------


def test_f1_topology_detection_a(env_a: Env, rec):
    t = env_a.new_tenant()
    ps = env_a.pageserver
    rec["results"] = {
        "storage_controller_status (127.0.0.1:11234 is topology b's; none in topology a)": "n/a",
        "pageserver GET /v1/status": try_get(ps, "/v1/status"),
        "pageserver GET /v1/tenant": try_get(ps, "/v1/tenant"),
        "pageserver GET /v1/tenant/{t}": try_get(ps, f"/v1/tenant/{t}"),
        "pageserver GET /v1/tenant/{t}/location_config": try_get(
            ps, f"/v1/tenant/{t}/location_config"
        ),
        "pageserver GET /v1/location_config": try_get(ps, "/v1/location_config"),
        "pageserver GET /v1/utilization": try_get(ps, "/v1/utilization"),
        # what a client sees when it asks a pageserver for a storage
        # controller route
        "pageserver GET /control/v1/node": try_get(ps, "/control/v1/node"),
    }


def test_f1_topology_detection_b(env_b: Env, rec):
    sc = env_b.sc
    register_safekeepers(env_b)
    t = uuid.uuid4().hex
    sc.post(
        "/v1/tenant",
        json={"new_tenant_id": t, "shard_parameters": {"count": 2, "stripe_size": 2048}},
    )
    rec["results"] = {
        "storcon GET /status": try_get(sc, "/status"),
        "storcon GET /ready": try_get(sc, "/ready"),
        "storcon GET /control/v1/node": try_get(sc, "/control/v1/node"),
        "storcon GET /control/v1/safekeeper": try_get(sc, "/control/v1/safekeeper"),
        "storcon GET /control/v1/tenant/{t}": try_get(sc, f"/control/v1/tenant/{t}"),
        "storcon GET /debug/v1/tenant/{t}/locate": try_get(sc, f"/debug/v1/tenant/{t}/locate"),
        "pageserver1 GET /v1/status": try_get(env_b.pageservers[1][0], "/v1/status"),
        "pageserver1 GET /v1/location_config": try_get(
            env_b.pageservers[1][0], "/v1/location_config"
        ),
    }


# ---------------------------------------------------------------------------
# F2 / F3 helpers
# ---------------------------------------------------------------------------


class MiniControlPlane:
    """Keeps the compute's spec in line with the storage controller's
    notifications, as a control plane would."""

    def __init__(self, env: Env, hooks: HookReceiver):
        self.env = env
        self.hooks = hooks
        self.computes: dict[str, list[Any]] = {}  # tenant -> computes
        self.configure_calls: list[dict[str, Any]] = []
        hooks.on_request = self.on_hook

    def on_hook(self, req: dict[str, Any]) -> None:
        body = req["body"] or {}
        t = str(body.get("tenant_id"))
        for c in self.computes.get(t, []):
            spec = c.spec()
            if req["path"].endswith("/notify-attach"):
                shards = sorted(body["shards"], key=lambda s: s["shard_number"])
                spec["pageserver_connstring"] = ",".join(
                    f"postgresql://no_user@{self.env.pageservers[s['node_id']][1]}" for s in shards
                )
                if body.get("stripe_size") is not None and len(shards) > 1:
                    spec["shard_stripe_size"] = body["stripe_size"]
            elif req["path"].endswith("/notify-safekeepers"):
                if body.get("timeline_id") != c.timeline_id:
                    continue
                spec["safekeeper_connstrings"] = [sk_connstr(s) for s in body["safekeepers"]]
                spec["safekeepers_generation"] = body["generation"]
            c.spec_extra.update(
                {
                    k: spec[k]
                    for k in (
                        "pageserver_connstring",
                        "shard_stripe_size",
                        "safekeeper_connstrings",
                        "safekeepers_generation",
                    )
                    if k in spec
                }
            )
            t0 = time.time()
            try:
                c.configure(spec)
                err = None
            except Exception as e:  # noqa: BLE001
                err = str(e)[:300]
            self.configure_calls.append(
                {
                    "hook": req["path"],
                    "t": t0,
                    "configure_s": round(time.time() - t0, 3),
                    "error": err,
                    "pageserver_connstring": spec.get("pageserver_connstring"),
                    "shard_stripe_size": spec.get("shard_stripe_size"),
                    "safekeeper_connstrings": spec.get("safekeeper_connstrings"),
                    "safekeepers_generation": spec.get("safekeepers_generation"),
                }
            )


def sk_connstr(s: dict[str, Any]) -> str:
    h = s["hostname"]
    return h if ":" in h else f"{h}:5454"


def create_timeline_b(env: Env, t: str) -> tuple[str, dict[str, Any]]:
    tl = uuid.uuid4().hex
    deadline = time.time() + 120
    while True:
        try:
            res = env.sc.post(
                f"/v1/tenant/{t}/timeline", json={"new_timeline_id": tl, "pg_version": PG_VERSION}
            )
            return tl, res
        except HttpError as e:
            if e.status != 503 or time.time() > deadline:
                raise
            time.sleep(1)


def compute_b(env: Env, name: str, t: str, tl: str, tl_res: dict[str, Any], **kw):
    extra = dict(kw.pop("spec_extra", {}))
    sks = tl_res.get("safekeepers")
    if sks:
        extra["safekeeper_connstrings"] = [sk_connstr(s) for s in sks["safekeepers"]]
        extra["safekeepers_generation"] = sks["generation"]
    desc = env.sc.get(f"/control/v1/tenant/{t}")
    if len(desc["shards"]) > 1:
        extra["shard_stripe_size"] = desc["stripe_size"]
    return env.compute(name, t, tl, spec_extra=extra, **kw)


def migrate(sc, t: str, tenant_shard_id: str, node_id: int, prewarm: bool = False, **kw):
    """Move a shard. The optimiser would move it back to the better-scoring
    node: pin the tenant's scheduling policy first."""
    sc.put(f"/control/v1/tenant/{t}/policy", json={"scheduling": "Essential"})
    return sc.put(
        f"/control/v1/tenant/{tenant_shard_id}/migrate",
        json={
            "node_id": node_id,
            "migration_config": {"override_scheduler": True, "prewarm": prewarm},
        },
        **kw,
    )


def postmaster_start(c) -> str:
    return str(c.sql("select pg_postmaster_start_time()::text")[0][0])


@pytest.fixture
def hooks():
    h = HookReceiver().start()
    yield h
    h.stop()


# ---------------------------------------------------------------------------
# F2: notify-attach on a live migration, and its failure modes
# ---------------------------------------------------------------------------


def test_f2_notify_attach_live_migration(env_b: Env, hooks: HookReceiver, rec):
    sc = env_b.sc
    register_safekeepers(env_b)
    cp = MiniControlPlane(env_b, hooks)
    t = uuid.uuid4().hex
    sc.post("/v1/tenant", json={"new_tenant_id": t})
    tl, tl_res = create_timeline_b(env_b, t)
    out: dict[str, Any] = {"timeline_create_response_safekeepers": tl_res.get("safekeepers")}
    c = compute_b(env_b, "f2", t, tl, tl_res).start()
    cp.computes[t] = [c]
    out["notifications_at_creation"] = [dict(r) for r in hooks.requests]
    c.sql("create table r(id int)")
    c.sql("insert into r select generate_series(1, 100000)")
    w = Writer(c).setup().start()
    reader_errors: list[str] = []
    stop = [False]

    def reader():
        while not stop[0]:
            try:
                # a sequential scan: pages come from the pageserver
                c.sql("select count(*) from r")
            except Exception as e:  # noqa: BLE001
                reader_errors.append(str(e)[:200])
            time.sleep(0.2)

    import threading

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    time.sleep(3)
    pm_before = postmaster_start(c)
    desc = sc.get(f"/control/v1/tenant/{t}")
    shard = desc["shards"][0]
    src = shard["node_attached"]
    dst = 2 if src == 1 else 1
    n0 = len(hooks.requests)
    t0 = time.time()
    out["migrate_response"] = migrate(sc, t, shard["tenant_shard_id"], dst, timeout=300)
    t1 = time.time()
    wait_until(
        lambda: len(hooks.of("/notify-attach")) > 0 and cp.configure_calls,
        timeout=120,
        what="notify-attach",
    )
    wait_until(
        lambda: sc.get(f"/control/v1/tenant/{t}")["shards"][0]["node_attached"] == dst,
        timeout=120,
        what="attached to the destination",
    )
    time.sleep(5)
    stop[0] = True
    th.join(5)
    w.stop()
    out["migrate_s"] = round(t1 - t0, 3)
    out["notifications_during_migration"] = [dict(r) for r in hooks.requests[n0:]]
    out["configure_calls"] = cp.configure_calls
    out["writer_during_migration"] = w.stats(t0 - 0.5, time.time())
    out["writer_baseline"] = w.stats(t0 - 3, t0 - 0.5)
    out["reader_errors"] = reader_errors[:5]
    out["postmaster_restarted"] = postmaster_start(c) != pm_before
    out["compute_status"] = c.status()["status"]
    out["compute_pageserver_connstring_now"] = c.sql("show neon.pageserver_connstring")[0][0]
    out["compute_log_pageserver"] = [
        ln[:250]
        for ln in c.logs().splitlines()
        if "pageserver_connstring" in ln or "libpagestore" in ln
    ][-6:]
    rec["results"] = out
    assert out["writer_during_migration"]["errors"] == 0


def test_f2_notify_attach_failures(env_b: Env, hooks: HookReceiver, rec):
    """What the storage controller does when the control plane answers with an
    error: 500 (retried), 423 (accepted, not applied), 400 (fatal)."""
    sc = env_b.sc
    register_safekeepers(env_b)
    out: dict[str, Any] = {}
    for code in (500, 423, 400):
        t = uuid.uuid4().hex
        sc.post("/v1/tenant", json={"new_tenant_id": t})
        create_timeline_b(env_b, t)
        time.sleep(2)
        shard = sc.get(f"/control/v1/tenant/{t}")["shards"][0]
        dst = 2 if shard["node_attached"] == 1 else 1
        hooks.responses = [code] * 30
        n0 = len(hooks.requests)
        t0 = time.time()
        try:
            res = migrate(sc, t, shard["tenant_shard_id"], dst, timeout=300)
            err = None
        except HttpError as e:
            res, err = None, f"{e.status}: {str(e)[:200]}"
        time.sleep(25)
        calls = [r for r in hooks.requests[n0:] if r["body"] and r["body"].get("tenant_id") == t]
        hooks.responses = []
        desc = sc.get(f"/control/v1/tenant/{t}")
        out[f"answer_{code}"] = {
            "migrate_response": res,
            "migrate_error": err,
            "migrate_call_s": round(time.time() - t0, 1),
            "notify_calls_in_25s": len(calls),
            "call_offsets_s": [round(r["t"] - t0, 2) for r in calls][:15],
            "attached_after": desc["shards"][0]["node_attached"],
            "shard_state": {
                k: desc["shards"][0].get(k)
                for k in ("is_pending_compute_notification", "is_reconciling", "is_splitting")
            },
        }
        # after the hook works again: does the storage controller resend?
        n1 = len(hooks.requests)
        time.sleep(20)
        out[f"answer_{code}"]["resent_after_recovery_in_20s"] = len(
            [r for r in hooks.requests[n1:] if r["body"] and r["body"].get("tenant_id") == t]
        )
        out[f"answer_{code}"]["pending_after_recovery"] = sc.get(f"/control/v1/tenant/{t}")[
            "shards"
        ][0].get("is_pending_compute_notification")
    rec["results"] = out


# ---------------------------------------------------------------------------
# F2: notify-safekeepers on a safekeeper migration
# ---------------------------------------------------------------------------


def test_f2_notify_safekeepers(env_b: Env, hooks: HookReceiver, rec):
    sc = env_b.sc
    register_safekeepers(env_b)
    cp = MiniControlPlane(env_b, hooks)
    t = uuid.uuid4().hex
    sc.post("/v1/tenant", json={"new_tenant_id": t})
    tl, tl_res = create_timeline_b(env_b, t)
    out: dict[str, Any] = {"timeline_create_response_safekeepers": tl_res.get("safekeepers")}
    c = compute_b(env_b, "f2sk", t, tl, tl_res).start()
    cp.computes[t] = [c]
    out["neon_safekeepers_before"] = c.sql("show neon.safekeepers")[0][0]
    w = Writer(c).setup().start()
    time.sleep(3)
    pm_before = postmaster_start(c)
    current = [s["id"] for s in tl_res["safekeepers"]["safekeepers"]]
    spare = [sk.id for sk in env_b.safekeepers if sk.id not in current][0]
    new_set = current[:2] + [spare]
    n0 = len(hooks.requests)
    t0 = time.time()
    try:
        out["migrate_response"] = sc.post(
            f"/v1/tenant/{t}/timeline/{tl}/safekeeper_migrate",
            json={"new_sk_set": new_set},
            timeout=300,
        )
    except HttpError as e:
        out["migrate_error"] = f"{e.status}: {str(e)[:400]}"
    t1 = time.time()
    time.sleep(6)
    w.stop()
    out["new_sk_set"] = new_set
    out["migrate_s"] = round(t1 - t0, 3)
    out["notifications"] = [dict(r) for r in hooks.requests[n0:]]
    out["configure_calls"] = cp.configure_calls
    out["neon_safekeepers_after"] = c.sql("show neon.safekeepers")[0][0]
    out["writer_during"] = w.stats(t0 - 0.5, time.time())
    out["writer_baseline"] = w.stats(t0 - 3, t0 - 0.5)
    out["postmaster_restarted"] = postmaster_start(c) != pm_before
    out["walproposer_log"] = [
        ln[:250] for ln in c.logs().splitlines() if "restarting walproposer" in ln or "FATAL" in ln
    ][-5:]
    out["timeline_on_storcon"] = try_get(sc, f"/control/v1/tenant/{t}/timeline/{tl}")
    rec["results"] = out


# ---------------------------------------------------------------------------
# F3: sharding
# ---------------------------------------------------------------------------


def test_f3_sharded_tenant(env_b: Env, hooks: HookReceiver, rec):
    sc = env_b.sc
    register_safekeepers(env_b)
    cp = MiniControlPlane(env_b, hooks)
    t = uuid.uuid4().hex
    sc.post(
        "/v1/tenant",
        json={"new_tenant_id": t, "shard_parameters": {"count": 2, "stripe_size": 2048}},
    )
    tl, tl_res = create_timeline_b(env_b, t)
    out: dict[str, Any] = {"describe": sc.get(f"/control/v1/tenant/{t}")}
    out["notify_attach_at_creation"] = [
        r["body"] for r in hooks.of("/notify-attach") if r["body"]["tenant_id"] == t
    ]
    c = compute_b(env_b, "f3", t, tl, tl_res).start()
    cp.computes[t] = [c]
    out["compute_settings"] = c.sql(
        "select name, setting from pg_settings where name in ('neon.pageserver_connstring', 'neon.stripe_size', 'neon.safekeepers')"
    )
    c.sql("create table s(id int, pad text)")
    c.sql("insert into s select g, repeat('x', 200) from generate_series(1, 50000) g")
    w = Writer(c).setup().start()
    time.sleep(3)
    pm = postmaster_start(c)
    # move shard 1 to the other pageserver
    shard1 = [s for s in out["describe"]["shards"] if s["tenant_shard_id"].endswith("0102")][0]
    dst = 2 if shard1["node_attached"] == 1 else 1
    n0 = len(hooks.requests)
    t0 = time.time()
    migrate(sc, t, shard1["tenant_shard_id"], dst, timeout=300)
    wait_until(
        lambda: len(cp.configure_calls) > 0, timeout=120, what="configure after the shard move"
    )
    time.sleep(5)
    out["move"] = {
        "notifications": [r["body"] for r in hooks.requests[n0:]],
        "configure_calls": list(cp.configure_calls),
        "writer": w.stats(t0 - 0.5, time.time()),
        "count_after": c.sql("select count(*) from s")[0][0],
        "postmaster_restarted": postmaster_start(c) != pm,
        "connstring_now": c.sql("show neon.pageserver_connstring")[0][0],
    }
    # split 2 -> 4
    n1 = len(hooks.requests)
    k = len(cp.configure_calls)
    t1 = time.time()
    try:
        split = sc.put(
            f"/control/v1/tenant/{t}/shard_split", json={"new_shard_count": 4}, timeout=600
        )
        split_err = None
    except HttpError as e:
        split, split_err = None, f"{e.status}: {str(e)[:300]}"
    t2 = time.time()
    try:
        wait_until(
            lambda: len(cp.configure_calls) > k, timeout=120, what="configure after the split"
        )
    except Exception:  # noqa: BLE001
        pass
    time.sleep(5)
    w.stop()
    out["split"] = {
        "response": split,
        "error": split_err,
        "split_s": round(t2 - t1, 3),
        "notifications": [r["body"] for r in hooks.requests[n1:]],
        "configure_calls": cp.configure_calls[k:],
        "writer": w.stats(t1 - 0.5, time.time()),
        "count_after": c.sql("select count(*) from s")[0][0],
        "postmaster_restarted": postmaster_start(c) != pm,
        "connstring_now": c.sql("show neon.pageserver_connstring")[0][0],
        "describe": sc.get(f"/control/v1/tenant/{t}"),
    }
    rec["results"] = out


# ---------------------------------------------------------------------------
# F4: /configure
# ---------------------------------------------------------------------------


def test_f4_configure_live(env_a: Env, rec):
    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    c = env_a.compute("f4", t, tl).start()
    w = Writer(c).setup().start()
    time.sleep(2)
    pm = postmaster_start(c)
    before = dict(
        c.sql(
            "select name, setting from pg_settings where name in ('work_mem', 'shared_buffers', 'max_connections', 'statement_timeout', 'neon.timeline_id')"
        )
    )
    c.settings.update(
        {
            "work_mem": "8MB",
            "statement_timeout": "123s",
            "shared_buffers": "64MB",
            "max_connections": "50",
        }
    )
    t0 = time.time()
    res = c.configure()
    t1 = time.time()
    time.sleep(1)
    w.stop()
    after = dict(
        c.sql(
            "select name, setting from pg_settings where name in ('work_mem', 'shared_buffers', 'max_connections', 'statement_timeout')"
        )
    )
    pending = c.sql("select name from pg_settings where pending_restart")
    # a spec that changes the timeline: accepted?
    spec = c.spec()
    spec["timeline_id"] = uuid.uuid4().hex
    try:
        c.configure(spec)
        tl_change: dict[str, Any] = {
            "accepted": True,
            "timeline_id_now": c.sql("show neon.timeline_id")[0][0],
        }
    except HttpError as e:
        tl_change = {"accepted": False, "error": f"{e.status}: {str(e)[:200]}"}
    # suspend_timeout_seconds: required? compute_ctl suspends itself?
    spec = c.spec()
    spec.pop("suspend_timeout_seconds", None)
    try:
        c.configure(spec)
        no_suspend: dict[str, Any] = {"accepted": True}
    except HttpError as e:
        no_suspend = {"accepted": False, "error": f"{e.status}: {str(e)[:200]}"}
    spec = c.spec()
    spec["suspend_timeout_seconds"] = 5
    c.configure(spec)
    time.sleep(12)
    st = c.status()
    rec["results"] = {
        "before": before,
        "configure_response": res,
        "configure_s": round(t1 - t0, 3),
        "after": after,
        "pending_restart": pending,
        "postmaster_restarted": postmaster_start(c) != pm,
        "writer_during_configure": w.stats(t0 - 0.2, t1 + 0.5),
        "configure_with_other_timeline_id": tl_change,
        "configure_without_suspend_timeout_seconds": no_suspend,
        "status_12s_after_suspend_timeout_5s_idle": {
            k: st.get(k) for k in ("status", "last_active")
        },
        "still_accepting_queries": c.sql("select 1")[0][0] == 1,
    }
