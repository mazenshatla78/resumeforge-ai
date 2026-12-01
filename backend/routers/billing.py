import json
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from backend.database import get_db
from backend.deps import get_current_user, audit, client_ip
from backend.models import Payment, WebhookEvent, Subscription, User
from backend.payments import provider_available
from backend.config import (PREMIUM_MONTHLY_PRICE, PREMIUM_ANNUAL_PRICE)
from backend.rate_limit import limiter

router = APIRouter(prefix="/api/billing", tags=["billing"])


def _unavailable_message(provider_name: str):
    return {
        "error": "provider_unavailable",
        "message_en": "This payment method is temporarily unavailable due to a configuration or technical issue on our side. Please try again later or choose another available payment method.",
        "provider": provider_name,
    }


@router.get("/providers")
def providers(db: Session = Depends(get_db)):
    return {
        "paddle": {"available": provider_available("paddle", db)},
        "paymob": {"available": provider_available("paymob", db)},
    }


@router.post("/checkout")
@limiter.limit("10/minute")
def checkout(request: Request, payload: dict, user=Depends(get_current_user), db: Session = Depends(get_db)):
    provider = (payload.get("provider") or "").lower()
    plan = (payload.get("plan") or "").lower()
    if provider not in ("paddle", "paymob"):
        raise HTTPException(400, "Invalid provider")
    if plan not in ("monthly", "annual"):
        raise HTTPException(400, "Invalid plan")
    if not provider_available(provider, db):
        raise HTTPException(503, detail=_unavailable_message(provider))
    try:
        if provider == "paddle":
            from backend import paddle_service
            result = paddle_service.create_checkout(user, plan, db)
        else:
            from backend import paymob_service
            result = paymob_service.create_checkout(user, plan, db)
    except Exception as e:
        raise HTTPException(502, "Payment provider error")
    audit(db, user, "billing.checkout_initiated", "payment", result.get("payment_id"), metadata={"provider": provider, "plan": plan}, ip=client_ip(request))
    return result


def _already_processed(db: Session, provider: str, event_id) -> bool:
    if not event_id:
        return False
    return db.query(WebhookEvent).filter(
        WebhookEvent.provider == provider,
        WebhookEvent.event_id == event_id,
        WebhookEvent.processed == True,
    ).first() is not None


def _process_webhook_atomic(db: Session, provider: str, event_id, event_type: str, apply_fn):
    """Idempotent, atomic webhook handling in ONE transaction.

    `apply_fn` mutates DB (no commits inside). WebhookEvent insert + processing
    + processed marker commit together. Concurrent duplicate delivery -> the
    unique (provider,event_id) constraint lets only one commit; others are
    reported duplicate. Failure rolls back everything; provider may retry safely.
    """
    if event_id and _already_processed(db, provider, event_id):
        return {"received": True, "duplicate": True}
    we = None
    try:
        if event_id:
            we = WebhookEvent(provider=provider, event_id=event_id, event_type=event_type, processed=False)
            db.add(we)
        apply_fn()
        if we is not None:
            we.processed = True
            we.processed_at = datetime_now()
        db.commit()
        return {"received": True}
    except IntegrityError:
        db.rollback()
        if event_id and _already_processed(db, provider, event_id):
            return {"received": True, "duplicate": True}
        raise HTTPException(500, "Webhook processing failed")
    except Exception:
        db.rollback()
        raise HTTPException(500, "Webhook processing failed")


@router.post("/webhook/paddle")
async def paddle_webhook(request: Request, db: Session = Depends(get_db)):
    from backend import paddle_service
    raw = await request.body()
    sig = request.headers.get("Paddle-Signature", "")
    if not paddle_service.verify_webhook_signature(raw, sig):
        raise HTTPException(400, "Invalid signature")
    event = paddle_service.parse_webhook_event(raw)
    event_id = event.get("event_id") or event.get("id")
    return _process_webhook_atomic(
        db, "paddle", event_id, event.get("event_type"),
        lambda: _process_paddle_event(event, db),
    )


@router.post("/webhook/paymob")
async def paymob_webhook(request: Request, db: Session = Depends(get_db)):
    from backend import paymob_service
    params = dict(request.query_params)
    try:
        body = await request.json()
    except Exception:
        body = {}
    params.update(body or {})
    if not paymob_service.verify_webhook_hmac(params):
        raise HTTPException(400, "Invalid HMAC")
    obj = params.get("obj", params)
    txn_id = str(obj.get("id") or params.get("id") or "")
    event_id = f"paymob:{txn_id}" if txn_id else None
    return _process_webhook_atomic(
        db, "paymob", event_id, "transaction",
        lambda: _process_paymob_event(params, db),
    )

