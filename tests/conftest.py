import app.settings  # noqa: F401  (must be the first import: sets strict msgpack before langgraph loads)

import psycopg
import pytest

from app import db


@pytest.fixture(scope="session")
def postgres_up():
    """Skips the test with a reason if the admin connection cannot be made."""
    try:
        kwargs = {**db._connection_kwargs("POSTGRES_USER", "POSTGRES_PASSWORD"), "connect_timeout": 3}
        with psycopg.connect(**kwargs):
            pass
    except Exception as exc:  # any failure means the database is not usable here
        pytest.skip(f"PostgreSQL is not reachable ({type(exc).__name__}); start the server to run DB tests")


@pytest.fixture(scope="session", autouse=True)
def _close_pools_at_end():
    yield
    db.close_pools()
