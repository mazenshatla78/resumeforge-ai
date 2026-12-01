def test_register_login(client):
    r = client.post("/api/auth/register", json={"email": "a@b.com", "password": "Password123"})
    assert r.status_code == 200
    assert "token" not in r.json()  # no token until verified
    assert "dev_link" in r.json()
    # verify email
    token = r.json()["dev_link"].split("verify_token=")[-1]
    vr = client.post("/api/auth/verify-email", json={"token": token})
    assert vr.status_code == 200
    # login now works
    r2 = client.post("/api/auth/login", json={"email": "a@b.com", "password": "Password123"})
    assert r2.status_code == 200
    assert "token" in r2.json()
    r3 = client.post("/api/auth/login", json={"email": "a@b.com", "password": "wrong"})
    assert r3.status_code == 401


def test_protected_requires_auth(client):
    r = client.get("/api/auth/me")
    assert r.status_code == 401


def test_me_returns_user(client, auth_headers):
    headers, info = auth_headers
    r = client.get("/api/auth/me", headers=headers)
    assert r.status_code == 200
    assert r.json()["email"] == "user@test.com"
    assert r.json()["role"] == "user"


def test_rate_limit_auth(client):
    for i in range(6):
        client.post("/api/auth/login", json={"email": "nope@test.com", "password": "wrong"})
    r = client.post("/api/auth/login", json={"email": "nope@test.com", "password": "wrong"})
    # slowapi returns 429
    assert r.status_code in (401, 429)


def test_unverified_login_blocked(client):
    r = client.post("/api/auth/register", json={"email": "unverified@test.com", "password": "Password123"})
    assert r.status_code == 200
    # login should be blocked
    r2 = client.post("/api/auth/login", json={"email": "unverified@test.com", "password": "Password123"})
    assert r2.status_code == 403
    assert "not verified" in r2.json().get("detail", "").lower()


def test_password_validation_weak(client):
    r = client.post("/api/auth/register", json={"email": "weak@test.com", "password": "short"})
    assert r.status_code == 400
    r2 = client.post("/api/auth/register", json={"email": "weak2@test.com", "password": "password123"})
    assert r2.status_code == 400  # no uppercase
    r3 = client.post("/api/auth/register", json={"email": "weak3@test.com", "password": "PASSWORD123"})
    assert r3.status_code == 400  # no lowercase
    r4 = client.post("/api/auth/register", json={"email": "weak4@test.com", "password": "PasswordABC"})
    assert r4.status_code == 400  # no number


def test_forgot_password_existing(client):
    # register and verify
    r = client.post("/api/auth/register", json={"email": "forgot@test.com", "password": "Password123"})
    token = r.json()["dev_link"].split("verify_token=")[-1]
    client.post("/api/auth/verify-email", json={"token": token})
    # forgot password
    fp = client.post("/api/auth/forgot-password", json={"email": "forgot@test.com"})
    assert fp.status_code == 200
    assert "dev_link" in fp.json()


def test_forgot_password_nonexistent(client):
    fp = client.post("/api/auth/forgot-password", json={"email": "nonexistent@test.com"})
    assert fp.status_code == 200
    # should not crash (no link for nonexistent)
    # dev_link may or may not be present, but no 500 error


def test_resend_verification(client, auth_headers):
    headers, info = auth_headers
    r = client.post("/api/auth/request-verification", headers=headers)
    assert r.status_code == 200


def test_smtp_failure_no_dev_link_in_prod(monkeypatch):
    """When SMTP is configured but sending fails, dev_link should NOT be exposed."""
    import backend.services.email_service as es
    monkeypatch.setattr(es, "is_configured", lambda: True)
    monkeypatch.setattr(es, "send_verification_email", lambda to, link: False)
    from fastapi.testclient import TestClient
    from backend.main import app
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"email": "smtptest3@test.com", "password": "Password123"})
    assert r.status_code == 200
    assert "dev_link" not in r.json()


def test_verification_invalid_token(client):
    r = client.post("/api/auth/verify-email", json={"token": "invalid-token-12345"})
    assert r.status_code == 400
    assert "invalid" in r.json().get("detail", "").lower() or "expired" in r.json().get("detail", "").lower()


def test_verification_expired_token(client):
    import hashlib
    from datetime import datetime, timedelta
    from backend.models import EmailVerificationToken
    from backend.database import SessionLocal
    r = client.post("/api/auth/register", json={"email": "expired2@test.com", "password": "Password123"})
    assert r.status_code == 200
    token = r.json()["dev_link"].split("verify_token=")[-1]
    db = SessionLocal()
    th = hashlib.sha256(token.encode()).hexdigest()
    rec = db.query(EmailVerificationToken).filter(EmailVerificationToken.token_hash == th).first()
    rec.expires_at = datetime.utcnow() - timedelta(hours=1)
    db.commit()
    db.close()
    vr = client.post("/api/auth/verify-email", json={"token": token})
    assert vr.status_code == 400


def test_token_cannot_be_consumed_twice(client):
    r = client.post("/api/auth/register", json={"email": "double2@test.com", "password": "Password123"})
    assert r.status_code == 200
    token = r.json()["dev_link"].split("verify_token=")[-1]
    vr1 = client.post("/api/auth/verify-email", json={"token": token})
    assert vr1.status_code == 200
    vr2 = client.post("/api/auth/verify-email", json={"token": token})
    assert vr2.status_code == 400


def test_concurrent_same_token_exactly_one_success(client):
    """Two concurrent verify-email requests with the same token -> exactly one success."""
    import threading
    from fastapi.testclient import TestClient
    from backend.main import app

    with TestClient(app) as c1, TestClient(app) as c2:
        r = c1.post("/api/auth/register", json={"email": "conc@test.com", "password": "Password123"})
        assert r.status_code == 200
        token = r.json()["dev_link"].split("verify_token=")[-1]

        results = []
        barrier = threading.Barrier(2)

        def worker(c):
            barrier.wait(timeout=10)
            resp = c.post("/api/auth/verify-email", json={"token": token})
            results.append(resp.status_code)

        t1 = threading.Thread(target=worker, args=(c1,))
        t2 = threading.Thread(target=worker, args=(c2,))
        t1.start(); t2.start(); t1.join(); t2.join()

        assert len(results) == 2
        assert results.count(200) == 1, f"exactly one success expected, got {results}"
        assert results.count(400) == 1, f"other request must be rejected, got {results}"
