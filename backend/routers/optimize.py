import json
from datetime import datetime, timedelta
import json
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import func, text
from sqlalchemy.exc import SQLAlchemyError
from backend.database import get_db
from backend.models import Optimization, UsageLog
from backend.deps import get_current_user, audit, client_ip
from backend.ai_service import analyze_resume, tailor_resume, generate_cover_letter, generate_interview_prep
from backend.config import FREE_MONTHLY_LIMIT, MAX_TEXT_CHARS, RATE_LIMIT_AI
from backend.payments import is_premium
from backend.rate_limit import limiter

router = APIRouter(prefix="/api", tags=["optimize"])


class OptimizeIn(BaseModel):
    resume_text: str
    jd_text: str
    resume_id: int | None = None
    jd_id: int | None = None
    include_cover_letter: bool = True
    include_interview_prep: bool = False
    title: str = ""


def _month_start() -> datetime:
    return datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _monthly_usage(user_id: int, db: Session) -> int:
    return db.query(func.count(UsageLog.id)).filter(
        UsageLog.user_id == user_id,
        UsageLog.action == "optimize",
        UsageLog.created_at >= _month_start(),
    ).scalar() or 0


_USAGE_LOCK_BASE = 430_000_000


_reserve_lock = __import__("threading").Lock()


def _reserve_usage(user, db: Session, premium: bool):
    """Atomically reserve one scan slot for this month; returns UsageLog or None.

    Server-side enforcement. Serializes per-user (PostgreSQL advisory lock for
    cross-instance; in-process lock for SQLite/single-process) AND re-checks
    usage while holding the lock, so concurrent requests cannot both pass the
    FREE_MONTHLY_LIMIT check. Reservation committed BEFORE any AI call; on AI
    failure caller un-reserves via _unreserve_usage. Reservations count toward usage.
    """
    start = _month_start()
    with _reserve_lock:  # in-process serialization (SQLite); PG advisory adds cross-instance
        try:
            if db.bind is not None and db.bind.dialect.name == "postgresql":
                db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _USAGE_LOCK_BASE + int(user.id)})
        except Exception:
            pass
        if not premium:
            used = db.query(func.count(UsageLog.id)).filter(
                UsageLog.user_id == user.id,
                UsageLog.action == "optimize",
                UsageLog.created_at >= start,
            ).scalar() or 0
            if used >= FREE_MONTHLY_LIMIT:
                db.rollback()
                return None
        u = UsageLog(user_id=user.id, action="optimize")
        db.add(u)
        try:
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise HTTPException(status_code=503, detail="Usage tracking temporarily unavailable. Please try again.")
        db.refresh(u)
        return u


def _unreserve_usage(usage, db: Session):
    """Remove a previously committed reservation (e.g. AI failure)."""
    try:
        if usage is not None:
            db.delete(usage)
            db.commit()
    except Exception:
        db.rollback()


@router.post("/optimize")
@limiter.limit(RATE_LIMIT_AI)
def optimize(request: Request, data: OptimizeIn, user=Depends(get_current_user), db: Session = Depends(get_db)):
    from backend.rate_limit import limiter as _l  # noqa
    if not data.resume_text.strip() or not data.jd_text.strip():
        raise HTTPException(400, "Resume and job description are required")
    resume_text = data.resume_text[:MAX_TEXT_CHARS]
    jd_text = data.jd_text[:MAX_TEXT_CHARS]

    premium = is_premium(db, user)

    # Interview prep is Premium-only; reject BEFORE reserving a scan.
    if data.include_interview_prep and not premium:
        raise HTTPException(402, "Interview prep is a Premium feature. Upgrade to unlock.")

    # Atomically reserve a scan slot (server-side usage enforcement under concurrency).
    usage = _reserve_usage(user, db, premium)
    if usage is None:
        raise HTTPException(402, f"Free plan limit reached ({FREE_MONTHLY_LIMIT}/month). Upgrade to Premium for unlimited optimizations.")

    try:
        analysis = analyze_resume(resume_text, jd_text)
        tailored = tailor_resume(resume_text, jd_text, analysis)
    except Exception as e:
        _unreserve_usage(usage, db)  # AI failed -> release the slot
        raise HTTPException(503, "AI service temporarily unavailable. Please try again.")

    cover = ""
    if data.include_cover_letter:
        try:
            cover = generate_cover_letter(resume_text, jd_text, analysis)
        except Exception:
            cover = ""

    interview = []
    if data.include_interview_prep:
        try:
            interview = generate_interview_prep(resume_text, jd_text)
        except Exception:
            interview = []

    opt = Optimization(
        user_id=user.id,
        resume_id=data.resume_id,
        jd_id=data.jd_id,
        resume_text=resume_text,
        jd_text=jd_text,
        ats_score=analysis.get("ats_score", 0),
        analysis=analysis,
        tailored_resume=tailored,
        cover_letter=cover,
        interview_prep=__import__("json").dumps(interview) if interview else "",
    )
    try:
        db.add(opt)
        db.commit()
    except Exception:
        db.rollback()
        _unreserve_usage(usage, db)  # don't charge if nothing was saved
        raise HTTPException(503, "Could not save optimization. Please try again.")
    db.refresh(opt)
    audit(db, user, "resume.optimize", "optimization", opt.id, ip=client_ip(request))

    return {
        "id": opt.id,
        "ats_score": opt.ats_score,
        "analysis": analysis,
        "tailored_resume": tailored,
        "cover_letter": cover,
        "interview_prep": interview,
        "created_at": opt.created_at.isoformat(),
    }


@router.get("/optimizations")
def list_opts(user=Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(Optimization).filter(Optimization.user_id == user.id).order_by(Optimization.created_at.desc()).all()
    out = []
    for o in rows:
        iv = []
        try:
            iv = json.loads(o.interview_prep) if o.interview_prep else []
        except Exception:
            iv = []
        out.append({
            "id": o.id,
            "ats_score": o.ats_score,
            "analysis": o.analysis,
            "tailored_resume": o.tailored_resume,
            "cover_letter": o.cover_letter,
            "interview_prep": iv,
            "created_at": o.created_at.isoformat(),
        })
    return out


@router.get("/optimizations/{oid}")
def get_opt(oid: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    o = db.query(Optimization).filter(Optimization.id == oid, Optimization.user_id == user.id).first()
    if not o:
        raise HTTPException(404, "Not found")
    iv = []
    try:
        iv = json.loads(o.interview_prep) if o.interview_prep else []
    except Exception:
        iv = []
    return {
        "id": o.id,
        "ats_score": o.ats_score,
        "analysis": o.analysis,
        "tailored_resume": o.tailored_resume,
        "cover_letter": o.cover_letter,
        "interview_prep": iv,
        "created_at": o.created_at.isoformat(),
    }


@router.delete("/optimizations/{oid}")
def delete_opt(oid: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    o = db.query(Optimization).filter(Optimization.id == oid, Optimization.user_id == user.id).first()
    if not o:
        raise HTTPException(404, "Not found")
    db.delete(o)
    db.commit()
    return {"ok": True}


@router.get("/usage")
def usage(user=Depends(get_current_user), db: Session = Depends(get_db)):
    used = _monthly_usage(user.id, db)
    premium = is_premium(db, user)
    limit = None if premium else FREE_MONTHLY_LIMIT
    return {"plan": user.plan, "premium": premium, "used_this_month": used, "monthly_limit": limit}
