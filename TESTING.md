# Testing — ResumeForge AI

## Run
```bash
python -m pytest            # complete suite (34 baseline → 47 with sprint tests)
python -m pytest -q
```
Requires no network/external credentials. **`JWT_SECRET`, `DATABASE_URL`, `GROQ_API_KEY`, `ADMIN_BOOTSTRAP_SECRET`, `RATE_LIMIT_*`, `ALLOWED_ORIGINS`, `SMTP_*` are set to test values by `tests/conftest.py`.** `conftest` uses a temp SQLite DB, `_reset_db` per test, `limiter.reset()`, clears SMTP. **No production data/credentials. No real emails/payments.** External services mocked (`monkeypatch`); webhooks constructed with test signatures where applicable (no real Paddle/Paymob).

## CI
`.github/workflows/ci.yml`: `python -m pytest -q` with test env (not production). 

## Frontend checks
```bash
node --check frontend/app.js
node --check frontend/admin.js
node --check frontend/config.js
```
No frontend build step (`netlify.toml command=""`); Tailwind prebuilt `output.css`; `tailwind-browser.js`. No JS unit runner. 

## What's tested (`tests/`)
- `test_auth.py` (register/login, verified-only, weak-password, forgot/reset, **invalid/expired token, token can't consume twice, concurrent same-token→one success, SMTP-failure no `dev_link`**, MFA... base + hardening).
- `test_migration.py` (`e69f9e6` + this sprint: legacy grandfathered, **newly registered never verified on retry**, marker persistence/idempotency, no-partial, **concurrent init→one marker**, already-verified preserved, stable cutoff).
- `test_security.py` (user isolation, admin forbidden, suspension, ownership).
- `test_payments.py` + `test_security_hardening.py` (**`demo-upgrade` removed→404/405 + plan unchanged, `premium is False`; `is_premium`; atomic webhook duplicate→once; payment-failure no premium; cancel downgrade; `_process_paymob_event`...; `_process_webhook_atomic`.**).
- `test_security_hardening.py`:
  - **MFA `scope=mfa` token rejected as access token (no bypass);** `mfa_token` can't access `/me`/`/account/export`.
  - **MFA challenge single-use.**
  - **`demo-upgrade` removed.**
  - **reset strong policy + token preserved on weak attempt; token not reusable; concurrent reset→one success.**
  - **resend invalidation (DB, atomic).**
  - **free usage limit (3→402); AI failure releases scan; concurrent scan→≤3 + count.**
  - **SPA path traversal.**
- `test_email_validation.py`. 

## Concurrency
SQLite-backed concurrency tests (`threading.Barrier`): concurrent verify-email token, concurrent reset-password, concurrent scan, concurrent migration init, concurrent... 

## PostgreSQL-specific verification status
**`e69f9e6` + this sprint's concurrency (advisory locks `pg_advisory_xact_lock`, `ON CONFLICT DO NOTHING`, atomic conditional `UPDATE`, `INSERT ... ` unique, `FOR UPDATE`...) is NOT executed against a live PostgreSQL.** SQLite tests verify app logic; **PG-specific semantics UNVERIFIED.** No isolated PG available; not connected to production. **Remaining:** run against a safe isolated PostgreSQL (Supabase scratch, `test` schema), two concurrent `init_db`, concurrent token/reset/resend/scan, `ON CONFLICT`, advisory release on rollback, `READ COMMITTED` re-evaluation. NOT production. 

## Not run
No production DB; no production migration; no real Groq/Brevo/Paddle/Paymob; no `python -m pytest` PG mode. 

## Known gaps
No frontend JS unit/e2e; no PG integration; no load test; no `ruff`/`mypy` (warnings: `datetime.utcnow` deprecation, `slowapi`, `InsecureKeyLengthWarning` short test secret — not failures). 

## Counts
**47 passed** (full suite, local Windows/Python 3.14 + also 3.12 CI), `node --check` clean. (Baseline was 34; sprint adds `tests/test_security_hardening.py`.)
