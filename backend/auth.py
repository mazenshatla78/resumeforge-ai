import jwt
from datetime import datetime, timedelta
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from backend.config import JWT_SECRET, JWT_ALGORITHM, JWT_EXPIRE_MINUTES

_ph = PasswordHasher()  # Argon2id by default

# Optional legacy bcrypt support (for pre-migration password hashes)
try:
    import bcrypt as _bcrypt
    _HAS_BCRYPT = True
except ImportError:
    _bcrypt = None
    _HAS_BCRYPT = False


def create_token(user_id: int, email: str) -> str:
    payload = {
        "sub": str(user_id),
        "email": email,
        "exp": datetime.utcnow() + timedelta(minutes=JWT_EXPIRE_MINUTES),
        "iat": datetime.utcnow(),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    if not hashed:
        return False
    # Argon2id
    if hashed.startswith("$argon2"):
        try:
            _ph.verify(hashed, password)
            return True
        except VerifyMismatchError:
            return False
        except Exception:
            return False
    # Legacy bcrypt (only if bcrypt is installed)
    if _HAS_BCRYPT and hashed.startswith("$2"):
        try:
            return _bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
        except Exception:
            return False
    return False


def needs_rehash(hashed: str) -> bool:
    if hashed.startswith("$argon2"):
        try:
            return _ph.check_needs_rehash(hashed)
        except Exception:
            return False
    # bcrypt hash -> needs rehash to argon2 (if bcrypt available)
    if hashed.startswith("$2"):
        return True
    return True  # unknown -> rehash
