from __future__ import annotations

import copy
import json
import os
from typing import TYPE_CHECKING

from fixtures.common_types import TenantId
from fixtures.metrics import parse_metrics
from fixtures.utils import wait_until

if TYPE_CHECKING:
    from fixtures.neon_fixtures import NeonEnv

from fixtures.log_helper import log


def test_compute_reconfigure(neon_simple_env: NeonEnv):
    """
    Test that we can change postgresql.conf settings even if
    skip_pg_catalog_updates=True is set.
    """
    env = neon_simple_env

    TEST_LOG_LINE_PREFIX = "%m [%p] [test_compute_reconfigure]: "

    endpoint = env.endpoints.create_start("main")

    # Check that the log line prefix is not set
    # or different from TEST_LOG_LINE_PREFIX
    with endpoint.cursor() as cursor:
        cursor.execute("SHOW log_line_prefix;")
        row = cursor.fetchone()
        assert row is not None
        assert row[0] != TEST_LOG_LINE_PREFIX

    endpoint.respec_deep(
        **{
            "spec": {
                "skip_pg_catalog_updates": True,
                "cluster": {
                    "settings": [
                        {
                            "name": "log_line_prefix",
                            "vartype": "string",
                            "value": TEST_LOG_LINE_PREFIX,
                        }
                    ]
                },
            },
        }
    )
    endpoint.reconfigure()

    # Check that in logs we see that it was actually reconfigured,
    # not restarted or something else.
    endpoint.log_contains("INFO request{method=POST uri=/configure")

    # In /configure we only send SIGHUP at the end, so in theory
    # it doesn't necessarily mean that Postgres already reloaded
    # the new config; and it may race in some envs.
    # So we wait until we see the log line that the config was changed.
    def check_logs():
        endpoint.log_contains(
            f'[test_compute_reconfigure]: LOG:  parameter "log_line_prefix" changed to "{TEST_LOG_LINE_PREFIX}"'
        )

    wait_until(check_logs)

    # Check that the log line prefix is set
    with endpoint.cursor() as cursor:
        cursor.execute("SHOW log_line_prefix;")
        row = cursor.fetchone()
        assert row is not None
        assert row[0] == TEST_LOG_LINE_PREFIX

    # Check that even after reconfigure and state transitions we still report
    # only the current status.
    client = endpoint.http_client()
    raw_metrics = client.metrics()
    metrics = parse_metrics(raw_metrics)
    samples = metrics.query_all("compute_ctl_up")
    assert len(samples) == 1
    assert samples[0].value == 1
    samples = metrics.query_all("compute_ctl_up", {"status": "running"})
    assert len(samples) == 1
    assert samples[0].value == 1
    # Check that build tag is reported
    build_tag = os.environ.get("BUILD_TAG", "latest")
    samples = metrics.query_all("compute_ctl_up", {"build_tag": build_tag})
    assert len(samples) == 1
    assert samples[0].value == 1


def test_compute_safekeeper_connstrings_duplicate(neon_simple_env: NeonEnv):
    """
    Test that we catch duplicate entries in neon.safekeepers.
    """
    env = neon_simple_env

    endpoint = env.endpoints.create_start("main")

    # grab the current value of neon.safekeepers
    sk_list = []
    with endpoint.cursor() as cursor:
        cursor.execute("SHOW neon.safekeepers;")
        row = cursor.fetchone()
        assert row is not None

        log.info(f'    initial neon.safekeepers: "{row}"')

        # build a safekeepers list with a duplicate
        sk_list.append(row[0])
        sk_list.append(row[0])

    safekeepers = ",".join(sk_list)
    log.info(f'reconfigure neon.safekeepers: "{safekeepers}"')

    # introduce duplicate entry in neon.safekeepers, on purpose
    endpoint.respec_deep(
        **{
            "spec": {
                "skip_pg_catalog_updates": True,
                "cluster": {
                    "settings": [
                        {
                            "name": "neon.safekeepers",
                            "vartype": "string",
                            "value": safekeepers,
                        }
                    ]
                },
            },
        }
    )

    try:
        endpoint.reconfigure()

        # Check that in logs we see that it was actually reconfigured,
        # not restarted or something else.
        endpoint.log_contains("INFO request{method=POST uri=/configure")

    except Exception as e:
        # we except a failure here
        log.info(f"RAISED: {e}" % e)


def test_cluster_settings_do_not_override_storage_fields(neon_simple_env: NeonEnv):
    """
    A storage GUC in cluster.settings must not replace the value compute_ctl
    writes from the spec's dedicated field: neon.safekeepers without its
    generation used to win, silently, because it came later in postgresql.conf.
    """
    env = neon_simple_env
    endpoint = env.endpoints.create_start("main")

    def show(guc: str) -> str:
        return str(endpoint.safe_psql(f"show {guc}")[0][0])

    safekeepers = show("neon.safekeepers")
    timeline_id = show("neon.timeline_id")
    bogus = "127.0.0.1:1"
    endpoint.respec_deep(
        **{
            "spec": {
                "skip_pg_catalog_updates": True,
                "cluster": {
                    "settings": [
                        {"name": "neon.safekeepers", "vartype": "string", "value": bogus},
                        {
                            "name": "neon.timeline_id",
                            "vartype": "string",
                            "value": "00000000000000000000000000000001",
                        },
                    ]
                },
            },
        }
    )
    endpoint.reconfigure()

    assert show("neon.safekeepers") == safekeepers
    assert show("neon.timeline_id") == timeline_id
    assert endpoint.log_contains(
        "ignoring neon.safekeepers from the spec's cluster.settings: "
        "it is set from the spec's dedicated field"
    )
    # Commits still reach the safekeepers.
    endpoint.safe_psql("create table t as select 1 as x")


def test_configure_refuses_tenant_timeline_or_mode_change(neon_simple_env: NeonEnv):
    """
    /configure cannot move a running compute to another tenant or timeline, or
    change its mode: it must refuse, instead of accepting a spec it does not
    apply.
    """
    env = neon_simple_env
    endpoint = env.endpoints.create_start("main")
    client = endpoint.http_client()
    config = json.loads((endpoint.endpoint_path() / "config.json").read_text())
    other_timeline = env.create_branch("other")

    for field, value, message in [
        ("tenant_id", str(TenantId.generate()), "cannot change the tenant"),
        ("timeline_id", str(other_timeline), "cannot change the timeline"),
        ("mode", "Replica", "cannot change the mode"),
    ]:
        spec = copy.deepcopy(config["spec"])
        spec[field] = value
        response = client.configure(
            {"spec": spec, "compute_ctl_config": config["compute_ctl_config"]}
        )
        log.info(f"/configure with another {field}: {response.status_code} {response.text}")
        assert response.status_code == 409, response.text
        assert message in response.json()["error"]

    # The compute is unchanged and still running, and accepts its own spec.
    assert client.status()["status"] == "running"
    assert str(endpoint.safe_psql("show neon.timeline_id")[0][0]) == str(env.initial_timeline)
    endpoint.reconfigure()
    assert client.status()["status"] == "running"
