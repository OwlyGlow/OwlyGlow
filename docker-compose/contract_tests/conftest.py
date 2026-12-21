import os
from collections.abc import Iterator

import pytest
from harness import Env, Recorder, topology_a, topology_b


@pytest.fixture(scope="session")
def env_a() -> Iterator[Env]:
    env = topology_a(os.environ.get("COMPOSE_PROJECT_A", "contract-a"))
    env.pageserver.get("/v1/status")
    yield env
    env.cleanup()


@pytest.fixture(scope="session")
def env_b() -> Iterator[Env]:
    env = topology_b(os.environ.get("COMPOSE_PROJECT_B", "contract-b"))
    try:
        env.sc.get("/status", timeout=5)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"topology b is not running: {e}")
    yield env
    env.cleanup()


@pytest.fixture
def rec(request) -> Iterator[Recorder]:
    r = Recorder(request.node.name.replace("[", "_").replace("]", ""))
    yield r
    r.save()
