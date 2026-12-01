import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base
from backend.config import DATABASE_URL

# Normalize database URL for driver compatibility
_db_url = DATABASE_URL
if _db_url.startswith("postgres://"):
    _db_url = _db_url.replace("postgres://", "postgresql+psycopg://", 1)
elif _db_url.startswith("postgresql://"):
    _db_url = _db_url.replace("postgresql://", "postgresql+psycopg://", 1)
elif _db_url.startswith("postgresql+psycopg2://"):
    _db_url = _db_url.replace("postgresql+psycopg2://", "postgresql+psycopg://", 1)

# Stable cutoff timestamp (naive UTC): accounts created strictly BEFORE this
# time are "legacy" (registered before email verification was enforced, see
# commit b8d1c4b) and are grandfathered as verified ONCE by this migration.
# Accounts created on or after this time (i.e. anyone registering after email
# verification was introduced, incl. concurrently/newly-registered users) are
# NEVER marked verified by this migration. ``created_at`` is stored as naive UTC
# (models default ``datetime.utcnow``). This constant must NEVER be changed
# after deployment, and newly registered users can never satisfy
# ``created_at < LEGACY_VERIFICATION_CUTOFF`` because they are created after
# verification was introduced.
LEGACY_VERIFICATION_CUTOFF = "2026-11-30 14:41:30"

# ensure sqlite parent dir exists
if _db_url.startswith("sqlite:///"):
    db_path = _db_url.replace("sqlite:///", "")
    db_dir = os.path.dirname(db_path)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)

_connect_args = {"check_same_thread": False} if _db_url.startswith("sqlite") else {}

# Supabase (and most hosted PostgreSQL) requires SSL
if _db_url.startswith("postgresql"):
    _connect_args["sslmode"] = "require"
    _connect_args["connect_timeout"] = 10

engine = create_engine(_db_url, connect_args=_connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Database-based completion marker for the one-time legacy verification migration.
EMAIL_VERIFY_MIGRATION_KEY = "email_verify_migration_done"

# Application-specific advisory-lock id (PostgreSQL) to serialize migration
# execution across concurrently-starting instances. Arbitrary, stable integer.
_EMAIL_VERIFY_MIGRATION_LOCK_KEY = 947_213_001


def init_db():
    from backend import models  # noqa
    Base.metadata.create_all(bind=engine)
    _apply_legacy_verification_migration(engine)


def _apply_legacy_verification_migration(target_engine):
    """One-time, concurrency-safe migration grandfathering LEGACY users as verified.

    SAFETY MODEL
    ------------
    * Never blindly verifies every unverified user. It only ever verifies users
      created strictly BEFORE the stable LEGACY_VERIFICATION_CUTOFF constant
      (accounts that existed before email verification was enforced). Users
      registered after email verification was introduced keep
      ``email_verified = 0`` and are never grandfathered, even if the marker is
      lost or the migration is retried.
    * Already-verified users are left untouched (only ``email_verified = 0`` /
      NULL rows are considered; verified rows are never changed).
    * Atomicity: the data UPDATE and the completion-marker INSERT run in ONE
      transaction (``engine.begin()``). Either both commit or neither does. A
      process crash / error rolls back, leaving no partial update and no marker,
      so a later retry starts from a clean state. Re-running is idempotent.
    * Concurrency: across multiple concurrently-starting instances (e.g. several
      Render replicas) execution is serialized. On PostgreSQL we take a
      transaction-scoped advisory lock (auto-released at commit/rollback) and
      RE-CHECK the marker after acquiring the lock. On SQLite writers are
      serialized. As a final guard the marker INSERT uses
      ``ON CONFLICT DO NOTHING`` / ``INSERT OR IGNORE`` so a duplicate marker
      can never be created and the second instance becomes a no-op.
    * Marker handling: if the marker is ABSENT, the (cutoff-limited) migration
      runs; if it is PRESENT, this is a no-op. The marker lives in the database
      (system_settings) and survives restarts/redeployments. Whether or not the
      marker is present in production, newly registered unverified users are
      never affected.

    Any error is swallowed (and the transaction rolled back) so application
    startup is not blocked; with no marker written it is safely retried next
    startup. Nothing here ever deletes data or resets verification state.
    """
    from sqlalchemy import text

    try:
        with target_engine.begin() as conn:  # one atomic transaction; rollback on error
            dialect = conn.dialect.name

            # Serialize concurrent instances (PostgreSQL advisory lock, xact-scoped).
            if dialect == "postgresql":
                conn.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_key)"),
                    {"lock_key": _EMAIL_VERIFY_MIGRATION_LOCK_KEY},
                )

            # Re-check the persistent marker AFTER acquiring the lock.
            already = conn.execute(
                text("SELECT 1 FROM system_settings WHERE key = :k"),
                {"k": EMAIL_VERIFY_MIGRATION_KEY},
            ).first()
            if already is not None:
                return  # marker present -> no-op

            # Grandfather ONLY legacy, currently-unverified users created strictly
            # before the stable cutoff. New users (created_at >= cutoff) are excluded;
            # already-verified users are untouched; NULL created_at is not verified.
            conn.execute(
                text(
                    "UPDATE users SET email_verified = 1 "
                    "WHERE (email_verified IS NULL OR email_verified = 0) "
                    "AND created_at IS NOT NULL AND created_at < :cutoff"
                ),
                {"cutoff": LEGACY_VERIFICATION_CUTOFF},
            )

            # Record completion atomically in the SAME transaction.
            if dialect == "postgresql":
                marker_sql = (
                    "INSERT INTO system_settings (key, value) "
                    "VALUES (:k, '1') ON CONFLICT DO NOTHING"
                )
            elif dialect == "sqlite":
                marker_sql = "INSERT OR IGNORE INTO system_settings (key, value) VALUES (:k, '1')"
            else:
                marker_sql = "INSERT INTO system_settings (key, value) VALUES (:k, '1')"
            conn.execute(text(marker_sql), {"k": EMAIL_VERIFY_MIGRATION_KEY})
    except Exception:
        # Transaction already rolled back; no partial update, no marker.
        # Safe to retry on next startup. Never block app startup.
        pass