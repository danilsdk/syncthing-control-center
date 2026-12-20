"""Exercise adapter snapshots, application UUIDs and the topology API on private PostgreSQL."""

import os
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4

import pytest
from app.api.demo_files import demo_router
from app.collection import ObservationCollector
from app.config import ConnectionSettings, Settings
from app.contracts.interfaces import (
    AdapterError,
    FolderConfig,
    FolderRuntime,
    StreamAnchor,
    SystemObservation,
)
from app.db import Database
from app.main import create_app
from app.models import Base, Folder, ManagedNode, StatusSnapshot, SyncRule
from app.registry.admin import create_administrator
from app.topology.service import read_topology
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.postgres
DEVICES = {letter: "-".join([letter.upper() * 7] * 8) for letter in "abcde"}
ORIGIN = "http://127.0.0.1:8000"
FOLDER = "same-folder-id"


@dataclass
class Clock:
    current: datetime = datetime(2026, 12, 19, 12, tzinfo=UTC)

    def now_utc(self):
        return self.current


@dataclass
class Realm:
    database: Database
    settings: Settings
    clock: Clock
    nodes: dict

    def adapter(
        self,
        letter,
        peers,
        *,
        label="Shared",
        mode=None,
        runtime_error=None,
        runtime=("idle", 0, 0),
        folder_key=FOLDER,
    ):
        timestamp = self.clock.now_utc()
        device_id = DEVICES[letter]

        class Source:
            def read_system(self):
                return SystemObservation(
                    device_id=device_id,
                    start_time_raw="2026-12-19T10:00:00Z",
                    source_session_id="a" * 64,
                    observed_at=timestamp,
                    stream_anchor=StreamAnchor(
                        id=1, time_raw="2026-12-19T10:00:00Z", fingerprint="b" * 64
                    ),
                )

            def list_folders(self):
                if peers is None:
                    return []
                return [
                    FolderConfig(
                        syncthing_folder_id=folder_key,
                        label=label,
                        paused=letter == "a",
                        observed_at=timestamp,
                        mode=mode or ("sendreceive" if letter == "a" else "receiveonly"),
                        device_ids=tuple(DEVICES[peer] for peer in peers),
                    )
                ]

            def read_runtime(self, _folder_id):
                if runtime_error:
                    raise AdapterError(runtime_error)
                state, need_bytes, pull_errors = runtime
                return FolderRuntime(
                    state=state,
                    need_bytes=need_bytes,
                    pull_errors=pull_errors,
                    observed_at=timestamp,
                )

            def for_node(self, _node_id):
                return self

            def close(self):
                pass

        return Source()

    def observe(self, letter, peers, **options):
        source = self.adapter(letter, peers, **options)
        result = ObservationCollector(
            self.settings, self.database, self.clock, factory_provider=lambda: source
        ).observe(self.nodes[letter])
        assert result.cache_updated and not result.config_error
        with self.database.session() as session:
            return session.scalar(
                select(Folder.id).where(
                    Folder.node_id == self.nodes[letter],
                    Folder.syncthing_folder_id == options.get("folder_key", FOLDER),
                )
            )

    def topology(self, root, folder):
        result = read_topology(
            self.database, self.settings, self.clock.now_utc(), self.nodes[root], folder
        )
        return result, {member.device_id: member for member in result.participants}


@pytest.fixture
def realm():
    value = os.environ.get("SCC_COLLECTION_TEST_DATABASE_URL")
    if not value:
        pytest.skip("This test requires the private collection PostgreSQL cluster")
    url = make_url(value)
    if (
        os.environ.get("SCC_COLLECTION_TEST_PRIVATE_CLUSTER") != "a32-private-cluster"
        or url.drivername != "postgresql+psycopg"
        or url.host != "127.0.0.1"
        or url.database != "scc_a32_tests"
        or url.username != "scc_test"
        or url.port in {None, 5432}
    ):
        pytest.fail("A12 topology requires an owned private test database")

    settings = Settings(
        database_url=value,
        allowed_origins=[ORIGIN],
        session_secret="test-topology-private-signing-key",
        stale_after_seconds=60,
        connections={
            letter: ConnectionSettings(
                display_name=letter,
                base_url="http://127.0.0.1:49751",
                api_key="local-topology-key-canary",
                expected_device_id=DEVICES[letter],
                allow_commands=letter == "a",
            )
            for letter in "abcd"
        },
    )
    database = Database(settings)
    database.check_ready()
    with database.engine.begin() as connection:
        connection.execute(text("TRUNCATE " + ", ".join(Base.metadata.tables) + " CASCADE"))
    nodes = {letter: uuid4() for letter in settings.connections}
    with database.session() as session, session.begin():
        session.add_all(
            ManagedNode(
                id=node,
                display_name=letter,
                connection_ref=letter,
                syncthing_device_id=DEVICES[letter],
            )
            for letter, node in nodes.items()
        )
    try:
        yield Realm(database, settings, Clock(), nodes)
    finally:
        database.close()