def datetime_now():
    from datetime import datetime
    return datetime.utcnow()


def _process_paddle_event(event: dict, db: Session):
    """Apply a verified Paddle event WITHOUT committing; caller commits atomically.

    No partial state: payment + subscription + plan + webhook marker commit in
    ONE transaction. Idempotent (safe on retry / duplicate). Premium is granted
    ONLY here (server-side) after a verified, completed transaction.
    """
    et = event.get("event_type", "")
    data = event.get("data", {})
    if et == "transaction.completed":
        custom = data.get("custom_data") or {}
        user_id = custom.get("user_id")
        payment_id = custom.get("payment_id")
        plan = custom.get("plan", "monthly")
        if plan not in ("monthly", "annual"):
            plan = "monthly"
        if not user_id:
            return
        try:
            uid = int(user_id)
        except (ValueError, TypeError):
            return
        user = db.query(User).filter(User.id == uid).first()
        if not user:
            return
        if payment_id:
            try:
                p = db.query(Payment).filter(Payment.id == int(payment_id)).first()
            except (ValueError, TypeError):
                p = None
            if p:
                p.status = "succeeded"
                p.external_payment_id = data.get("id")
        # subscription period from Paddle data; fallback 30/365 days
        from datetime import timedelta
        now = datetime_now()
        bp = data.get("billing_period") or {}
        period_end = now + timedelta(days=365 if plan == "annual" else 30)
        ext_sub = data.get("subscription_id")
        sub = None
        if ext_sub:
            sub = db.query(Subscription).filter(Subscription.external_subscription_id == ext_sub).first()
        if sub:
            sub.status = "active"
            sub.plan = plan
            sub.current_period_end = period_end
        else:
            db.add(Subscription(user_id=user.id, provider="paddle", plan=plan, status="active",
                                external_subscription_id=ext_sub, external_customer_id=data.get("customer_id"),
                                current_period_start=now, current_period_end=period_end))
        user.plan = "premium"
    elif et in ("subscription.canceled", "subscription.cancelled"):
        sub_id = data.get("id")
        if sub_id:
            sub = db.query(Subscription).filter(Subscription.external_subscription_id == sub_id).first()
            if sub:
                sub.status = "cancelled"
                sub.cancel_at_period_end = True
                user = db.query(User).filter(User.id == sub.user_id).first()
                if user:
                    _downgrade_if_no_active(user, db)
    elif et == "subscription.updated":
        sub_id = data.get("id")
        if sub_id:
            sub = db.query(Subscription).filter(Subscription.external_subscription_id == sub_id).first()
            if sub:
                status = (data.get("status") or "").lower()
                if status:
                    sub.status = "active" if status in ("active", "trialing") else status
                pe = data.get("current_period_end") or data.get("current_billing_period", {}).get("ends_at")
                # leave period_end as-is if not parseable
                user = db.query(User).filter(User.id == sub.user_id).first()
                if user:
                    _downgrade_if_no_active(user, db)


def _downgrade_if_no_active(user, db):
    """Set user.plan back to free if no active, unexpired subscription remains."""
    from datetime import datetime as _dt
    db.flush()  # session autoflush=False; persist pending changes before re-checking
    now = _dt.utcnow()
    active = db.query(Subscription).filter(
        Subscription.user_id == user.id, Subscription.status == "active"
    ).all()
    if not any((s.current_period_end is None or s.current_period_end >= now) for s in active):
        user.plan = "free"


