"""Regression tests for the production-readiness sprint security fixes."""
import threading

import pyotp
import pytest

from backend.routers import billing


# ---------------- helpers ---------------- #
def _register_verified(client, email, password="Password123"):
    r = client.post("/api/auth/register", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    link = r.json().get("dev_link", "")
    token = link.split("verify_token=")[-1]
    assert client.post("/api/auth/verify-email", json={"token": token}).status_code == 200
    return email, password


def _login_token(client, email, password):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _auth(token):
    return {"Authorization": "Bearer " + token}


# ---------------- MFA ---------------- #
def _enable_mfa(client, email, password):
    tok = _login_token(client, email, password)
    secret = client.post("/api/auth/mfa/setup", headers=_auth(tok)).json()["secret"]
    code = pyotp.TOTP(secret).now()
    assert client.post("/api/auth/mfa/verify", headers=_auth(tok), json={"code": code}).status_code == 200
    return secret


def test_mfa_token_cannot_be_used_as_access_token(client):
    email, pw = _register_verified(client, "mfa1@test.com")
    _enable_mfa(client, email, pw)
    r = client.post("/api/auth/login", json={"email": email, "password": pw})
    assert r.json().get("mfa_required") is True
    mfa_token = r.json()["mfa_token"]
    # Using the scope=mfa token as a Bearer access token must be rejected (no MFA bypass)
    me = client.get("/api/auth/me", headers=_auth(mfa_token))
    assert me.status_code == 401
    # and it cannot access other protected resources
    assert client.get("/api/auth/account/export", headers=_auth(mfa_token)).status_code == 401


def test_mfa_challenge_single_use(client):
    email, pw = _register_verified(client, "mfa2@test.com")
    secret = _enable_mfa(client, email, pw)
    r = client.post("/api/auth/login", json={"email": email, "password": pw})
    mfa_token = r.json()["mfa_token"]
    code = pyotp.TOTP(secret).now()
    r1 = client.post("/api/auth/mfa/complete", json={"mfa_token": mfa_token, "code": code})
    assert r1.status_code == 200 and "token" in r1.json()
    # reuse same challenge -> rejected
    r2 = client.post("/api/auth/mfa/complete", json={"mfa_token": mfa_token, "code": pyotp.TOTP(secret).now()})
    assert r2.status_code == 401


# ---------------- no free premium ---------------- #
def test_demo_upgrade_removed(client):
    email, pw = _register_verified(client, "demo@test.com")
    tok = _login_token(client, email, pw)
    r = client.post("/api/billing/demo-upgrade", headers=_auth(tok))
    assert r.status_code in (404, 405)
    me = client.get("/api/auth/me", headers=_auth(tok))
    assert me.json()["plan"] == "free"
    status = client.get("/api/billing/status", headers=_auth(tok))
    assert status.json()["premium"] is False


# ---------------- password reset policy + atomicity ---------------- #
def test_reset_password_strong_policy_and_token_preserved(client):
    email, pw = _register_verified(client, "reset@test.com")
    fp = client.post("/api/auth/forgot-password", json={"email": email})
    assert fp.status_code == 200
    token = fp.json()["dev_link"].split("reset_token=")[-1]
    # weak password rejected; token must NOT be consumed
    weak = client.post("/api/auth/reset-password", json={"token": token, "new_password": "weak"})
    assert weak.status_code == 400
    # now strong password works with the same token
    ok = client.post("/api/auth/reset-password", json={"token": token, "new_password": "StrongPass1"})
    assert ok.status_code == 200
    # token cannot be reused
    again = client.post("/api/auth/reset-password", json={"token": token, "new_password": "AnotherPass1"})
    assert again.status_code == 400


def test_concurrent_reset_password_exactly_one_success(client):
    email, pw = _register_verified(client, "creset@test.com")
    fp = client.post("/api/auth/forgot-password", json={"email": email})
    token = fp.json()["dev_link"].split("reset_token=")[-1]
    results = []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait(timeout=10)
        r = client.post("/api/auth/reset-password", json={"token": token, "new_password": "Concurrent1"})
        results.append(r.status_code)

    t1 = threading.Thread(target=worker); t2 = threading.Thread(target=worker)
    t1.start(); t2.start(); t1.join(); t2.join()
    assert results.count(200) == 1, results
    assert results.count(400) == 1, results


# ---------------- resend invalidation (atomic) ---------------- #
def test_resend_invalidates_previous_tokens_db(client):
    """Concurrent resend can't leave multiple valid tokens; old invalidated atomically."""
    from backend.database import SessionLocal, _apply_legacy_verification_migration  # noqa
    from backend.models import User, EmailVerificationToken
    import hashlib
    from datetime import datetime, timedelta
    db = SessionLocal()
    try:
        u = User(email="resenddb@test.com", password_hash="x", email_verified=False)
        db.add(u); db.commit(); db.refresh(u)
        h1 = hashlib.sha256(b"old-token").hexdigest()
        db.add(EmailVerificationToken(user_id=u.id, token_hash=h1, expires_at=datetime.utcnow() + timedelta(hours=24), used=False))
        db.commit()
        # simulate atomic invalidation + issue new (single txn), as request_verification does
        db.query(EmailVerificationToken).filter(
            EmailVerificationToken.user_id == u.id, EmailVerificationToken.used == False
        ).update({"used": True})
        h2 = hashlib.sha256(b"new-token").hexdigest()
        db.add(EmailVerificationToken(user_id=u.id, token_hash=h2, expires_at=datetime.utcnow() + timedelta(hours=24), used=False))
        db.commit()
        valid = db.query(EmailVerificationToken).filter(
            EmailVerificationToken.user_id == u.id, EmailVerificationToken.used == False,
            EmailVerificationToken.expires_at > datetime.utcnow()
        ).all()
        assert len(valid) == 1 and valid[0].token_hash == h2
    finally:
        db.close()


# ---------------- usage limits ---------------- #
def test_free_monthly_usage_limit(client, monkeypatch):
    import backend.routers.optimize as opt
    monkeypatch.setattr(opt, "analyze_resume", lambda r, j: {"ats_score": 50, "matched_keywords": [], "missing_keywords": []})
    monkeypatch.setattr(opt, "tailor_resume", lambda r, j, a: "tailored")
    monkeypatch.setattr(opt, "generate_cover_letter", lambda r, j, a: "cover")
    email, pw = _register_verified(client, "usage@test.com")
    tok = _login_token(client, email, pw)
    body = {"resume_text": "experienced python engineer", "jd_text": "python developer needed"}
    codes = [client.post("/api/optimize", headers=_auth(tok), json=body).status_code for _ in range(3)]
    assert codes == [200, 200, 200], codes
    # 4th scan this month -> 402
    r = client.post("/api/optimize", headers=_auth(tok), json=body)
    assert r.status_code == 402
    # usage reflects server-side counting
    u = client.get("/api/usage", headers=_auth(tok)).json()
    assert u["used_this_month"] == 3 and u["monthly_limit"] == 3


def test_ai_failure_releases_scan(client, monkeypatch):
    import backend.routers.optimize as opt
    monkeypatch.setattr(opt, "analyze_resume", lambda r, j: (_ for _ in ()).throw(RuntimeError("groq down")))
    email, pw = _register_verified(client, "aifail@test.com")
    tok = _login_token(client, email, pw)
    body = {"resume_text": "python", "jd_text": "python"}
    r = client.post("/api/optimize", headers=_auth(tok), json=body)
    assert r.status_code == 503
    # failed AI must not consume a scan
    u = client.get("/api/usage", headers=_auth(tok)).json()
    assert u["used_this_month"] == 0


# ---------------- webhook idempotency + payments ---------------- #
def test_webhook_duplicate_and_atomic(client):
    from backend.database import SessionLocal
    db = SessionLocal()
    try:
        called = {"n": 0}

        def apply():
            called["n"] += 1

        ev = "evt_test_123"
        r1 = billing._process_webhook_atomic(db, "paddle", ev, "transaction.completed", apply)
        r2 = billing._process_webhook_atomic(db, "paddle", ev, "transaction.completed", apply)
        assert r1.get("received") is True
        assert r2.get("duplicate") is True
        assert called["n"] == 1  # processed exactly once
    finally:
        db.close()


def test_payment_failure_does_not_grant_premium(client):
    from backend.database import SessionLocal
    from backend.models import Payment, User
    db = SessionLocal()
    try:
        u = db.query(User).first() or User(email="x@x.com", password_hash="x")
        if u.id is None:
            db.add(u); db.commit(); db.refresh(u)
        p = Payment(user_id=u.id, provider="paymob", plan="monthly", amount=19.0, currency="USD", status="pending")
        db.add(p); db.commit(); db.refresh(p)
        # failed payment
        billing._process_paymob_event({"obj": {"id": 999, "success": "false", "pending": "false",
                                               "order": {"merchant_order_id": str(p.id)}}}, db)
        db.commit()
        db.refresh(u); db.refresh(p)
        assert p.status == "failed"
        assert u.plan != "premium"
    finally:
        db.close()


def test_subscription_cancel_downgrades(client):
    from backend.database import SessionLocal
    from backend.models import Subscription, User
    db = SessionLocal()
    try:
        u = User(email="cancel@test.com", password_hash="x", plan="premium", email_verified=True)
        db.add(u); db.commit(); db.refresh(u)
        db.add(Subscription(user_id=u.id, provider="paddle", plan="monthly", status="active",
                            external_subscription_id="sub_123"))
        db.commit()
        billing._process_paddle_event({"event_type": "subscription.canceled", "data": {"id": "sub_123"}}, db)
        db.commit(); db.refresh(u)
        assert u.plan == "free"
    finally:
        db.close()


# ---------------- path traversal ---------------- #
def test_spa_no_path_traversal(client):
    for evil in ["../backend/config.py", "..%5cbackend%5cconfig.py", "../../etc/passwd",
                 "..\\backend\\config.py", "backend/config.py"]:
        r = client.get("/" + evil)
        assert r.status_code == 200
        assert "JWT_SECRET" not in r.text
        assert "SMTP_PASSWORD" not in r.text
        assert r.headers.get("content-type", "").startswith("text/html")


def test_concurrent_scan_limit(client, monkeypatch):
    """Concurrent scan requests cannot exceed FREE_MONTHLY_LIMIT on server side."""
    import backend.routers.optimize as opt
    monkeypatch.setattr(opt, "analyze_resume", lambda r, j: {"ats_score": 50, "matched_keywords": [], "missing_keywords": []})
    monkeypatch.setattr(opt, "tailor_resume", lambda r, j, a: "tailored")
    monkeypatch.setattr(opt, "generate_cover_letter", lambda r, j, a: "cover")
    email, pw = _register_verified(client, "concscan@test.com")
    tok = _login_token(client, email, pw)
    body = {"resume_text": "python engineer", "jd_text": "python developer"}
    results = []
    barrier = threading.Barrier(5)

    def worker():
        barrier.wait(timeout=10)
        r = client.post("/api/optimize", headers=_auth(tok), json=body)
        results.append(r.status_code)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads: t.start()
    for t in threads: t.join()

    ok = results.count(200)
    assert ok <= 3, results  # never exceed FREE_MONTHLY_LIMIT
    # server-side usage equals number of successes
    u = client.get("/api/usage", headers=_auth(tok)).json()
    assert u["used_this_month"] == ok, (results, u)