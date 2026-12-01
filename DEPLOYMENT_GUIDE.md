# Deployment Guide — ResumeForge AI

**This guide is for YOU; nothing here is executed.** No deploy, no production DB, no production env changes performed. Architecture preserved: FastAPI + SQLAlchemy + **Supabase Session Pooler** + **psycopg v3 `postgresql+psycopg://` + `sslmode=require` + `pool_pre_ping`** + Vanilla JS + **Netlify** + **Render** + **Groq** + **Brevo SMTP** + **Paddle** + **Paymob**. Do not change DB architecture. **Keep existing `.env`/prod secrets; set vars in dashboards.** See `ENVIRONMENT_VARIABLES.md`. `requirements.txt`, `runtime.txt 3.12`, `netlify.toml`, `Dockerfile`.

## Pre-flight checklist (run in STAGING first; never against production DB for testing)
1. `git` clean; **no `.env`/secrets committed**; `.env` ignored. `JWT_SECRET` strong (≥32 random; `secrets.token_urlsafe(48)`); **do not reuse test secret**. 
2. `python -m pytest` green; `node --check`. 
3. `ENVIRONMENT=production` (or rely on `RENDER=true`) on Render. 
4. `DATABASE_URL=postgresql+psycopg://postgres.<ref>:<pw>@<region>.pooler.supabase.com:6543/postgres` (**Session Pooler :6543**, not `:5432` direct IPv6); `sslmode=require`. **Do not change; not modified by this sprint.** 
5. `ALLOWED_ORIGINS=https://<your>.netlify.app`. `APP_BASE_URL=https://<your>.netlify.app`. 
6. `JWT_SECRET`, `GROQ_API_KEY`, `SMTP_*` (Brevo), `ADMIN_BOOTSTRAP_SECRET`, `PADDLE_*`, `PAYMOB_*`. **`PAYMOB_WEBHOOK_SECRET`, `PADDLE_WEBHOOK_SECRET`.** `PADDLE_ENVIRONMENT=production`. `PADDLE_PRICE_MONTHLY/ANNUAL`. `FREE_MONTHLY_LIMIT=3`. 

## Render (backend)
- Build `pip install -r requirements.txt`. Start `python -m uvicorn backend.main:app --host 0.0.0.0 --port $PORT`. Runtime `3.12`. 
- `app.on_event("startup")` `validate_runtime_config()` then `init_db()`. **Startup fails fast on missing `JWT_SECRET`.** 
- **`init_db()`/`e69f9e6` `_apply_legacy_verification_migration`:** `create_all`, then **`pg_advisory_xact_lock`, recheck `system_settings.email_verify_migration_done`, cutoff-limited `UPDATE`, `ON CONFLICT DO NOTHING`, one txn.** Safe for multiple Render instances. 
- **DO NOT run any production migration now.** `init_db` runs `create_all` + the marker-gated migration at startup; `create_all` only creates missing tables; the data migration no-ops if `email_verify_migration_done` present. **Verify prod `system_settings.email_verify_migration_done` value first.** This sprint adds `mfa_challenges` + `UniqueConstraint` on `webhook_events`; `create_all` creates `mfa_challenges` on fresh DBs; **on existing prod, `create_all` will NOT add the `uq_webhook_provider_event` constraint or `mfa_challenges`... `create_all` creates missing `mfa_challenges`, but `UniqueConstraint` on existing `webhook_events` requires a manual, carefully reviewed migration (not run). Webhook idempotency still has app-level checks; PG uniqueness would need `CREATE UNIQUE INDEX CONCURRENTLY` — operator-run, not now.** 
- `/api/health` returns ok. `global_exception_handler`. 

## Netlify (frontend)
- `netlify.toml` `publish=frontend`, `command=""`. `/api/*`→Render proxy `force=true`; `/static/*`; SPA. 
- **Choose ONE API routing**: (a) `config.js` `window.API_BASE_URL="https://<render>.onrender.com"` + backend `ALLOWED_ORIGINS` incl. Netlify (currently default), OR (b) `window.API_BASE_URL=""` + rely on `netlify.toml` `/api` proxy. **Currently (a); `netlify.toml` proxy not used.** **`netlify.toml API_BASE_URL` doesn't inject into `window.API_BASE_URL` automatically** unless `config.js` reads it; currently `config.js` `window.API_BASE_URL || render`. 
- `node --check`. **No real deploy.** 

## Payments external setup (YOU; blocked)
- **Paddle:** real keys; create **Premium $19/mo + $149/yr** products/prices; `PADDLE_PRICE_*`; `PADDLE_WEBHOOK_SECRET`; webhook `https://<render>.onrender.com/api/billing/webhook/paddle`; `PADDLE_ENVIRONMENT=production`; **approve domain** + complete **onboarding**; test sandbox→production; verify signed `transaction.completed`. 
- **Paymob:** Egypt account; `PAYMOB_*`; `PAYMOB_WEBHOOK_SECRET`; webhook `https://<render>.onrender.com/api/billing/webhook/paymob`; confirm **currency (USD vs EGP)** + `amount_cents`; test. 
- **Premium never granted by frontend; only verified webhooks.** `demo-upgrade` removed. 

## Brevo SMTP (YOU; blocked)
`SMTP_HOST=smtp-relay.brevo.com`, `SMTP_PORT=587`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`. **Brevo unauthorized-IP in sandbox** (add Render IP / disable IP restriction on Brevo). No real emails in tests. **`dev_link` not in production.**

## Groq (YOU; blocked)
`GROQ_API_KEY`, `GROQ_MODEL`, `GROQ_MODEL_FAST`. Server-side only. 

## PostgreSQL verification (STAGING; NOT production)
Test on isolated PG scratch: `python -m pytest` with `DATABASE_URL=postgresql+psycopg://...scratch...` (separate DB, never prod); verify `e69f9e6` + advisory locks + `ON CONFLICT` + atomic UPDATE + `mfa_challenges` + `webhook_events` unique; **do not run against production.** 

## Rollback
App changes are additive; `git revert`. `mfa_challenges` table can remain. No destructive migration. No prod data changed. 

## Secrets
Never commit `.env`/keys; no secrets in docs; host env only. Secret scan. 
