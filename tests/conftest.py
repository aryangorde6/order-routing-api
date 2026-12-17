import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client(tmp_path):
    """The API on a fresh database seeded from the real sample CSVs."""
    with TestClient(create_app(db_path=tmp_path / "test.db")) as test_client:
        yield test_client
