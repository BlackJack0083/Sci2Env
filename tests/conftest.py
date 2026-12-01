"""Use a temporary database and blob store for workflow tests."""

import os
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
import pytest

_store = TemporaryDirectory(prefix="science-env-test-")
os.environ["SCIENCE_ENV_DATA"] = _store.name

from backend.app import app


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client
