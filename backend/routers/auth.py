import hashlib
import secrets
import jwt
import pyotp
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError
from backend.database import get_db
from backend.models import User, PasswordResetToken, EmailVerificationToken, Resume, Optimization, JobDescription
from backend.config import APP_BASE_URL, JWT_SECRET, JWT_ALGORITHM
from backend.services.email_validation.email_validator import validate_email
from backend.auth import hash_password, verify_password, create_token
from backend.deps import get_current_user, audit, client_ip
from backend.rate_limit import limiter
from backend.config import RATE_LIMIT_AUTH

router = APIRouter(prefix="/api/auth", tags=["auth"])


import re

class RegisterIn(BaseModel):
    email: str
    password: str
    name: str = ""


class LoginIn(BaseModel):
    email: str
    password: str


def _user_out(u: User, token: str):
    return {"id": u.id, "email": u.email, "name": u.name, "plan": u.plan, "token": token}


def _validate_password(password: str) -> str | None:
    """Return an error message if password is weak, else None."""
    if len(password) < 8:
        return "Password must be at least 8 characters long."
    if not re.search(r"[A-Z]", password):
        return "Password must contain at least one uppercase letter."
    if not re.search(r"[a-z]", password):
        return "Password must contain at least one lowercase letter."
    if not re.search(r"\d", password):
        return "Password must contain at least one number."
    return None


@router.post("/register")
@limiter.limit(RATE_LIMIT_AUTH)
def register(request: Request, data: RegisterIn, db: Session = Depends(get_db)):
    pw_error = _validate_password(data.password)
    if pw_error:
        raise HTTPException(400, pw_error)
    vr = validate_email(data.email, check_mx=True)
    if vr.status in ("invalid_email", "invalid_domain", "disposable_domain"):
        raise HTTPException(400, vr.message)
    email = vr.email
    existing = db.query(User).filter(User.email == email).first()
    if existing:
        raise HTTPException(400, "Email already registered")
    u = User(email=email, password_hash=hash_password(data.password), name=data.name.strip()[:120],
             account_type="individual", email_verified=False)
    db.add(u)
    db.commit()
    db.refresh(u)
    audit(db, u, "user.register", "user", u.id, ip=client_ip(request))

    # Send verification email
    raw = secrets.token_urlsafe(32)
    db.add(EmailVerificationToken(user_id=u.id, token_hash=_hash_token(raw), expires_at=datetime.utcnow() + timedelta(hours=24)))
    db.commit()
    link = f"{APP_BASE_URL}/?verify_token={raw}"
    print(f"[email-verify] {email}: {link}")
    sent = False
    smtp_configured = False
    try:
        from backend.services.email_service import send_verification_email, is_configured
        smtp_configured = is_configured()
        if smtp_configured:
            sent = send_verification_email(email, link)
    except Exception:
        pass
    resp = {"ok": True, "message": "Account created. Please verify your email before logging in.", "email": email}
    # Only expose dev_link when SMTP is NOT configured (dev mode)
    # Never expose verification links in production, even if SMTP fails
    if not smtp_configured:
        resp["dev_link"] = link
    elif not sent:
        resp["message"] = "Account created. Email delivery failed; please request a new verification link."
    return resp


