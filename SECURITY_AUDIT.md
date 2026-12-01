# Security Audit — ResumeForge AI

Scope: full authentication system, backend, payments, AI, frontend, config. This reflects **actual code**, not prior reports. No production DB/credentials accessed; no production changes; no production migration; no deploy.

Status legend: **[T]** implemented + tested · **[I]** implemented, not externally verified · **[X]** incomplete · **[B]** blocked external config · **[R]** known limitation.

## Fixed in this sprint (commit builds on `e69f9e6`)

### Workstream 1 — Authentication (was `backend/routers/auth.py`, `backend/deps.py`, `backend/auth.py`, `backend/config.py`, `backend/main.py`)
1. **MFA bypass via scope-confusion — FIXED [T].** `get_current_user` rejected nothing about `scope`; a signed `scope="mfa"` token could be used as a Bearer access token. Now **`if payload.get("scope"): 401`.** Only full access tokens accepted.
2. **MFA challenge reuse — FIXED [T].** `mfa_token` was a reusable 5-min JWT. Now `scope="mfa"` + `jti`; `MfaChallenge` row stored; **`mfa_complete` atomically consumes `jti` (`UPDATE ... WHERE jti=? AND used=false AND expires_at>now`) in one transaction**; single-use; verifies TOTP first; `email_verified` + not suspended + `mfa_enabled`; `int(sub)` guarded. **`mfa_token` is not an access token.** *(TOTP ±1-step window inherent; a still-fresh code can't be replayed with the same single-use token.)*
3. **`int(user_id)` unguarded → 500 — FIXED [T].** wrapped → 401.
4. **`JWT_SECRET` empty default — FIXED [T].** `JWT_SECRET=""` would make tokens forgeable; `validate_runtime_config()` **refuses to start** if `JWT_SECRET` empty (+ prod requires ≥32 chars; prod `ALLOWED_ORIGINS`; prod not sqlite). Secret-free error names only.
5. **No authenticated session before verification [T/I].** Registration creates unverified user, no token; `login` `403` if `!email_verified`; `mfa_complete` requires `email_verified`; no token returned pre-verification. *(Original `e69f9e6`.)* `get_current_user` itself doesn't re-check `email_verified`, but no unverified token can be issued; `request-verification` needs a token.
6. **Verification tokens [T].** `secrets.token_urlsafe(32)`, SHA-256 hashed, 24h, single-use; **`e69f9e6` atomic `UPDATE … WHERE token_hash AND used=false AND expires_at>now`, rowcount==1, `email_verified=true` same txn, rollback, `SQLAlchemyError`.** Re-verified. Preserved.
7. **Atomic resend [T].** `request_verification` `_lock_user` + **invalidate ALL previously-issued unused tokens AND insert new in ONE transaction**; can't leave multiple valid. *(`request_verification` requires an authenticated session; original `if user.email_verified` returns early. See limitation.)*
8. **Token/link logging — FIXED [T].** **Removed `print(...link...)`** for `[email-verify]`/`[password-reset]` (3 places). No raw token/link logged; no secrets printed.
9. **`dev_link` production gate — FIXED [T].** `dev_link` only if `not smtp_configured AND NOT is_production()`. Never in production even if SMTP fails. (Reset + verify.)
10. **Password-reset atomic + policy — FIXED [T].** `reset_password` was SELECT-then-UPDATE (concurrent reuse); now **atomic `UPDATE … WHERE token_hash AND used=false AND expires_at>now`, one txn, password set same txn**, rollback; **`_validate_password`** (was `len<6`). `forgot_password` invalidates prior unused reset tokens + issues new in one txn + `_lock_user`. Reset token hashed, 1h, single-use. Always-success response (no enumeration).
11. **Password policy [T].** `_validate_password`: ≥8, ≤128, upper, lower, number — **registration AND reset**. (admin bootstrap `len>=8`.)
12. **Registration race — FIXED [T].** `existing` + **`email` unique** + **user+token one txn + `IntegrityError→400`**; no partial registration; no 500 on concurrent duplicate. (MX check best-effort; note.)
13. **Argon2id [T].** `hash_password` Argon2id; optional legacy bcrypt `$2`; `verify_password` no leak; `needs_rehash`. No plaintext.
14. **JWT [T].** HS256; `exp`/`iat`; `sub`; `scope`; **decode verifies signature + expiration**; `JWT_SECRET` required. `create_token` no `scope`.
15. **Rate limiting [I].** slowapi per-IP; `RATE_LIMIT_AUTH`, `RATE_LIMIT_AI`; hardcoded on sensitive routes (`register`/`login`, `forgot`3, `reset`5, `request-verification`3, `verify-email`10, admin `bootstrap`3/`login`5, `checkout`10, upload20). **Per-IP only; no per-account lockout; `X-Forwarded-For` trusted** (see limitation). Account-enumeration mitigated (generic errors; `forgot-password` always success; `login` generic 401; verify generic 400; `RATE_LIMIT_AUTH`).
16. **No session before verified [T].** + `is_suspended` → 403 `get_current_user`.
17. **`request-verification`...** see limitation.

### Workstream 2 — Backend reliability
- **`e69f9e6` migration re-verified [T].** concurrency-safe (PG `pg_advisory_xact_lock` + recheck + `ON CONFLICT DO NOTHING` + `INSERT OR IGNORE`), atomic `engine.begin`, rollback, stable `LEGACY_VERIFICATION_CUTOFF="2026-11-30 14:41:30"`, `created_at IS NOT NULL`, never blanket-verify, legacy-only, marker `email_verify_migration_done`, idempotent retry. (Not re-run; PG not exercised live.) See `POST_RELEASE_VERIFICATION`.
- **Atomic usage [T].** `_reserve_usage` `_reserve_lock` + `pg_advisory_xact_lock` + recount + committed reservation **before** AI; `_unreserve_usage` on AI/save failure; `SQLAlchemyError`; server-side `FREE_MONTHLY_LIMIT`. 
- **`is_premium` [T].** server-side; `plan=="premium"` + **active subscription not past `current_period_end`**; false on error. Not trusting frontend.
- **Atomic webhooks [T].** `_process_webhook_atomic`; `WebhookEvent` **unique `(provider,event_id)`**; claim + process + `processed` + `commit` one txn; `IntegrityError→duplicate`; `_already_processed`; rollback; `_process_*` no inner commits; retry-safe.
- **`_downgrade_if_no_active` `db.flush()`.**
- **No partial payments [T].** payment+subscription+plan+event one txn.
- **Cancel downgrade [T].** `subscription.canceled`→`cancelled`+`_downgrade_if_no_active`. `subscription.updated`. `is_premium` expiry. *(No scheduled job; expiry enforced at read time.)*
- **DB errors no leak [T].** `global_exception_handler` 500 `{"detail":"Internal server error"}`; auth/payment handlers generic 400/401/500; `audit` swallows; payment `Payment provider error` 502.
- **User isolation [T].** every query `user_id==user.id`; admin `require_admin`. **account export/delete** own only.
- **N+1:** admin uses `in_` batching. *(Not exhaustively profiled.)*
- **Consistent 4xx [T].** 400/401/403/404/402/413/503/500; **no internal details.**
- **Startup [T].** `on_startup` `validate_runtime_config` + `init_db`. `create_all`. *(Concurrent schema creation not additionally locked.)*

### Workstream 1/2 frontend-logging
- No token/link/secret logging. (`print` removed.) Frontend `api()` doesn't log tokens. 

## Fixed payments (Workstream 4)
- **`/api/billing/demo-upgrade` REMOVED + frontend "Upgrade (demo)" REMOVED [T].** No free premium. Premium ONLY via verified webhooks.
- **"Pay with Stripe"→"Upgrade with Paddle" [T].** (Paddle.)
- **Paddle webhook [I].** `verify_webhook_signature` HMAC-SHA256 `ts:body`, `hmac.compare_digest`, **`ts` freshness ≤300s**; `event_id`. **Real Paddle can't be tested.** `transaction.completed`→premium; `custom.plan` validated; **`subscription_id` upsert**; `subscription.canceled/updated`. **Amount/price reconciliation against Paddle dashboard NOT automated** (rely on signed events + our `price_id` + `Paddle` amounts; price_id matching not strictly enforced) — **operational check**.
- **Paymob webhook [I].** `verify_webhook_hmac` HMAC-SHA512 specific fields, `compare_digest`, `PAYMOB_WEBHOOK_SECRET`, `provider_available` requires it. **`success`+`!pending`+`!voided`+`!refunded`.** **`amount_cents`/currency vs `Payment.amount` NOT strictly reconciled**; **real Paymob can't be tested.** No real payments in tests.
- **`paddle-prices` [T].** single **Premium $19/$149** + env price ids; no hardcoded fake products; no API key returned. `paddle-config` returns client token only. **`paddle-prices`...** pricing.html `tiers`.
- **`_unavailable_message`** cleaned.
- **Pricing consistency:** $19/$149; Paddle `amount` + `currency=USD`. Paymob `amount*100` + `currency=USD` (Egypt/Paymob USD-vs-EGP **operational**, not verified). `paddle-prices` currency `USD`.
- **`PREMIUM_MONTHLY_LIMIT=3`... `FREE_MONTHLY_LIMIT=3`.**

### Remaining payment risks
See PRODUCTION_READINESS. Paymob USD/EGP + amount reconciliation + `subscription.canceled` period-end + admin `free_monthly_limit` not wired + no refund handling granting... `_process_paymob_event` `refunded` downgrades. Paddle `subscription.*` period parsing best-effort.

## SPA / path traversal
- **`spa` path traversal FIXED [T].** `os.path.realpath` + `os.path.commonpath([base,candidate])==base`. + `/static`. + `X-Content-Type-Options`, CSP, etc. *(CSP allows `'unsafe-inline'`/`'unsafe-eval'`.)*

## Security headers
`X-Content-Type-Options=nosniff`, `X-Frame-Options=DENY`, `Referrer-Policy`, `Permissions-Policy`, `CSP`, `frame-ancestors 'none'`. **No `Strict-Transport-Security`** (rely on host TLS) [X]. 

## Secrets
`.env` gitignored, `data/`, `*.db`; no secrets committed; secret scan on diff; admin no secret output; Paddle/Paymob return no keys; `PADDLE_CLIENT_TOKEN` public only. `JWT_SECRET` etc. never printed. 

## Known limitations / risks
- **Rate limiting per-IP, in-memory (slowapi).** No distributed store; no per-account lockout; `X-Forwarded-For` trusted → can spoof IP to bypass per-IP limits. **Require trusted proxy**; consider per-account + Redis. Account-enumeration reduced but `register` "Email already registered" 400 + `Email not verified` vs `Invalid email or password`... `register` leaks registration; `forgot-password` safe. 
- **`request-verification`...** requires authenticated session; `if user.email_verified` returns "Already verified"; **unverified users can't reach it** (can't authenticate); `request_verification` invalidation runs for unverified but is effectively unreachable; **original `86815fb` behavior.** Resend invalidation logic correct. *(Could redesign with email-based unauthenticated resend; not done to avoid scope.)*
- **`get_current_user` doesn't re-check `email_verified`.** Safe (no unverified token) but not defense-in-depth; revocation isn't checked (no token blocklist; `is_suspended` re-queried). Suspended re-checked. 
- **JWT no `jti`/revocation on access tokens; can't invalidate before `exp`.** 
- **MFA TOTP replay** inherent ±1 step; no `mfa_last_*`. single-use token. 
- **CSP `unsafe-inline`/`unsafe-eval`** + no HSTS. 
- **`X-Forwarded-For`** trust. 
- **`password reset` doesn't invalidate other sessions.** 
- **`change_role`** can promote/demote any admin; no last-admin guard; `free_monthly_limit` setting not wired; `premium_*` settings display-only. 
- **`Mx_check`** registration network call; `domain_unreachable` not rejected. 
- **`email` nullable** on `User`. 
- **`audit` metadata** `email`/`username` in logs (not secrets). 

## Not externally verified
PostgreSQL/Supabase live (SQLite tests only); Groq live; Brevo live; **Paddle + Paymob** (credentials/onboarding/webhook); Render/Netlify; **no production DB.** See PRODUCTION_READINESS + TESTING.
