# OwlyGlow CI

The workflows in this directory come from Neon. They were written for Neon's
self-hosted runners, Neon's AWS/Azure accounts, Neon's container registries
and Neon Cloud. OwlyGlow runs them on GitHub-hosted runners with only the
built-in `GITHUB_TOKEN`.

## What changed globally

| Neon | OwlyGlow |
|---|---|
| Self-hosted runners (`small`, `large`, `large-metal`, `*-arm64`, `unit-perf-aws-arm`) | `ubuntu-24.04` / `ubuntu-24.04-arm` |
| Artifacts in S3 (`neon-github-public-dev`) via `.github/actions/upload` / `download` | GitHub Actions artifacts (same actions, same interface, same `tar.zst` archives). `prefix: latest` = artifact of the latest successful `Build and Test` run on `main` |
| Allure reports and history on S3 | `allure-results-*` artifacts, HTML report in the `allure-report` artifact (no cross-run history) |
| Coverage reports on S3 | `coverage-report` artifact; differential coverage against the `coverage-lcov` artifact of the latest `main` build |
| Cargo/Postgres caches on Hetzner S3 | `actions/cache` (10 GB per repository) |
| Docker layer cache on `cache.neon.build` | GitHub Actions cache (`type=gha`) |
| Images on `ghcr.io/neondatabase`, Docker Hub, ECR, ACR | `ghcr.io/owlyglow` only; other targets are dropped by `_push-to-container-registry.yml` |
| `build-tools` image built by Neon | Built by `build-build-tools-image.yml` into `ghcr.io/owlyglow/build-tools` |
| Real `subzero-core` crate (private Neon repo) | In-tree stub (`libs/proxy/subzero_core`) when `CI_ACCESS_TOKEN` is not set |
| Previous releases (compatibility / extension upgrade tests) from this repo's releases | Same, falling back to upstream Neon's releases (images pulled from `ghcr.io/neondatabase`) until OwlyGlow has its own |

Debian bullseye is EOL (no security updates since August 2026, and its
security mirror no longer serves all the packages it lists), so all images,
including compute images for PG14-16, are built on bookworm. Existing PG14-16
databases created with bullseye-based computes need a `REINDEX` of indexes on
collatable (text) columns, since glibc changes from 2.31 to 2.36.

PostgreSQL 17 (production, the default), 18 and 19 are built
(`POSTGRES_VERSIONS ?= v17 v18 v19` in the Makefile). Every push runs the unit
tests and the full regression suite on 17, and builds 18 and 19 and runs their
unit tests; the regression suite of 18 and 19 runs nightly
(`debug-regress-nightly.yml`, jobs `newer-pg-regress` and
`newer-pg-regress-arm64`): 18 on x64 and arm64, with and without the local
file cache, like 17's release suite; 19 on x64 without it for now. The headers of v14-v16
are still installed because the `postgres_ffi` crate generates bindings for
every version; pass e.g. `POSTGRES_VERSIONS="v17"` to build only 17 locally.

The Postgres trees are in OwlyGlow/postgres: `REL_17_STABLE_neon_17.12`,
`REL_18_STABLE_neon_18.7` and `REL_19_STABLE_neon_19.0` (the 18 and 19 trees
come from the Peat fork, reviewed commit by commit before import).

Pushing a `ci/*`, `security/*` or `pg*/*` branch runs `Build and Test` like a
pull request. The debug regression suite runs nightly
(`debug-regress-nightly.yml`); see `docs/owlyglow-upgrade-notes.md` (on the
PostgreSQL 17.12 branches) for deployment constraints.

## Neon infrastructure switch

Jobs that cannot work without Neon's infrastructure are skipped unless the
repository variable `NEON_INFRA` is set to `true` (with the corresponding
secrets). Steps that only report somewhere (Slack, results databases, AWS
logins) are skipped when their variable/secret is not set.

## Test workflows

Runs on GitHub-hosted runners (adapted):

- `build_and_test.yml`: codestyle (Python, Rust, jsonnet, YAML), cargo-deny,
  submodule checks, unit tests and the full pytest regression suite on PG17
  (debug/release, x64/arm64, with and without LFC), coverage, benchmarks (`test_runner/performance`,
  on `main` or with the `run-benchmarks` label), Neon/compute images and the
  docker-compose extension tests (`test-images`) incl. extension upgrade.
- `build_and_test_with_sanitizers.yml`, `force-test-extensions-upgrade.yml` and
  `cargo-deny.yml` (nightly), `pre-merge-checks.yml`, `actionlint.yml`,
  `build_and_run_selected_test.yml`.
- On demand only: `neon_extra_builds.yml` (macOS build and cargo timings) and
  `build_and_test_fully.yml`.

Expected differences: hosted runners are smaller than Neon's (fewer pytest
workers, longer runs), and tests that use real S3/Azure remote storage run
against the mocked storage only (unless `vars.DEV_AWS_OIDC_ROLE_ARN` and the
Azure secrets are configured).

Hosted runners have 4 CPUs and 16 GB: each release regression suite (17 in
`build_and_test.yml`, 18 and 19 nightly) is split in two jobs of 3 pytest
workers each, leaving a CPU for the storage processes the tests start. The
mock S3 server runs inside each pytest worker and is emptied after every test
(`reset_mock_s3_server` in `test_runner/fixtures/neon_fixtures.py`).

Skipped without `NEON_INFRA` (need Neon Cloud or Neon's data):

| Workflow | Why | What is lost |
|---|---|---|
| `cloud-regress.yml` | pg_regress against a Neon Cloud staging project | Regression tests on the real platform (pg_regress itself still runs locally in `build_and_test`) |
| `cloud-extensions.yml` | Extension tests on Neon Cloud staging | Cloud-specific extension checks (extensions are still tested in `test-images`) |
| `random-ops-test.yml` | Random operations through Neon's control-plane API | Control-plane fuzzing |
| `pg-clients.yml` | Client libraries and logical replication (ClickHouse, Debezium) against Neon Cloud staging | Could be ported to a local `neon_local` environment (not done yet) |
| `trigger-e2e-tests.yml` | Triggers e2e tests in Neon's private `cloud` repository | Platform e2e tests |
| `benchmarking.yml`, `benchbase_tpcc.yml`, `ingest_benchmark.yml`, `large_oltp_*.yml`, `periodic_pagebench.yml` | Benchmarks on Neon Cloud, RDS/Aurora, Neon's EC2 instances and S3 snapshots, results in Neon's perf database | Performance tracking against cloud targets (local `test_runner/performance` still runs in `build_and_test`) |

Known runtime limitation: the `pgrag` extension embeds a URL of Neon's
internal Kubernetes S3 gateway to download its ONNX models at runtime; those
downloads do not work outside Neon.

Release management and repository automation (`release*.yml`,
`release-notify.yml`, `fast-forward.yml`, `approved-for-ci-run.yml`,
`label-for-external-users.yml`, `report-workflow-stats-batch.yml`) and the
deployment/publishing jobs of `build_and_test.yml` (Docker Hub/ECR/ACR pushes,
`deploy`, custom extensions build, compatibility data promotion) are Neon
operations and are also skipped without `NEON_INFRA`.
