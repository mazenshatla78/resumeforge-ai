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


def init_db():
    from backend import models  # noqa
    Base.metadata.create_all(bind=engine)
    # One-time data migration: mark PRE-EXISTING users as email-verified
    # (accounts created before verification was enforced).
    # Uses a database-based marker (system_settings table) so it persists across
    # restarts/redeployments and is safe under concurrent startup.
    # IMPORTANT: This only runs ONCE. After the first run, the marker prevents
    # re-execution, so newly registered (unverified) users are NOT affected.
    try:
        from sqlalchemy import text
        with engine.connect() as conn:
            # Check if migration was already applied (database-based marker)
            result = conn.execute(text("SELECT value FROM system_settings WHERE key = 'email_verify_migration_done'"))
            row = result.fetchone()
            if row is None:
                # Migration not yet run — mark existing unverified users as verified
                # (these are accounts created before verification was enforced)
                conn.execute(text("UPDATE users SET email_verified = 1 WHERE email_verified IS NULL OR email_verified = 0"))
                # Create the marker (INSERT OR IGNORE for concurrency safety)
                try:
                    conn.execute(text("INSERT INTO system_settings (key, value) VALUES ('email_verify_migration_done', '1')"))
                except Exception:
                    # Another instance may have inserted it; that's fine
                    pass
                conn.commit()
    except Exception:
        pass  # Ignore if table/column doesn't exist (fresh DB)
