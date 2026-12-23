"""
Test harness for the control-plane contract tests.

It drives a docker compose deployment of the storage (pageserver(s),
safekeepers, storage broker, MinIO and optionally a storage controller)
through the HTTP APIs, and starts computes itself with `docker run`
(compute_ctl + a generated spec), so that a test can start, kill, restart
and move computes freely.

Nothing here talks to anything but the local docker daemon and the
published localhost ports of the test deployment.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import statistics
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import jwt
import psycopg2
import psycopg2.extensions
import requests

if TYPE_CHECKING:
    from collections.abc import Callable

HERE = Path(__file__).resolve().parent
COMPOSE_DIR = HERE.parent
RESULTS_DIR = Path(os.environ.get("CONTRACT_RESULTS_DIR", HERE / "results"))

REPOSITORY = os.environ.get("REPOSITORY", "ghcr.io/owlyglow")
TAG = os.environ.get("TAG", "latest")
COMPUTE_TAG = os.environ.get("COMPUTE_TAG", TAG)
PG_VERSION = int(os.environ.get("PG_VERSION", "17"))
COMPUTE_IMAGE = os.environ.get(
    "COMPUTE_IMAGE", f"{REPOSITORY}/compute-node-v{PG_VERSION}:{COMPUTE_TAG}"
)


# The JWKS shipped in docker-compose/compute_wrapper is not valid base64url
# (compute_ctl logs "failed to construct decoding key ... Invalid padding"),
# so the tests sign compute_ctl tokens with a key pair generated per run.
def _make_keys():
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    x = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    jwks = {
        "keys": [
            {
                "use": "sig",
                "key_ops": ["verify"],
                "alg": "EdDSA",
                "kid": "contract-tests",
                "kty": "OKP",
                "crv": "Ed25519",
                "x": x,
            }
        ]
    }
    return pem, jwks


PRIVATE_KEY, JWKS = _make_keys()


# ---------------------------------------------------------------------------
# LSN helpers
# ---------------------------------------------------------------------------


def lsn_to_int(lsn: str) -> int:
    hi, lo = lsn.split("/")
    return (int(hi, 16) << 32) + int(lo, 16)


def int_to_lsn(v: int) -> str:
    return f"{v >> 32:X}/{v & 0xFFFFFFFF:X}"


# ---------------------------------------------------------------------------
# Result recording: every test writes the numbers it measured to
# results/<test>.json, which the report cites.
# ---------------------------------------------------------------------------


class Recorder:
    def __init__(self, name: str):
        self.name = name
        self.data: dict[str, Any] = {"test": name, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}

    def __setitem__(self, k: str, v: Any) -> None:
        self.data[k] = v
        print(f"[{self.name}] {k} = {json.dumps(v, default=str)[:2000]}", flush=True)

    def __getitem__(self, k: str) -> Any:
        return self.data[k]

    def save(self) -> Path:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        p = RESULTS_DIR / f"{self.name}.json"
        p.write_text(json.dumps(self.data, indent=2, default=str) + "\n")
        return p


# ---------------------------------------------------------------------------
# Storage HTTP clients
# ---------------------------------------------------------------------------


class HttpError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


class Http:
    def __init__(self, base: str, token: str | None = None):
        self.base = base.rstrip("/")
        self.s = requests.Session()
        if token:
            self.s.headers["Authorization"] = f"Bearer {token}"

    def req(self, method: str, path: str, ok=(200, 201, 202, 204), timeout=120, **kw) -> Any:
        r = self.s.request(method, self.base + path, timeout=timeout, **kw)
        if r.status_code not in ok:
            raise HttpError(r.status_code, r.text)
        if not r.text:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text

    def get(self, path: str, **kw):
        return self.req("GET", path, **kw)

    def post(self, path: str, **kw):
        return self.req("POST", path, **kw)

    def put(self, path: str, **kw):
        return self.req("PUT", path, **kw)

    def delete(self, path: str, **kw):
        return self.req("DELETE", path, **kw)


class Pageserver(Http):
    """Pageserver management API (also used for the storage controller, whose
    /v1/ API proxies the pageserver one)."""

    def create_tenant(
        self, tenant_id: str, conf: dict[str, Any] | None = None, generation: int = 1
    ) -> None:
        self.put(
            f"/v1/tenant/{tenant_id}/location_config",
            json={"mode": "AttachedSingle", "generation": generation, "tenant_conf": conf or {}},
        )

    def create_timeline(
        self,
        tenant_id: str,
        timeline_id: str,
        ancestor: str | None = None,
        ancestor_start_lsn: str | None = None,
        timeout: float = 120,
    ) -> Any:
        body: dict[str, Any] = {"new_timeline_id": timeline_id}
        if ancestor is None:
            body["pg_version"] = PG_VERSION
        else:
            body["ancestor_timeline_id"] = ancestor
            if ancestor_start_lsn is not None:
                body["ancestor_start_lsn"] = ancestor_start_lsn
        deadline = time.time() + 120
        while True:
            try:
                return self.post(f"/v1/tenant/{tenant_id}/timeline/", json=body, timeout=timeout)
            except HttpError as e:
                # 503 while the tenant is still activating
                if e.status != 503 or time.time() > deadline:
                    raise
                time.sleep(1)

    def timeline(self, tenant_id: str, timeline_id: str) -> Any:
        return self.get(f"/v1/tenant/{tenant_id}/timeline/{timeline_id}")

    def timelines(self, tenant_id: str) -> Any:
        return self.get(f"/v1/tenant/{tenant_id}/timeline")

    def wait_ingested(
        self, tenant_id: str, timeline_id: str, lsn: str, timeout: float = 60
    ) -> None:
        target = lsn_to_int(lsn)
        deadline = time.time() + timeout
        while time.time() < deadline:
            tl = self.timeline(tenant_id, timeline_id)
            if lsn_to_int(tl["last_record_lsn"]) >= target:
                return
            time.sleep(0.1)
        raise TimeoutError(f"pageserver did not reach {lsn}")


class Safekeeper(Http):
    def __init__(self, sk_id: int, base: str):
        super().__init__(base)
        self.id = sk_id

    def status(self, tenant_id: str, timeline_id: str) -> Any:
        return self.get(f"/v1/tenant/{tenant_id}/timeline/{timeline_id}")

    def term_bump(self, tenant_id: str, timeline_id: str, term: int | None = None) -> Any:
        body = {} if term is None else {"term": term}
        return self.post(f"/v1/tenant/{tenant_id}/timeline/{timeline_id}/term_bump", json=body)


# ---------------------------------------------------------------------------
# Computes
# ---------------------------------------------------------------------------


def docker(*args: str, check: bool = True, capture: bool = True, timeout: float = 300) -> str:
    r = subprocess.run(
        ["docker", *args], check=False, capture_output=capture, text=True, timeout=timeout
    )
    if check and r.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)} failed: {r.stderr}")
    return (r.stdout or "").strip()


DEFAULT_SETTINGS: dict[str, str] = {
    "fsync": "off",
    "wal_level": "logical",
    "wal_log_hints": "off",
    "port": "55433",
    "listen_addresses": "0.0.0.0",
    "shared_buffers": "128MB",
    "max_connections": "100",
    "max_wal_senders": "10",
    "max_replication_slots": "10",
    "wal_sender_timeout": "5s",
    "wal_keep_size": "0",
    "password_encryption": "md5",
    "restart_after_crash": "off",
    "synchronous_standby_names": "walproposer",
    "shared_preload_libraries": "neon,pg_stat_statements",
    "max_replication_write_lag": "500MB",
    "max_replication_flush_lag": "10GB",
    "log_connections": "on",
}


def md5_password(role: str, password: str) -> str:
    import hashlib

    return hashlib.md5((password + role).encode()).hexdigest()


@dataclass
class Compute:
    env: Env
    name: str
    tenant_id: str
    timeline_id: str
    settings: dict[str, str] = field(default_factory=dict)
    spec_extra: dict[str, Any] = field(default_factory=dict)
    roles: list[dict[str, Any]] = field(default_factory=list)
    compute_id: str = field(default_factory=lambda: f"compute-{secrets.token_hex(4)}")
    container: str = ""
    pg_port: int = 0
    http_port: int = 0
    spec_dir: Path | None = None

    # -- spec ----------------------------------------------------------------
    def spec(self) -> dict[str, Any]:
        settings = dict(DEFAULT_SETTINGS)
        settings.update(self.settings)
        roles = [
            {
                "name": "cloud_admin",
                "encrypted_password": md5_password("cloud_admin", "cloud_admin"),
                "options": None,
            }
        ] + self.roles
        spec: dict[str, Any] = {
            "format_version": 1.0,
            "suspend_timeout_seconds": -1,
            "cluster": {
                "cluster_id": "contract",
                "name": "contract",
                "state": "restarted",
                "roles": roles,
                "databases": [],
                "settings": [
                    {"name": k, "value": v, "vartype": "string"} for k, v in settings.items()
                ],
            },
            "delta_operations": [],
            "tenant_id": self.tenant_id,
            "timeline_id": self.timeline_id,
            "pageserver_connstring": self.env.pageserver_connstring(self.tenant_id),
            "safekeeper_connstrings": self.env.timeline_safekeepers(self.timeline_id)[0],
            "skip_pg_catalog_updates": False,
        }
        sk_generation = self.env.timeline_safekeepers(self.timeline_id)[1]
        if sk_generation is not None:
            spec["safekeepers_generation"] = sk_generation
        spec.update(self.spec_extra)
        return spec

    def config(self) -> dict[str, Any]:
        return {"spec": self.spec(), "compute_ctl_config": {"jwks": JWKS}}

    # -- lifecycle -------------------------------------------------------------
    def start(self, wait: bool = True, timeout: float = 120) -> Compute:
        self.spec_dir = Path(tempfile.mkdtemp(prefix=f"spec-{self.name}-", dir=self.env.workdir))
        (self.spec_dir / "config.json").write_text(json.dumps(self.config(), indent=2))
        os.chmod(self.spec_dir, 0o755)
        os.chmod(self.spec_dir / "config.json", 0o644)
        self.container = f"{self.env.project}-cmp-{self.name}-{secrets.token_hex(2)}"
        docker(
            "run", "-d", "--name", self.container,
            "--network", self.env.network,
            "--network-alias", self.name,
            "--label", f"contract-test={self.env.project}",
            "-p", "127.0.0.1::55433", "-p", "127.0.0.1::3080",
            "-v", f"{self.spec_dir}:/spec:ro",
            # a restarted pod starts with an empty /tmp; with `docker restart`
            # a stale /tmp/.s.PGSQL.*.lock would make Postgres refuse to start
            "--tmpfs", "/tmp:exec,mode=1777",
            "--entrypoint", "/usr/local/bin/compute_ctl",
            COMPUTE_IMAGE,
            "--pgdata", "/var/db/postgres/compute",
            "-C", "postgresql://cloud_admin@localhost:55433/postgres",
            "-b", "/usr/local/bin/postgres",
            "--compute-id", self.compute_id,
            "--config", "/spec/config.json",
            "--dev",
        )  # fmt: skip
        self._read_ports()
        self.env.computes.append(self)
        if wait:
            self.wait_ready(timeout)
        return self

    def _read_ports(self) -> None:
        def port(p: str) -> int:
            for _ in range(50):
                out = docker("port", self.container, p, check=False)
                if out:
                    return int(out.splitlines()[0].rsplit(":", 1)[1])
                time.sleep(0.1)
            raise RuntimeError(
                f"compute {self.name}: no port {p}; running={self.is_running()}\n{self.logs()[-3000:]}"
            )

        self.pg_port = port("55433/tcp")
        self.http_port = port("3080/tcp")

    def docker_restart(self, timeout: float = 120) -> float:
        """Restart the same container (compute_ctl recreates PGDATA from a
        basebackup); the published ports change. Returns the time to ready."""
        t0 = time.time()
        docker("restart", self.container)
        self._read_ports()
        self.wait_ready(timeout)
        return time.time() - t0

    def wait_ready(self, timeout: float = 120) -> float:
        t0 = time.time()
        deadline = t0 + timeout
        last: Exception | None = None
        while time.time() < deadline:
            try:
                st = self.status()
                if st.get("status") == "running":
                    with self.connect() as c, c.cursor() as cur:
                        cur.execute("select 1")
                    return time.time() - t0
                if st.get("status") == "failed":
                    self.save_logs()
                    raise RuntimeError(f"compute {self.name} failed: {st}\n{self.logs()[-4000:]}")
            except (requests.RequestException, psycopg2.Error, HttpError) as e:
                last = e
            time.sleep(0.2)
        self.save_logs()
        raise TimeoutError(f"compute {self.name} not ready: {last}\n{self.logs()[-4000:]}")

    def token(self) -> str:
        return jwt.encode(
            {"compute_id": self.compute_id},
            PRIVATE_KEY,
            algorithm="EdDSA",
            headers={"kid": "contract-tests"},
        )

    def http(self) -> Http:
        return Http(f"http://127.0.0.1:{self.http_port}", token=self.token())

    def status(self) -> Any:
        return self.http().get("/status", timeout=5)

    def configure(self, spec: dict[str, Any] | None = None, timeout: float = 120) -> Any:
        # same body as the --config file: {"spec", "compute_ctl_config"}
        return self.http().post(
            "/configure",
            json={"spec": spec or self.spec(), "compute_ctl_config": {"jwks": JWKS}},
            timeout=timeout,
        )

    def connstr(
        self, user: str = "cloud_admin", password: str = "cloud_admin", dbname: str = "postgres"
    ) -> str:
        return f"host=127.0.0.1 port={self.pg_port} user={user} password={password} dbname={dbname} connect_timeout=5"

    def connect(self, autocommit: bool = True, **kw) -> psycopg2.extensions.connection:
        c = psycopg2.connect(self.connstr(**kw))
        c.autocommit = autocommit
        return c

    def sql(self, q: str, args: Any = None, **kw) -> list[tuple[Any, ...]]:
        # no `with conn`: psycopg2 would wrap the statement in a transaction
        # block (ALTER SYSTEM, CREATE DATABASE... refuse that)
        conn = self.connect(**kw)
        try:
            with conn.cursor() as cur:
                cur.execute(q, args)
                return cur.fetchall() if cur.description else []
        finally:
            conn.close()

    def save_logs(self) -> Path:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        p = RESULTS_DIR / f"{self.container}.log"
        p.write_text(self.logs())
        return p

    def logs(self) -> str:
        r = subprocess.run(["docker", "logs", self.container], capture_output=True, text=True)
        return r.stdout + r.stderr

    def is_running(self) -> bool:
        return docker("inspect", "-f", "{{.State.Running}}", self.container, check=False) == "true"

    def kill(self, signal: str = "KILL") -> None:
        docker("kill", "-s", signal, self.container, check=False)

    def stop(self) -> None:
        docker("rm", "-f", self.container, check=False)
        if self in self.env.computes:
            self.env.computes.remove(self)

    def graceful_stop(self, timeout: int = 120) -> Any:
        """POST /terminate (Postgres fast shutdown with its shutdown checkpoint,
        then sync-safekeepers), then remove the container. Returns the
        /terminate response (it carries the flushed LSN)."""
        res = self.http().post("/terminate?mode=immediate", timeout=timeout)
        self.save_logs()
        self.stop()
        return res

    def pause(self) -> None:
        docker("pause", self.container)

    def unpause(self) -> None:
        docker("unpause", self.container)

    def disconnect_network(self) -> None:
        docker("network", "disconnect", self.env.network, self.container)

    def restart(self, timeout: float = 120) -> Compute:
        """Stop this compute and start a fresh container for the same timeline
        (a new pgdata: compute_ctl takes a basebackup)."""
        self.stop()
        return self.start(timeout=timeout)


# ---------------------------------------------------------------------------
# Deployment
# ---------------------------------------------------------------------------


@dataclass
class Env:
    project: str
    pageserver: Pageserver
    safekeepers: list[Safekeeper]
    pageserver_pg: str  # host:port of the pageserver as seen from computes
    safekeeper_connstrings: list[str]
    storcon: Pageserver | None = None
    pageservers: dict[int, tuple[Pageserver, str]] = field(default_factory=dict)
    workdir: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="contract-")))
    computes: list[Compute] = field(default_factory=list)
    # Topology b: the safekeepers (host:port) and generation the storage
    # controller chose for each timeline it created on safekeepers.
    timeline_sks: dict[str, tuple[list[str], int]] = field(default_factory=dict)

    @property
    def sc(self) -> Pageserver:
        """The storage controller API (topology b only)."""
        assert self.storcon is not None, "no storage controller in this topology"
        return self.storcon

    @property
    def network(self) -> str:
        return f"{self.project}_default"

    def pageserver_connstring(self, tenant_id: str) -> str:
        if self.storcon is not None:
            # Ask the storage controller where each shard lives.
            shards = self.storcon.get(f"/control/v1/tenant/{tenant_id}")["shards"]
            shards.sort(key=lambda s: s["tenant_shard_id"])
            out = []
            for s in shards:
                node = s["node_attached"]
                out.append(f"postgresql://no_user@{self.pageservers[node][1]}")
            return ",".join(out)
        return f"postgresql://no_user@{self.pageserver_pg}"

    def api(self) -> Pageserver:
        """Where tenant/timeline operations go: the storage controller when there is one."""
        return self.storcon or self.pageserver

    def new_tenant(self, conf: dict[str, Any] | None = None) -> str:
        t = uuid.uuid4().hex
        if self.storcon is not None:
            # the tenant config is flattened into the request (TenantCreateRequest)
            self.storcon.post("/v1/tenant", json={"new_tenant_id": t, **(conf or {})})
        else:
            self.pageserver.create_tenant(t, conf)
        return t

    def new_timeline(
        self, tenant_id: str, ancestor: str | None = None, lsn: str | None = None, **kw
    ) -> str:
        tl = uuid.uuid4().hex
        res = self.api().create_timeline(tenant_id, tl, ancestor, lsn, **kw)
        sks = res.get("safekeepers") if isinstance(res, dict) else None
        if sks:
            self.timeline_sks[tl] = (
                [
                    h if ":" in h else f"{h}:5454"
                    for h in (s["hostname"] for s in sks["safekeepers"])
                ],
                sks["generation"],
            )
        return tl

    def timeline_safekeepers(self, timeline_id: str) -> tuple[list[str], int | None]:
        """The safekeepers of a timeline (host:port) and their generation
        (None: no storage controller management, all of safekeeper_connstrings)."""
        if timeline_id in self.timeline_sks:
            return self.timeline_sks[timeline_id]
        return self.safekeeper_connstrings, None

    def neon_safekeepers(self, timeline_id: str) -> str:
        """The value of neon.safekeepers for a timeline, as compute_ctl writes it."""
        sks, gen = self.timeline_safekeepers(timeline_id)
        return (f"g#{gen}:" if gen is not None else "") + ",".join(sks)

    def attached_pageserver(self, tenant_id: str) -> Pageserver:
        """The pageserver to which shard 0 of the tenant is attached."""
        if self.storcon is None:
            return self.pageserver
        shards = self.storcon.get(f"/control/v1/tenant/{tenant_id}")["shards"]
        shards.sort(key=lambda s: s["tenant_shard_id"])
        return self.pageservers[shards[0]["node_attached"]][0]

    def compute(self, name: str, tenant_id: str, timeline_id: str, **kw) -> Compute:
        return Compute(self, name, tenant_id, timeline_id, **kw)

    def sk_statuses(self, tenant_id: str, timeline_id: str) -> list[dict[str, Any]]:
        out = []
        for sk in self.safekeepers:
            try:
                st = sk.status(tenant_id, timeline_id)
                st["sk_id"] = sk.id
                out.append(st)
            except (HttpError, requests.RequestException) as e:
                out.append({"sk_id": sk.id, "error": str(e)})
        return out

    def cleanup(self) -> None:
        for c in list(self.computes):
            c.stop()
        shutil.rmtree(self.workdir, ignore_errors=True)


def topology_a(project: str = "contract-a") -> Env:
    """docker-compose/docker-compose.yml: one pageserver, three safekeepers,
    no storage controller."""
    return Env(
        project=project,
        pageserver=Pageserver("http://127.0.0.1:9898"),
        safekeepers=[Safekeeper(i + 1, f"http://127.0.0.1:{7676 + i}") for i in range(3)],
        pageserver_pg="pageserver:6400",
        safekeeper_connstrings=[f"safekeeper{i}:5454" for i in (1, 2, 3)],
    )


def topology_b(project: str = "contract-b") -> Env:
    """contract_tests/docker-compose.storcon.yml: storage controller, two
    pageservers, three safekeepers."""
    env = Env(
        project=project,
        pageserver=Pageserver("http://127.0.0.1:19898"),
        safekeepers=[Safekeeper(i + 1, f"http://127.0.0.1:{17676 + i}") for i in range(4)],
        pageserver_pg="pageserver1:6400",
        safekeeper_connstrings=[f"safekeeper{i}:5454" for i in (1, 2, 3)],
        storcon=Pageserver("http://127.0.0.1:11234"),
    )
    env.pageservers = {
        1: (Pageserver("http://127.0.0.1:19898"), "pageserver1:6400"),
        2: (Pageserver("http://127.0.0.1:19899"), "pageserver2:6400"),
    }
    return env


# ---------------------------------------------------------------------------
# Continuous writer
# ---------------------------------------------------------------------------


@dataclass
class Commit:
    seq: int
    start: float  # wall clock, seconds
    latency: float  # seconds; for errors, time until the error
    ok: bool
    error: str | None = None
    # A COMMIT acknowledged with "canceling wait for synchronous replication":
    # committed locally, maybe not on the safekeepers.
    syncrep_warning: bool = False


class Writer:
    """A loop of short INSERT transactions (autocommit), recording the latency
    of each commit. Reconnects after an error; the gap is recorded."""

    def __init__(
        self,
        compute: Compute,
        table: str = "writer_log",
        sleep: float = 0.0,
        statement_timeout: str = "30s",
        **connkw,
    ):
        self.compute = compute
        self.table = table
        self.sleep = sleep
        self.statement_timeout = statement_timeout
        self.connkw = connkw
        self.commits: list[Commit] = []
        self.confirmed: list[int] = []  # seq of the commits confirmed to the client
        self._stop = threading.Event()
        self._t: threading.Thread | None = None
        self.seq = 0

    def setup(self) -> Writer:
        self.compute.sql(
            f"create table if not exists {self.table} (seq bigint primary key, ts timestamptz default now(), pad text)"
        )
        return self

    def _run(self) -> None:
        conn = None
        while not self._stop.is_set():
            t0 = time.time()
            try:
                if conn is None:
                    conn = self.compute.connect(**self.connkw)
                    conn.cursor().execute(f"set statement_timeout = '{self.statement_timeout}'")
                self.seq += 1
                with conn.cursor() as cur:
                    cur.execute(
                        f"insert into {self.table}(seq, pad) values (%s, repeat('x', 100))",
                        (self.seq,),
                    )
                lat = time.time() - t0
                warned = any("synchronous replication" in n for n in conn.notices)
                del conn.notices[:]
                self.commits.append(Commit(self.seq, t0, lat, True, syncrep_warning=warned))
                self.confirmed.append(self.seq)
            except psycopg2.Error as e:
                self.commits.append(
                    Commit(self.seq, t0, time.time() - t0, False, str(e).strip()[:300])
                )
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                conn = None
                time.sleep(0.1)
            if self.sleep:
                time.sleep(self.sleep)
        if conn is not None:
            conn.close()

    def start(self) -> Writer:
        self._t = threading.Thread(
            target=self._run, daemon=True, name=f"writer-{self.compute.name}"
        )
        self._t.start()
        return self

    def stop(self) -> Writer:
        self._stop.set()
        if self._t:
            self._t.join(timeout=60)
        return self

    # -- statistics ---------------------------------------------------------
    def stats(self, t_from: float | None = None, t_to: float | None = None) -> dict[str, Any]:
        cs = [
            c
            for c in self.commits
            if (t_from is None or c.start + c.latency >= t_from)
            and (t_to is None or c.start <= t_to)
        ]
        ok = [c.latency for c in cs if c.ok]
        errors = [c for c in cs if not c.ok]
        # longest time without any successful commit completing
        ends = sorted(c.start + c.latency for c in cs if c.ok)
        gaps = [b - a for a, b in zip(ends, ends[1:], strict=False)]
        res: dict[str, Any] = {
            "commits_ok": len(ok),
            "commits_ok_with_syncrep_warning": sum(1 for c in cs if c.ok and c.syncrep_warning),
            "errors": len(errors),
            "first_errors": sorted({e.error or "" for e in errors})[:5],
        }
        if ok:
            ok_sorted = sorted(ok)
            res.update(
                p50_ms=round(statistics.median(ok) * 1000, 2),
                p99_ms=round(
                    ok_sorted[min(len(ok_sorted) - 1, int(len(ok_sorted) * 0.99))] * 1000, 2
                ),
                max_ms=round(max(ok) * 1000, 2),
            )
        if gaps:
            res["max_gap_between_commits_ms"] = round(max(gaps) * 1000, 2)
        return res


def percentile(values: list[float], p: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * p))]


def wait_until(fn, timeout: float = 60, interval: float = 0.2, what: str = "condition"):
    deadline = time.time() + timeout
    last: Any = None
    while time.time() < deadline:
        try:
            v = fn()
            if v:
                return v
            last = v
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {what}: {last}")


# ---------------------------------------------------------------------------
# Control plane hook receiver (topology b)
# ---------------------------------------------------------------------------


class HookReceiver:
    """Plays the control plane for the storage controller's compute
    notifications: records every request (PUT /notify-attach,
    PUT /notify-safekeepers), answers with the queued status codes (200 when
    the queue is empty), and calls `on_request` for the requests it accepts."""

    def __init__(self, port: int = 18080):
        import http.server

        self.port = port
        self.requests: list[dict[str, Any]] = []
        self.responses: list[int] = []
        self.on_request: Callable[[dict[str, Any]], None] | None = None
        recv = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw.decode(errors="replace")
                status = recv.responses.pop(0) if recv.responses else 200
                entry = {
                    "t": time.time(),
                    "method": self.command,
                    "path": self.path,
                    "authorization": "present" if self.headers.get("Authorization") else "absent",
                    "body": body,
                    "answered": status,
                }
                recv.requests.append(entry)
                if status == 200 and recv.on_request is not None:
                    try:
                        recv.on_request(entry)
                    except Exception as e:  # noqa: BLE001
                        entry["relay_error"] = str(e)[:300]
                self.send_response(status)
                self.end_headers()

            do_PUT = _handle
            do_POST = _handle

            def log_message(self, *a):
                pass

        # Docker Desktop forwards host.docker.internal to the host's loopback; on
        # Linux it is the bridge's address, which 127.0.0.1 does not listen on.
        bind = os.environ.get("CONTRACT_HOOK_BIND", "127.0.0.1")
        self.server = http.server.ThreadingHTTPServer((bind, port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> HookReceiver:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def of(self, path: str) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["path"].endswith(path)]


def register_safekeepers(env: Env) -> Any:
    """Register the safekeepers with the storage controller (what neon_local
    does: control_plane/src/storage_controller.rs register_safekeepers)."""
    assert env.storcon is not None
    for sk in env.safekeepers:
        env.storcon.post(
            f"/control/v1/safekeeper/{sk.id}",
            json={
                "id": sk.id,
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
                "region_id": "local",
                "host": f"safekeeper{sk.id}",
                "port": 5454,
                "http_port": 7676,
                "https_port": None,
                "version": 1,
                "availability_zone_id": f"az-{sk.id}",
            },
        )
        env.storcon.post(
            f"/control/v1/safekeeper/{sk.id}/scheduling_policy",
            json={"scheduling_policy": "Active"},
        )
    return env.sc.get("/control/v1/safekeeper")
