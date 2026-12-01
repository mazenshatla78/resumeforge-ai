import os
import sys
import tempfile

# Use a temp sqlite db for tests
_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "test.db").replace("\\", "/")
os.environ["JWT_SECRET"] = "test-secret-key-for-tests-only"
os.environ["GROQ_API_KEY"] = ""
os.environ["ADMIN_BOOTSTRAP_SECRET"] = "test-bootstrap-secret"
os.environ["RATE_LIMIT_AUTH"] = "1000/minute"
os.environ["RATE_LIMIT_AI"] = "1000/minute"
os.environ["ALLOWED_ORIGINS"] = "http://testserver"
# Disable SMTP in tests (dev mode) so dev_link is returned
os.environ["SMTP_HOST"] = ""
os.environ["SMTP_PORT"] = ""
os.environ["SMTP_USER"] = ""
os.environ["SMTP_PASSWORD"] = ""

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.database import init_db, Base, engine
init_db()

import pytest
from fastapi.testclient import TestClient
from backend.main import app
from backend.rate_limit import limiter


@pytest.fixture(autouse=True)
def _reset_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    # Reset rate-limiter state between tests so added verification tests
    # don't trip per-minute limits in a full-suite run.
    limiter.reset()
    yield


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def auth_headers(client):
    r = client.post("/api/auth/register", json={"email": "user@test.com", "password": "Password123", "name": "User"})
    assert r.status_code == 200
    # Verify email via dev_link
    dev_link = r.json().get("dev_link", "")
    if dev_link:
        token = dev_link.split("verify_token=")[-1]
        client.post("/api/auth/verify-email", json={"token": token})
    # Login
    r2 = client.post("/api/auth/login", json={"email": "user@test.com", "password": "Password123"})
    assert r2.status_code == 200
    token = r2.json()["token"]
    return {"Authorization": f"Bearer {token}"}, r2.json()


@pytest.fixture
def second_user(client):
    r = client.post("/api/auth/register", json={"email": "other@test.com", "password": "Password123", "name": "Other"})
    assert r.status_code == 200
    dev_link = r.json().get("dev_link", "")
    if dev_link:
        token = dev_link.split("verify_token=")[-1]
        client.post("/api/auth/verify-email", json={"token": token})
    r2 = client.post("/api/auth/login", json={"email": "other@test.com", "password": "Password123"})
    assert r2.status_code == 200
    return {"Authorization": f"Bearer {r2.json()['token']}"}, r2.json()