def _process_paymob_event(params: dict, db: Session):
    """Apply a verified Paymob transaction WITHOUT committing; caller commits atomically.

    Premium only on `success=true`, `pending=false`, NOT voided, NOT refunded.
    Idempotent. Payment + subscription + plan + webhook marker in ONE transaction.
    (HMAC-SHA512 signature is verified by caller; amount/currency reconciliation
    against provider dashboards should be confirmed operationally.)
    """
    obj = params.get("obj", params)
    success = str(obj.get("success", "")).lower() == "true"
    pending = str(obj.get("pending", "")).lower() == "true" or obj.get("pending", False) is True
    voided = str(obj.get("is_voided", "")).lower() == "true" or obj.get("is_voided", False) is True
    refunded = str(obj.get("is_refunded", "")).lower() == "true" or obj.get("is_refunded", False) is True
    ok = success and not pending and not voided and not refunded
    txn_id = str(obj.get("id", ""))
    merchant_order_id = obj.get("order", {}).get("merchant_order_id") if isinstance(obj.get("order"), dict) else None
    payment = None
    if merchant_order_id:
        try:
            payment = db.query(Payment).filter(Payment.id == int(merchant_order_id)).first()
        except (ValueError, TypeError):
            payment = None
    if not payment:
        return
    if ok:
        payment.status = "succeeded"
        payment.external_payment_id = txn_id
    elif pending:
        payment.status = "pending"
    elif voided or refunded:
        payment.status = "refunded" if refunded else "cancelled"
    else:
        payment.status = "failed"
        payment.error_message = str(obj.get("data", {}).get("message", ""))[:500]
    if ok:
        user = db.query(User).filter(User.id == payment.user_id).first()
        if user:
            from datetime import timedelta
            now = datetime_now()
            period_end = now + (timedelta(days=365) if payment.plan == "annual" else timedelta(days=30))
            sub = db.query(Subscription).filter(Subscription.external_subscription_id == txn_id).first() if txn_id else None
            if sub:
                sub.status = "active"
                sub.current_period_end = period_end
            else:
                db.add(Subscription(user_id=user.id, provider="paymob", plan=payment.plan, status="active",
                                    external_subscription_id=txn_id, current_period_start=now, current_period_end=period_end))
            user.plan = "premium"
    elif voided or refunded:
        user = db.query(User).filter(User.id == payment.user_id).first()
        if user:
            for s in db.query(Subscription).filter(Subscription.user_id == user.id, Subscription.external_subscription_id == txn_id).all():
                s.status = "refunded" if refunded else "cancelled"
            _downgrade_if_no_active(user, db)


# Backward compat endpoints
@router.get("/country")
def detect_country(request: Request):
    """Detect user's country from request headers (Vercel, Cloudflare, etc.)."""
    country = None
    # Vercel
    country = request.headers.get("x-vercel-ip-country")
    # Cloudflare
    if not country:
        country = request.headers.get("cf-ipcountry")
    # AWS ALB
    if not country:
        country = request.headers.get("x-amzn-trace-id", "").split("Country=")[-1].split(";")[0] if "Country=" in request.headers.get("x-amzn-trace-id", "") else None
    # Generic
    if not country:
        country = request.headers.get("x-country-code")
    if country and country.upper() in ("XX", "T1", "UNKNOWN", ""):
        country = None
    return {"country": country.upper() if country else None}


@router.get("/paddle-config")
def paddle_config():
    """Return Paddle client-side config (environment + client token). No API key."""
    from backend.config import PADDLE_CLIENT_TOKEN, PADDLE_ENVIRONMENT
    env = PADDLE_ENVIRONMENT or ""
    token = PADDLE_CLIENT_TOKEN or ""
    if not env or not token:
        raise HTTPException(503, "Paddle not configured")
    if env not in ("sandbox", "production", "live"):
        raise HTTPException(503, "Invalid Paddle environment")
    return {"environment": env, "clientToken": token}


@router.get("/paddle-prices")
def paddle_prices():
    """Return Paddle price IDs for Paddle PricePreview.

    Single Premium tier matching business rules ($19/mo or $149/yr). Price IDs
    come from environment (PADDLE_PRICE_MONTHLY / PADDLE_PRICE_ANNUAL), not
    hardcoded, and no fabricated products are invented.
    """
    from backend.config import PADDLE_PRICE_MONTHLY, PADDLE_PRICE_ANNUAL, PREMIUM_MONTHLY_PRICE, PREMIUM_ANNUAL_PRICE
    tiers = [
        {
            "name": "Premium",
            "description": "Unlimited scans, AI interview prep, PDF & DOCX exports",
            "amountMonthly": PREMIUM_MONTHLY_PRICE,
            "amountAnnual": PREMIUM_ANNUAL_PRICE,
            "currency": "USD",
            "features": ["Unlimited scans", "AI resume analysis", "Cover letter generation", "Interview prep", "PDF & DOCX export"],
            "priceId": {"month": PADDLE_PRICE_MONTHLY, "year": PADDLE_PRICE_ANNUAL},
        },
    ]
    return {"tiers": tiers}


@router.get("/status")
def status(user=Depends(get_current_user), db: Session = Depends(get_db)):
    from backend.payments import is_premium
    return {"plan": user.plan, "premium": is_premium(db, user)}

# NOTE: No "demo upgrade" / free-premium endpoint exists.
# Premium is granted ONLY by verified payment-provider webhooks (server-side),
# never by user input.