def test_reciprocal_pair_is_distinct_from_an_independent_pair_and_an_unmanaged_peer(realm):
    alpha = realm.observe("a", "abe")
    beta = realm.observe("b", "ab", label="Other display name")
    gamma = realm.observe("c", "cd")
    delta = realm.observe("d", "cd")
    result, members = realm.topology("a", alpha)

    assert result.folder_id == alpha and result.syncthing_folder_id == FOLDER
    assert set(members) == {DEVICES[key] for key in "abe"}
    assert members[DEVICES["a"]].actual_paused is True
    assert members[DEVICES["a"]].allowed_actions == ("resume",)
    confirmed = members[DEVICES["b"]]
    assert (confirmed.relationship, confirmed.folder_id, confirmed.node_id) == (
        "confirmed",
        beta,
        realm.nodes["b"],
    )
    assert confirmed.mode == "receiveonly" and confirmed.need_bytes == 0
    assert not confirmed.allowed_actions and not confirmed.files_available
    unknown = members[DEVICES["e"]]
    assert unknown.relationship == "incomplete" and unknown.node_id is None and unknown.is_stale
    _, separate = realm.topology("c", gamma)
    assert set(separate) == {DEVICES["c"], DEVICES["d"]}
    assert separate[DEVICES["d"]].folder_id == delta

    with realm.database.session() as session, session.begin():
        session.add(SyncRule(folder_id=alpha, days_mask=127, start_time=time(8), end_time=time(12)))
    assert not realm.topology("a", alpha)[1][DEVICES["a"]].allowed_actions


def test_rename_unilateral_link_runtime_failure_and_disappearance_keep_uuid_and_history(realm):
    alpha = realm.observe("a", "ab")
    beta = realm.observe("b", "ab")
    realm.clock.current += timedelta(seconds=5)
    assert realm.observe("b", "b", label="Renamed", runtime_error="timeout") == beta
    _, members = realm.topology("a", alpha)
    ambiguous = members[DEVICES["b"]]
    assert ambiguous.relationship == "ambiguous" and ambiguous.folder_id == beta
    assert ambiguous.observation_age_seconds == 0
    assert ambiguous.runtime_error_code == "timeout" and ambiguous.need_bytes is None
    assert realm.topology("b", beta)[0].label == "Renamed"

    realm.clock.current += timedelta(seconds=5)
    assert realm.observe("b", None) == beta
    _, members = realm.topology("a", alpha)
    missing = members[DEVICES["b"]]
    assert missing.relationship == "incomplete" and missing.present is False
    assert missing.is_stale and missing.folder_id == beta
    with realm.database.session() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(StatusSnapshot)
                .where(StatusSnapshot.folder_id == beta)
            )
            == 4
        )

    del realm.settings.connections["a"]
    _, members = realm.topology("a", alpha)
    assert members[DEVICES["a"]].api_status == "unknown"
    assert members[DEVICES["a"]].is_stale and not members[DEVICES["a"]].allowed_actions


def login(client):
    response = client.post(
        "/api/auth/login",
        headers={"Origin": ORIGIN},
        json={"login": "a12-admin", "password": "only-for-private-test-1234"},
    )
    assert response.status_code == 200


def test_registry_refresh_invalidates_topology_and_recovers_runtime_before_collection(realm):
    root = realm.observe("a", "ab")
    peer = realm.observe("b", "ab", runtime_error="timeout")
    previous = realm.topology("a", root)[1][DEVICES["b"]]
    assert previous.relationship == "confirmed" and previous.mode == "receiveonly"
    assert previous.runtime_error_code == "timeout" and previous.need_bytes is None

    realm.clock.current += timedelta(seconds=31)
    source = realm.adapter("b", "b", mode="sendonly", runtime=("syncing", 42, 1))
    create_administrator(realm.database, "a12-admin", "only-for-private-test-1234")
    with TestClient(
        create_app(realm.settings, database=realm.database, clock=realm.clock, adapters=source),
        base_url=ORIGIN,
    ) as client:
        login(client)
        response = client.get(f"/api/nodes/{realm.nodes['b']}/folders")
        assert response.status_code == 200
        (observed,) = response.json()["items"]
        assert observed["id"] == str(peer) and observed["need_bytes"] == 42

        refreshed = realm.topology("a", root)[1][DEVICES["b"]]
        assert refreshed.folder_id == peer and refreshed.relationship == "incomplete"
        assert refreshed.is_stale and refreshed.mode is None
        assert refreshed.config_observed_at > refreshed.topology_observed_at
        assert refreshed.runtime_observed_at == realm.clock.now_utc()
        assert (refreshed.runtime_state, refreshed.need_bytes, refreshed.pull_errors) == (
            "syncing",
            42,
            1,
        )
        assert refreshed.runtime_error_code is None

    realm.clock.current += timedelta(seconds=1)
    assert realm.observe("b", "b", mode="sendonly") == peer
    seen = realm.topology("a", root)[1][DEVICES["b"]]
    assert seen.relationship == "ambiguous" and not seen.is_stale
    assert seen.mode == "sendonly"


