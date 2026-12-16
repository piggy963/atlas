from pathlib import Path

import pytest

from atlas.config import load_registry
from atlas.db import connect, migrate, sync_registry

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def registry():
    return load_registry(ROOT / "tests/fixtures/legacy_registry.toml")


@pytest.fixture
def connection(tmp_path, registry):
    connection = connect(tmp_path / "test.sqlite")
    migrate(connection)
    sync_registry(connection, registry)
    yield connection
    connection.close()


@pytest.fixture
def lab_source(registry):
    return registry.sources[0].model_copy(update={"min_records": 1, "access_reviewed": False})


@pytest.fixture
def pi_source(registry):
    return registry.sources[1].model_copy(update={"access_reviewed": False})


@pytest.fixture
def fixtures():
    return ROOT / "tests/fixtures"
