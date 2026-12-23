"""
"Fence a timeline": make sure that no compute which may still be running on a
timeline can commit anything any more, and return the LSN up to which WAL is
committed.

How (see OWLYSTACK-ANSWERS.md, point A1):

1. run `postgres --sync-safekeepers` with NEON_SYNC_SAFEKEEPERS_FENCE=1. It is
   elected in a new term on a quorum of safekeepers and writes that term to
   their term history, even when the safekeepers are already in sync (without
   the variable, sync-safekeepers exits early in that case and writes
   nothing). It prints the LSN up to which WAL is committed: no transaction
   confirmed to a client is beyond it.
2. check that a quorum of safekeepers has the fencer's term as last log term.

After that, the old compute's appends are refused (lower term), and its next
election fails: the walproposer PANICs ("another proposer was elected in term
... after our term ...", or "collected propTermStartLsn ... but basebackup LSN
...") and Postgres stops (restart_after_crash=off).

A plain safekeeper term_bump is not enough: the old compute's walproposer
restarts and is elected again (pgxn/neon/walproposer.c, ProcessPropStartPos).

This module runs the fencer in a throw-away container of the compute image,
on the docker network of the deployment.
"""

from __future__ import annotations

import re
import subprocess
import time
from typing import Any

from harness import COMPUTE_IMAGE, Env, lsn_to_int


def _conf(env: Env, tenant_id: str, timeline_id: str) -> str:
    return "\n".join(
        [
            "synchronous_standby_names = 'walproposer'",
            "shared_preload_libraries = 'neon'",
            f"neon.tenant_id = '{tenant_id}'",
            f"neon.timeline_id = '{timeline_id}'",
            "neon.pageserver_connstring = ''",
            f"neon.safekeepers = '{env.neon_safekeepers(timeline_id)}'",
        ]
    )


def sync_safekeepers(
    env: Env,
    tenant_id: str,
    timeline_id: str,
    fence: bool = False,
    image: str = COMPUTE_IMAGE,
    timeout: float = 120,
    with_log: bool = False,
):
    """Run `postgres --sync-safekeepers` once; return the LSN it prints (and
    its log when with_log)."""
    script = (
        "set -e; d=$(mktemp -d); chmod 700 $d; "
        f"cat > $d/postgresql.conf <<'EOF'\n{_conf(env, tenant_id, timeline_id)}\nEOF\n"
        f"PGDATA=$d {'NEON_SYNC_SAFEKEEPERS_FENCE=1 ' if fence else ''}"
        "/usr/local/bin/postgres --sync-safekeepers"
    )
    r = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            env.network,
            "--entrypoint",
            "bash",
            image,
            "-c",
            script,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if r.returncode != 0:
        raise RuntimeError(f"sync-safekeepers failed ({r.returncode}): {r.stderr[-3000:]}")
    lsn = r.stdout.strip().splitlines()[-1]
    return (lsn, r.stderr) if with_log else lsn


def fence_timeline(
    env: Env, tenant_id: str, timeline_id: str, image: str = COMPUTE_IMAGE, attempts: int = 10
) -> dict[str, Any]:
    """Fence the timeline; return the committed LSN and the fencer's term."""
    before = {s["sk_id"]: s for s in env.sk_statuses(tenant_id, timeline_id)}
    last_terms_before = [
        s["acceptor_state"]["epoch"] for s in before.values() if "acceptor_state" in s
    ]
    old_last_term = max(last_terms_before) if last_terms_before else 0
    errors = []
    for _ in range(attempts):
        try:
            lsn, log = sync_safekeepers(
                env, tenant_id, timeline_id, fence=True, image=image, with_log=True
            )
        except RuntimeError as e:
            # e.g. the old compute's walproposer won the election in between;
            # it will lose the next one.
            errors.append(str(e)[-500:])
            time.sleep(0.5)
            continue
        m = re.findall(r"walproposer elected in term (\d+)", log)
        if not m:
            errors.append(f"no election in the fencer log: {log[-500:]}")
            continue
        fence_term = int(m[-1])
        after = env.sk_statuses(tenant_id, timeline_id)
        # The fencer's term must be the last log term of a quorum. (Checking
        # only that the last log term went up is not enough: the old compute
        # itself is re-elected in a higher term after a plain term bump.)
        fenced = [
            s for s in after if "acceptor_state" in s and s["acceptor_state"]["epoch"] >= fence_term
        ]
        quorum = len(env.timeline_safekeepers(timeline_id)[0]) // 2 + 1
        if len(fenced) >= quorum:
            return {
                "lsn": lsn,
                "fence_term": fence_term,
                "previous_last_log_term": old_last_term,
                "safekeepers_with_fence_term": [s["sk_id"] for s in fenced],
                "failed_attempts": errors,
            }
        errors.append(
            f"fencer elected in term {fence_term} but only {len(fenced)} safekeepers have it as last log term "
            f"({[s.get('acceptor_state', {}).get('epoch') for s in after]})"
        )
        time.sleep(0.5)
    raise RuntimeError(f"could not fence {tenant_id}/{timeline_id}: {errors}")


def committed_lsn(env: Env, tenant_id: str, timeline_id: str) -> str:
    """LSN up to which WAL is committed, when no compute runs: the flush_lsn
    reached by a majority (assuming they share the last log term)."""
    flushes = sorted(
        (
            lsn_to_int(s["flush_lsn"])
            for s in env.sk_statuses(tenant_id, timeline_id)
            if "flush_lsn" in s
        ),
        reverse=True,
    )
    from harness import int_to_lsn

    return int_to_lsn(flushes[len(env.timeline_safekeepers(timeline_id)[0]) // 2])
