"""Owned PostgreSQL and the production worker loop used by A14."""

import importlib.util
import os
from pathlib import Path

import pytest
from app.config import Settings
from app.db import Database
from sqlalchemy import text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="session")
def worker_runtime():
    spec = importlib.util.spec_from_file_location(
        "a14_runtime", ROOT / "deploy/compose/image/runtime.py"
    )
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    return runtime


@pytest.fixture
def private_database():
    cluster = os.environ.get("SCC_A14_PRIVATE_CLUSTER")
    if not cluster:
        pytest.skip("Run scripts/check_real_pilot.py for the private PostgreSQL measurements")
    settings = Settings(_env_file=None, db_pool_size=5)
    assert settings.database_url is not None
    address = make_url(settings.database_url.get_secret_value())
    assert (
        cluster.startswith("scc-a14-pg-")
        and address.drivername == "postgresql+psycopg"
        and address.host == "127.0.0.1"
        and address.port not in {None, 5432}
        and address.database == "scc_a14_pilot"
        and address.username == "scc_test"
    ), "A14 requires its private cluster"
    database = Database(settings)
    try:
        database.check_ready()
        with database.engine.begin() as connection:
            row = connection.execute(
                text("SELECT current_setting('data_directory'), current_database()")
            ).one()
            assert Path(row[0]).parent.name == cluster and row[1] == "scc_a14_pilot"
            connection.execute(text("TRUNCATE app_users, managed_nodes CASCADE"))
        yield database
    finally:
        database.close()