def test_registry_timeout_hides_last_known_queue_before_collection(realm):
    root = realm.observe("a", "ab")
    peer = realm.observe("b", "ab")
    previous = realm.topology("a", root)[1][DEVICES["b"]]
    assert (previous.runtime_state, previous.need_bytes, previous.pull_errors) == ("idle", 0, 0)
    assert previous.runtime_error_code is None

    realm.clock.current += timedelta(seconds=31)
    source = realm.adapter("b", "ab", runtime_error="timeout")
    create_administrator(realm.database, "a12-admin", "only-for-private-test-1234")
    with TestClient(
        create_app(realm.settings, database=realm.database, clock=realm.clock, adapters=source),
        base_url=ORIGIN,
    ) as client:
        login(client)
        response = client.get(f"/api/nodes/{realm.nodes['b']}/folders")
        assert response.status_code == 200
        (observed,) = response.json()["items"]
        assert observed["id"] == str(peer) and observed["need_bytes"] == 0

        refreshed = realm.topology("a", root)[1][DEVICES["b"]]
        assert refreshed.folder_id == peer and refreshed.relationship == "incomplete"
        assert refreshed.config_observed_at == realm.clock.now_utc()
        assert refreshed.runtime_observed_at == previous.runtime_observed_at
        assert refreshed.runtime_state is refreshed.need_bytes is refreshed.pull_errors is None
        assert refreshed.runtime_error_code is None

    realm.clock.current += timedelta(seconds=1)
    assert realm.observe("b", "ab", runtime_error="timeout") == peer
    seen = realm.topology("a", root)[1][DEVICES["b"]]
    assert seen.runtime_state is seen.need_bytes is seen.pull_errors is None
    assert seen.runtime_error_code == "timeout"


@pytest.mark.parametrize("enabled", [False, True])
def test_files_availability_matches_the_enabled_profile_and_exact_copy(realm, tmp_path, enabled):
    realm.settings.connections["demo-a"] = realm.settings.connections["a"]
    with realm.database.session() as session, session.begin():
        session.get(ManagedNode, realm.nodes["a"]).connection_ref = "demo-a"

    root = realm.observe("a", "ab", folder_key="scc-defense")
    peer = realm.observe("b", "ab", folder_key="scc-defense")
    create_administrator(realm.database, "a12-admin", "only-for-private-test-1234")
    routers = [demo_router(tmp_path)] if enabled else []
    with TestClient(
        create_app(realm.settings, database=realm.database, clock=realm.clock, routers=routers),
        base_url=ORIGIN,
    ) as client:
        login(client)
        target = client.get("/api/demo-files/target")
        assert target.status_code == (200 if enabled else 404)
        if enabled:
            assert target.json()["folder_id"] == str(root)
        route = f"/api/topology/nodes/{realm.nodes['a']}/folders/{root}"
        response = client.get(route)
        assert response.status_code == 200
        assert {p["folder_id"]: p["files_available"] for p in response.json()["participants"]} == {
            str(root): enabled,
            str(peer): False,
        }
        if enabled:
            with realm.database.session() as session, session.begin():
                session.get(Folder, root).present = False
            assert client.get("/api/demo-files/target").status_code == 503
            previous = client.get(route).json()["participants"][0]
            assert previous["files_available"] is False


def test_api_is_private_and_validates_the_uuid_pair(realm):
    root = realm.observe("a", "ab")
    peer = realm.observe("b", "ab")
    create_administrator(realm.database, "a12-admin", "only-for-private-test-1234")
    with TestClient(
        create_app(realm.settings, database=realm.database, clock=realm.clock), base_url=ORIGIN
    ) as client:
        route = f"/api/topology/nodes/{realm.nodes['a']}/folders/{root}"
        assert client.get(route).status_code == 401
        login(client)
        data = client.get(route)
        assert data.status_code == 200 and data.headers["cache-control"] == "no-store"
        assert {item["folder_id"] for item in data.json()["participants"]} == {str(root), str(peer)}
        assert client.get(route.replace(str(root), str(peer))).status_code == 404
        assert client.get(route.replace(str(root), "bad-uuid")).status_code == 422
        assert "local-topology-key-canary" not in data.text
        assert "49751" not in data.text
