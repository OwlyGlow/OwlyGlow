"""
A lease lets a branch be created at an LSN below the parent's GC cutoff. A
primary compute must then start on that branch: its safekeepers start the
timeline at the branch LSN, so the compute asks for a basebackup at exactly
that LSN.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from fixtures.common_types import Lsn
from fixtures.log_helper import log
from fixtures.neon_fixtures import last_flush_lsn_upload

if TYPE_CHECKING:
    from fixtures.neon_fixtures import NeonEnvBuilder

# Long enough to cover the GC and the branch creation after the last renewal,
# even on a slow runner; GC also waits for one lease length after attach.
LSN_LEASE_LENGTH = 30


def test_primary_on_branch_at_leased_lsn(neon_env_builder: NeonEnvBuilder):
    env = neon_env_builder.init_start(
        initial_tenant_conf={
            # small layers and eager image layers, so that GC removes something
            "checkpoint_distance": f"{128 * 1024}",
            "compaction_threshold": "1",
            "compaction_target_size": f"{128 * 1024}",
            "image_creation_threshold": "1",
            "image_layer_creation_check_threshold": "0",
            # no PITR window: only the lease protects the branch point
            "pitr_interval": "0s",
            # GC and compaction run only when the test asks
            "gc_period": "0s",
            "compaction_period": "0s",
            "lsn_lease_length": f"{LSN_LEASE_LENGTH}s",
        }
    )
    attached = time.monotonic()
    tenant, timeline = env.initial_tenant, env.initial_timeline
    ps_http = env.pageserver.http_client()

    ep = env.endpoints.create_start("main")
    ep.safe_psql("create table t(id int, pad text)")
    ep.safe_psql("insert into t select g, repeat('x', 500) from generate_series(1, 10000) g")
    leased = last_flush_lsn_upload(env, ep, tenant, timeline)
    ep.safe_psql("update t set pad = repeat('y', 500)")
    ep.safe_psql("insert into t select g, repeat('z', 500) from generate_series(10001, 20000) g")
    last_flush_lsn_upload(env, ep, tenant, timeline)

    # GC waits for one lease length after the tenant is attached (leases are
    # not persisted), so wait for that before relying on it.
    time.sleep(max(0.0, attached + LSN_LEASE_LENGTH + 1 - time.monotonic()))
    storcon_api = env.storage_controller.pageserver_api()
    lease = storcon_api.timeline_lsn_lease(tenant, timeline, leased)
    log.info(f"lease at {leased}: {lease}")
    ps_http.timeline_checkpoint(
        tenant, timeline, force_image_layer_creation=True, wait_until_uploaded=True
    )
    # Renew it right before GC: the checkpoint can be slow.
    lease = storcon_api.timeline_lsn_lease(tenant, timeline, leased)
    log.info(f"lease renewed: {lease}")
    gc = ps_http.timeline_gc(tenant, timeline, 0)
    log.info(f"gc: {gc}")
    cutoff = Lsn(ps_http.timeline_detail(tenant, timeline)["applied_gc_cutoff_lsn"])
    assert cutoff > leased, f"GC cutoff {cutoff} did not pass the leased LSN {leased}"

    branch = env.create_branch("at_lease", ancestor_branch_name="main", ancestor_start_lsn=leased)
    detail = ps_http.timeline_detail(tenant, branch)
    log.info(f"branch {branch}: {detail}")
    assert Lsn(detail["applied_gc_cutoff_lsn"]) <= leased, detail

    # A primary on the branch sees the parent's data at the leased LSN and can write.
    br = env.endpoints.create_start("at_lease")
    assert br.safe_psql("select count(*), count(*) filter (where pad like 'x%') from t") == [
        (10000, 10000)
    ]
    br.safe_psql("insert into t values (0, 'branch')")
    assert br.safe_psql("select count(*) from t")[0][0] == 10001
    br.stop()
    ep.stop()
