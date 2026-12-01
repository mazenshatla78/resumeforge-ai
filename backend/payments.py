import os
from abc import ABC, abstractmethod


class PaymentProvider(ABC):
    name: str

    @abstractmethod
    def is_configured(self) -> bool:
        ...

    @abstractmethod
    def is_enabled(self, db) -> bool:
        ...

    @abstractmethod
    def create_checkout(self, user, plan: str, db) -> dict:
        ...

    @abstractmethod
    def verify_webhook(self, request, db) -> dict:
        ...


def is_premium(db, user) -> bool:
    """Server-side premium check. Never trusts frontend; verifies plan AND an
    active subscription that is not past its period end. Used for access control
    and usage limits. Returns False on any error."""
    try:
        if not user or (user.plan or "") != "premium":
            return False
        from datetime import datetime
        from backend.models import Subscription
        subs = db.query(Subscription).filter(Subscription.user_id == user.id).all()
        if not subs:
            # plan flag set but no subscription record (e.g. admin grant); honor plan
            return True
        now = datetime.utcnow()
        for s in subs:
            if s.status == "active" and (s.current_period_end is None or s.current_period_end >= now):
                return True
        return False
    except Exception:
        return False


def provider_available(provider: str, db) -> bool:
    """Check config + admin toggle."""
    from backend.config import (PADDLE_API_KEY, PADDLE_CLIENT_TOKEN, PADDLE_WEBHOOK_SECRET,
                               PADDLE_PRICE_MONTHLY, PADDLE_PRICE_ANNUAL,
                               PAYMOB_API_KEY, PAYMOB_SECRET_KEY, PAYMOB_PUBLIC_KEY,
                               PAYMOB_INTEGRATION_ID, PAYMOB_IFRAME_ID, PAYMOB_WEBHOOK_SECRET)
    from backend.models import SystemSetting
    if provider == "paddle":
        configured = all([PADDLE_API_KEY, PADDLE_CLIENT_TOKEN, PADDLE_WEBHOOK_SECRET,
                          PADDLE_PRICE_MONTHLY, PADDLE_PRICE_ANNUAL])
        toggle = db.query(SystemSetting).filter(SystemSetting.key == "paddle_enabled").first()
        enabled = (toggle.value == "true") if toggle else True
        return configured and enabled
    if provider == "paymob":
        configured = all([PAYMOB_API_KEY, PAYMOB_SECRET_KEY, PAYMOB_PUBLIC_KEY,
                          PAYMOB_INTEGRATION_ID, PAYMOB_IFRAME_ID, PAYMOB_WEBHOOK_SECRET])
        toggle = db.query(SystemSetting).filter(SystemSetting.key == "paymob_enabled").first()
        enabled = (toggle.value == "true") if toggle else True
        return configured and enabled
    return False