@router.post("/login")
@limiter.limit(RATE_LIMIT_AUTH)
def login(request: Request, data: LoginIn, db: Session = Depends(get_db)):
    email = data.email.lower().strip()
    u = db.query(User).filter(User.email == email).first()
    if not u or not verify_password(data.password, u.password_hash):
        audit(db, None, "user.login_failed", "user", None, metadata={"email": email}, ip=client_ip(request))
        raise HTTPException(401, "Invalid email or password")
    if u.is_suspended:
        raise HTTPException(403, "Account suspended")
    if not u.email_verified:
        raise HTTPException(403, "Email not verified. Please check your inbox or request a new verification link.")
    if u.mfa_enabled:
        # issue a short-lived MFA token via a separate lightweight JWT
        import jwt as _jwt
        mfa_payload = {"sub": str(u.id), "scope": "mfa", "exp": datetime.utcnow() + timedelta(minutes=5)}
        mfa_tok = _jwt.encode(mfa_payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
        return {"mfa_required": True, "mfa_token": mfa_tok, "email": u.email}
    u.last_login_at = datetime.utcnow()
    db.commit()
    audit(db, u, "user.login", "user", u.id, ip=client_ip(request))
    token = create_token(u.id, u.email)
    return _user_out(u, token)


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    return {"id": user.id, "email": user.email, "name": user.name, "plan": user.plan, "role": user.role, "email_verified": user.email_verified, "account_type": user.account_type}


@router.get("/account/export")
def export_account(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    resumes = db.query(Resume).filter(Resume.user_id == user.id).all()
    opts = db.query(Optimization).filter(Optimization.user_id == user.id).all()
    jds = db.query(JobDescription).filter(JobDescription.user_id == user.id).all()
    return {
        "user": {"id": user.id, "email": user.email, "name": user.name, "plan": user.plan, "created_at": user.created_at.isoformat()},
        "resumes": [{"id": r.id, "title": r.title, "content": r.content, "created_at": r.created_at.isoformat()} for r in resumes],
        "job_descriptions": [{"id": j.id, "title": j.title, "content": j.content, "created_at": j.created_at.isoformat()} for j in jds],
        "optimizations": [{"id": o.id, "ats_score": o.ats_score, "analysis": o.analysis, "tailored_resume": o.tailored_resume,
                           "cover_letter": o.cover_letter, "created_at": o.created_at.isoformat()} for o in opts],
    }


@router.delete("/account")
def delete_account(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # cascade delete via ORM relationships
    db.delete(user)
    db.commit()
    return {"ok": True, "message": "Account deleted."}


class ForgotIn(BaseModel):
    email: str


class ResetIn(BaseModel):
    token: str
    new_password: str


class VerifyIn(BaseModel):
    token: str


def _hash_token(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


@router.post("/forgot-password")
@limiter.limit("3/minute")
def forgot_password(request: Request, data: ForgotIn, db: Session = Depends(get_db)):
    email = data.email.lower().strip()
    u = db.query(User).filter(User.email == email).first()
    # Always respond success to avoid email enumeration
    link = None
    if u:
        raw = secrets.token_urlsafe(32)
        db.add(PasswordResetToken(user_id=u.id, token_hash=_hash_token(raw), expires_at=datetime.utcnow() + timedelta(hours=1)))
        db.commit()
        link = f"{APP_BASE_URL}/?reset_token={raw}"
        print(f"[password-reset] {email}: {link}")
    sent = False
    smtp_configured = False
    if link:
        try:
            from backend.services.email_service import send_password_reset_email, is_configured
            smtp_configured = is_configured()
            if smtp_configured:
                sent = send_password_reset_email(email, link)
        except Exception:
            pass
    resp = {"ok": True, "message": "If the email exists, a reset link has been sent."}
    if link and not smtp_configured:
        resp["dev_link"] = link
    return resp


@router.post("/reset-password")
@limiter.limit("5/minute")
def reset_password(request: Request, data: ResetIn, db: Session = Depends(get_db)):
    if len(data.new_password) < 6:
        raise HTTPException(400, "Password must be at least 6 characters")
    th = _hash_token(data.token)
    rec = db.query(PasswordResetToken).filter(PasswordResetToken.token_hash == th, PasswordResetToken.used == False).first()
    if not rec or rec.expires_at < datetime.utcnow():
        raise HTTPException(400, "Invalid or expired token")
    u = db.query(User).filter(User.id == rec.user_id).first()
    if not u:
        raise HTTPException(400, "Invalid token")
    u.password_hash = hash_password(data.new_password)
    rec.used = True
    db.commit()
    return {"ok": True, "message": "Password updated."}


@router.post("/request-verification")
@limiter.limit("3/minute")
def request_verification(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not user.email:
        raise HTTPException(400, "No email address on this account.")
    if user.email_verified:
        return {"ok": True, "message": "Already verified."}
    # Invalidate all previous unused verification tokens for this user
    db.query(EmailVerificationToken).filter(
        EmailVerificationToken.user_id == user.id,
        EmailVerificationToken.used == False
    ).update({"used": True})
    raw = secrets.token_urlsafe(32)
    db.add(EmailVerificationToken(user_id=user.id, token_hash=_hash_token(raw), expires_at=datetime.utcnow() + timedelta(hours=24)))
    db.commit()
    link = f"{APP_BASE_URL}/?verify_token={raw}"
    print(f"[email-verify] {user.email}: {link}")
    sent = False
    smtp_configured = False
    try:
        from backend.services.email_service import send_verification_email, is_configured
        smtp_configured = is_configured()
        if smtp_configured:
            sent = send_verification_email(user.email, link)
    except Exception:
        pass
    resp = {"ok": True, "message": "Verification link sent."}
    if not smtp_configured:
        resp["dev_link"] = link
    return resp


@router.post("/verify-email")
@limiter.limit("10/minute")
def verify_email(request: Request, data: VerifyIn, db: Session = Depends(get_db)):
    th = _hash_token(data.token)
    # Atomic conditional consumption in a SINGLE transaction. Only one concurrent
    # request can flip used False->True for a matching, unexpired token hash; every
    # other request sees 0 affected rows. Token match + used=False + unexpired are
    # all enforced in the UPDATE's WHERE clause (no read-then-write race).
    try:
        result = db.query(EmailVerificationToken).filter(
            EmailVerificationToken.token_hash == th,
            EmailVerificationToken.used == False,
            EmailVerificationToken.expires_at > datetime.utcnow()
        ).update({"used": True}, synchronize_session=False)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(400, "Invalid or expired token")
    if not result:
        # No token row was successfully consumed -> invalid / expired / already used.
        db.rollback()
        raise HTTPException(400, "Invalid or expired token")
    # We now hold the row; retrieve it to find the user (same transaction).
    rec = db.query(EmailVerificationToken).filter(EmailVerificationToken.token_hash == th).first()
    u = db.query(User).filter(User.id == rec.user_id).first() if rec and rec.user_id else None
    if not rec or not u:
        db.rollback()  # un-consume; nothing is committed
        raise HTTPException(400, "Invalid token")
    # Set user verified in the SAME transaction as the token consumption.
    u.email_verified = True
    try:
        db.commit()  # commits BOTH used=true and email_verified=true atomically
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(400, "Invalid or expired token")
    return {"ok": True, "message": "Email verified."}


# ---------- MFA (TOTP) ----------
class MfaCodeIn(BaseModel):
    code: str


class MfaCompleteIn(BaseModel):
    mfa_token: str
    code: str


@router.post("/mfa/setup")
def mfa_setup(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    secret = pyotp.random_base32()
    user.mfa_secret = secret
    user.mfa_enabled = False
    db.commit()
    return {"secret": secret, "otpauth_uri": pyotp.totp.TOTP(secret).provisioning_uri(name=user.email or user.username or "user", issuer_name="ResumeForge AI")}


@router.post("/mfa/verify")
def mfa_verify(data: MfaCodeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not user.mfa_secret:
        raise HTTPException(400, "MFA not set up")
    totp = pyotp.TOTP(user.mfa_secret)
    if not totp.verify(data.code, valid_window=1):
        raise HTTPException(400, "Invalid code")
    user.mfa_enabled = True
    db.commit()
    return {"ok": True, "message": "MFA enabled."}


@router.post("/mfa/disable")
def mfa_disable(data: MfaCodeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not user.mfa_enabled:
        raise HTTPException(400, "MFA not enabled")
    if not user.mfa_secret or not pyotp.TOTP(user.mfa_secret).verify(data.code, valid_window=1):
        raise HTTPException(400, "Invalid code")
    user.mfa_enabled = False
    user.mfa_secret = None
    db.commit()
    return {"ok": True, "message": "MFA disabled."}


@router.post("/mfa/complete")
def mfa_complete(data: MfaCompleteIn, db: Session = Depends(get_db)):
    try:
        payload = jwt.decode(data.mfa_token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except Exception:
        raise HTTPException(401, "Invalid or expired MFA token")
    if payload.get("scope") != "mfa":
        raise HTTPException(401, "Invalid MFA token")
    user = db.query(User).filter(User.id == int(payload["sub"])).first()
    if not user or not user.mfa_enabled or not user.mfa_secret:
        raise HTTPException(401, "Invalid MFA state")
    if not pyotp.TOTP(user.mfa_secret).verify(data.code, valid_window=1):
        raise HTTPException(400, "Invalid code")
    user.last_login_at = datetime.utcnow()
    db.commit()
    token = create_token(user.id, user.email or user.username)
    return _user_out(user, token)
