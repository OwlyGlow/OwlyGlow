# Control plane contract tests

Tests that measure, on a test deployment, the behaviours a control plane
relies on: fencing a timeline, `detach_ancestor`, logical slots and WAL
retention, branches and LSN leases, timeline identity, storage controller
notifications, sharding and `compute_ctl /configure`.

They run against docker compose deployments, not against the `neon_local`
fixtures of `test_runner/`. Computes are started by the tests themselves
(`docker run` of the compute image with a generated spec), so the computes of
`docker-compose.yml` are not used. Never point them at a production
deployment: they kill computes, bump safekeeper terms and move shards.

## Topologies

- **a**: `docker-compose.yml` of the repository: one pageserver without a
  storage controller (`control_plane_emergency_mode`), three safekeepers.
- **b**: `contract_tests/docker-compose.storcon.yml`: storage controller (and
  its database), two pageservers, four safekeepers. The storage controller
  sends its compute notifications to a receiver that the tests run on the
  host (`HookReceiver`, port 18080), which forwards them to the compute with
  `POST /configure`, as a control plane would.

## Running

From `docker-compose/`:

```sh
# topology a (MinIO data on the host disk, optional)
CONTRACT_MINIO_DIR=/some/dir docker compose -p contract-a \
    -f docker-compose.yml -f contract_tests/docker-compose.host-storage.yml \
    up -d minio minio_create_buckets storage_broker pageserver safekeeper1 safekeeper2 safekeeper3
# topology b
docker compose -p contract-b -f contract_tests/docker-compose.storcon.yml up -d

python -m venv .venv && .venv/bin/pip install psycopg2-binary requests pytest pyjwt cryptography
.venv/bin/python -m pytest -c contract_tests/pytest.ini contract_tests/            # all
.venv/bin/python -m pytest -c contract_tests/pytest.ini contract_tests/test_c_slots.py -k c3
```

Environment:

| variable | default | |
|---|---|---|
| `COMPOSE_PROJECT_A`, `COMPOSE_PROJECT_B` | `contract-a`, `contract-b` | compose project names |
| `COMPUTE_IMAGE` | `ghcr.io/owlyglow/compute-node-v17:latest` | compute image to test |
| `PG_VERSION` | `17` | Postgres version of the timelines and of the default compute image |
| `CONTRACT_HOOK_BIND` | `127.0.0.1` | address of the hook receiver; `0.0.0.0` on Linux |
| `CONTRACT_RESULTS_DIR` | `contract_tests/results` | where results are written |

Each test writes its measurements to `results/<test>.json`; compute logs are
saved there when a compute fails to start.

## Files

| file | points |
|---|---|
| `test_a_fencing.py`, `fence.py` | A1–A3: term bump, fencing a timeline, last committed LSN, compute_ctl when Postgres dies |
| `test_b_detach.py` | B1–B4: `detach_ancestor` |
| `test_c_slots.py` | C1–C6: logical slots, WAL retention, slot monitor, `drop_subscriptions_before_start`, slot creation under load |
| `test_d_branches.py` | D1–D4: branch creation, LSN not yet ingested, LSN leases vs PITR, deletion and archival |
| `test_e_identity.py` | E1–E2: `neon.timeline_id` |
| `test_f_storcon.py` | F1–F4: topology detection, storage controller notifications, sharding, `/configure` |
| `harness.py` | deployment, computes, continuous writer, hook receiver |
