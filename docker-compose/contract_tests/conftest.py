import os
from collections.abc import Iterator

import pytest
from harness import Env, Recorder, register_safekeepers, topology_a, topology_b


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
    # The storage controller places new timelines on these safekeepers
    # (--timelines-onto-safekeepers), as in a deployment it manages.
    register_safekeepers(env)
    yield env
    env.cleanup()


@pytest.fixture(params=["a", "b"])
def env(request) -> Env:
    """Topology a or b, for the tests that must hold in both."""
    env: Env = request.getfixturevalue(f"env_{request.param}")
    return env


@pytest.fixture
def rec(request) -> Iterator[Recorder]:
    r = Recorder(request.node.name.replace("[", "_").replace("]", ""))
    yield r
    r.save()
