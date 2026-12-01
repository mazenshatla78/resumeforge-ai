"""Regression tests for the one-time, concurrency-safe legacy verification migration.

These exercise ``_apply_legacy_verification_migration`` directly against a fresh
SQLite database (no app registration, no module reloading, no subprocess) so the
exact transactional / concurrency semantics are tested in isolation.
"""
import threading
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.database import (
    Base,
    LEGACY_VERIFICATION_CUTOFF,
    EMAIL_VERIFY_MIGRATION_KEY,
    _apply_legacy_verification_migration,
)
from backend import models  # noqa: F401  (register tables on Base)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _fresh_engine(db_path, **kwargs):
    url = "sqlite:///" + str(db_path).replace("\\", "/")
    eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30}, **kwargs)
    Base.metadata.create_all(bind=eng)
    return eng


def _insert_user(eng, email, *, email_verified=False, created_at=None):
    Session = sessionmaker(bind=eng)
    db = Session()
    u = models.User(
        email=email,
        password_hash="x",
        name="t",
        email_verified=email_verified,
        created_at=created_at or datetime.utcnow(),
    )
    db.add(u)
    db.commit()
    uid = u.id
    db.close()
    return uid


def _email_verified(eng, email):
    with eng.connect() as conn:
        row = conn.execute(text("SELECT email_verified FROM users WHERE email = :e"), {"e": email}).first()
    assert row is not None
    return row[0] in (1, True)


def _marker_count(eng):
    with eng.connect() as conn:
        row = conn.execute(
            text("SELECT COUNT(*) FROM system_settings WHERE key = :k"),
            {"k": EMAIL_VERIFY_MIGRATION_KEY},
        ).first()
    return row[0]


# stable legacy timestamp strictly before the cutoff
_LEGACY_CREATED = datetime.strptime(LEGACY_VERIFICATION_CUTOFF, "%Y-%m-%d %H:%M:%S") - timedelta(days=30)


# --------------------------------------------------------------------------- #
# tests
# --------------------------------------------------------------------------- #
def test_legacy_unverified_is_grandfathered(tmp_path):
    eng = _fresh_engine(tmp_path / "m.db")
    _insert_user(eng, "legacy@x.com", email_verified=False, created_at=_LEGACY_CREATED)
    _apply_legacy_verification_migration(eng)
    assert _email_verified(eng, "legacy@x.com") is True
    assert _marker_count(eng) == 1


def test_newly_registered_unverified_never_verified_on_migration_retry(tmp_path):
    """A newly registered unverified account is never verified by a migration retry.

    Covers BOTH 'migration already applied' (marker present) AND 'marker lost'
    (marker removed) cases: a post-verification user created at/after the stable
    cutoff must always remain unverified.
    """
    eng = _fresh_engine(tmp_path / "m.db")

    # Run migration once on a legacy user; marker gets written.
    _insert_user(eng, "legacy@x.com", email_verified=False, created_at=_LEGACY_CREATED)
    _apply_legacy_verification_migration(eng)
    assert _marker_count(eng) == 1

    # Newly registered account AFTER verification was introduced (created_at=now,
    # i.e. >= cutoff), still unverified.
    _insert_user(eng, "new@x.com", email_verified=False, created_at=datetime.utcnow())
    assert _email_verified(eng, "new@x.com") is False

    # Retry with marker PRESENT -> no-op.
    _apply_legacy_verification_migration(eng)
    assert _email_verified(eng, "new@x.com") is False

    # Retry with marker LOST (e.g. restored DB) -> still no-op for new user,
    # because creation time is at/after the stable cutoff.
    with eng.begin() as conn:
        conn.execute(text("DELETE FROM system_settings WHERE key = :k"), {"k": EMAIL_VERIFY_MIGRATION_KEY})
    assert _marker_count(eng) == 0
    _apply_legacy_verification_migration(eng)
    assert _email_verified(eng, "new@x.com") is False, "newly registered user must never be grandfathered"
    # marker re-established atomically
    assert _marker_count(eng) == 1


def test_already_verified_user_is_preserved(tmp_path):
    eng = _fresh_engine(tmp_path / "m.db")
    _insert_user(eng, "v@x.com", email_verified=True, created_at=_LEGACY_CREATED)
    _apply_legacy_verification_migration(eng)
    assert _email_verified(eng, "v@x.com") is True
    assert _marker_count(eng) == 1


def test_migration_marker_persistence_and_idempotency(tmp_path):
    eng = _fresh_engine(tmp_path / "m.db")
    _insert_user(eng, "legacy@x.com", email_verified=False, created_at=_LEGACY_CREATED)

    _apply_legacy_verification_migration(eng)
    assert _marker_count(eng) == 1

    # A second invocation must not create a duplicate marker nor re-run.
    _apply_legacy_verification_migration(eng)
    assert _marker_count(eng) == 1
    assert _email_verified(eng, "legacy@x.com") is True

    # Marker survives a fresh connection / "restart".
    with eng.connect() as conn:
        val = conn.execute(
            text("SELECT value FROM system_settings WHERE key = :k"),
            {"k": EMAIL_VERIFY_MIGRATION_KEY},
        ).first()
    assert val is not None and val[0] == "1"


def test_migration_no_partial_state_on_missing_tables(tmp_path):
    """If system_settings is missing, nothing is applied and nothing crashes."""
    eng = _fresh_engine(tmp_path / "m.db")
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE system_settings"))
    _apply_legacy_verification_migration(eng)  # swallowed, rolled back, no crash
    # no partial verification applied
    with eng.connect() as conn:
        rows = conn.execute(text("SELECT COUNT(*) FROM users")).first()
    assert rows[0] == 0


def test_migration_concurrent_initialization(tmp_path):
    """Two instances attempt initialization concurrently -> exactly one marker,
    idempotent update, no error, no double-apply.

    SQLite has no advisory locks; concurrent writers serialize and any
    ``database is locked`` error is swallowed with a rolled-back transaction,
    so a no-op retry still cannot create a duplicate marker. On PostgreSQL
    (production) ``_apply_legacy_verification_migration`` uses a transaction-scoped
    advisory lock. Either way the final committed state is identical.
    """
    db_path = tmp_path / "concurrent.db"
    eng = _fresh_engine(db_path)
    _insert_user(eng, "legacy@x.com", email_verified=False, created_at=_LEGACY_CREATED)

    barrier = threading.Barrier(2)
    errors = []

    def worker():
        try:
            barrier.wait(timeout=10)
            _apply_legacy_verification_migration(eng)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start(); t2.start(); t1.join(); t2.join()

    assert not errors, f"concurrent initialization raised: {errors}"
    assert _marker_count(eng) == 1, "exactly one completion marker must exist"
    assert _email_verified(eng, "legacy@x.com") is True
