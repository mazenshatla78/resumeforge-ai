# Environment Variables — ResumeForge AI

**Names + descriptions only. NO secret VALUES belong in this file.**
Set secrets in your platform (Render/Netlify), never in git. `.env` is gitignored; use `.env.example` as a template. The app reads config only from process environment. **Do not modify `.env` in production**; set variables in the host dashboard.

Legend: **Required(prod)** = must be set for a safe production deploy; **Secret** = never commit/print; **Default** shown where applicable.

## Core
| Variable | Purpose | Notes |
|---|---|---|
| `ENVIRONMENT` / `APP_ENV` | `production` / `prod` / `live` enables production checks; `is_production()`. | Optional; Render also sets `RENDER=true`. |
| `RENDER` | Platform flag; `true` on Render ⇒ treated as production. | Set by host. |
| `JWT_SECRET` | **Secret.** HS256 signing key for access + MFA tokens. | **Required(prod).** Non-empty always; ≥32 random bytes in production. Empty ⇒ app refuses to start. `python -c "import secrets;print(secrets.token_urlsafe(48))"`. |
| `JWT_ALGORITHM` | JWT alg. | Fixed `HS256`. |
| `JWT_EXPIRE_MINUTES` | Access-token lifetime. | Default `10080`. |
| `DATABASE_URL` | **Secret.** SQLAlchemy URL. | **Keep Supabase Session Pooler** `postgresql+psycopg://…@…pooler.supabase.com:6543/postgres`, `sslmode=require`, `pool_pre_ping`. `postgres://`/`postgresql://`/`postgresql+psycopg2://` normalized to `postgresql+psycopg://`. **psycopg v3 only.** Not `sqlite` in production. **Not changed by this sprint.** |
| `ALLOWED_ORIGINS` | CORS origins (comma-separated). | **Required(prod).** e.g. `https://your-site.netlify.app`. No `*`. |
| `APP_BASE_URL` | Base URL for verification/reset links. | **Required(prod).** e.g. `https://your-site.netlify.app`. |
| `MAX_UPLOAD_BYTES` | Max upload size. | Default `5242880`. |
| `MAX_TEXT_CHARS` | Max resume/JD chars processed. | Default `50000`. |
| `MAX_REQUEST_BYTES` | Global request-body cap. | Default `MAX_UPLOAD_BYTES + 1_000_000`. |
| `RATE_LIMIT_AUTH` | slowapi limit for auth. | Default `5/minute`. |
| `RATE_LIMIT_AI` | slowapi limit for AI endpoints. | Default `10/minute`. |

## AI (Groq)
| `GROQ_API_KEY` | **Secret.** Groq key. | **Required(prod).** Server-side only; never sent to frontend. |
| `GROQ_MODEL` | Primary model. | Default `openai/gpt-oss-120b`. |
| `GROQ_MODEL_FAST` | Fast model. | Default `openai/gpt-oss-20b`. |

## Email (Brevo SMTP)
If SMTP isn't configured, verification/reset links are returned in API responses **only outside production** (`dev_link`); **never** printed to logs; **never** exposed in production. No real emails are sent during tests.
| `SMTP_HOST` | SMTP host (Brevo `smtp-relay.brevo.com`). | |
| `SMTP_PORT` | SMTP port. | Default `587`. |
| `SMTP_USER` | **Secret.** SMTP login. | |
| `SMTP_PASSWORD` | **Secret.** SMTP password. | |
| `SMTP_FROM` | From address. | Default `no-reply@resumeforge.ai`. |

## Plans
| `FREE_MONTHLY_LIMIT` | Free scans/month. | Default `3`. (Business rule: 3.) |
| Premium pricing | $19/mo or $149/yr. | `PREMIUM_MONTHLY_PRICE=19.00`, `PREMIUM_ANNUAL_PRICE=149.00` in code. |

## Admin
| `ADMIN_BOOTSTRAP_SECRET` | **Secret.** One-time admin bootstrap; disabled after first admin. | Required to use `/api/admin/bootstrap`. |

## Payments — Paddle (international)
| `PADDLE_API_KEY` | **Secret.** | |
| `PADDLE_CLIENT_TOKEN` | Public client token (not a secret, but required). | |
| `PADDLE_WEBHOOK_SECRET` | **Secret.** Webhook signature. | Required for webhook verification. |
| `PADDLE_ENVIRONMENT` | `sandbox` / `production`. | Default `sandbox`. |
| `PADDLE_PRICE_MONTHLY` | Paddle price id ($19/mo). | |
| `PADDLE_PRICE_ANNUAL` | Paddle price id ($149/yr). | |
**Blocked externally:** real Paddle keys, products/prices, webhook secret, onboarding + domain approval, live webhook test. Cannot be verified from code alone.

## Payments — Paymob (Egypt)
| `PAYMOB_API_KEY` | **Secret.** | |
| `PAYMOB_SECRET_KEY` | **Secret.** | |
| `PAYMOB_PUBLIC_KEY` | | |
| `PAYMOB_INTEGRATION_ID` | | |
| `PAYMOB_IFRAME_ID` | | |
| `PAYMOB_WEBHOOK_SECRET` | **Secret.** HMAC-SHA512 webhook. | Required for `provider_available("paymob")`. |
**Blocked externally:** real Paymob account, integration ids, HMAC secret, EGP/USD currency setup, live test. Cannot be verified from code alone.

## Frontend (Netlify)
`frontend/config.js` `window.API_BASE_URL`; Netlify `netlify.toml` `API_BASE_URL`. **Decide ONE**: call Render directly (set `ALLOWED_ORIGINS` on backend) OR use Netlify `/api/*` proxy (leave `API_BASE_URL` empty/`""`). Currently `config.js` defaults to the Render origin; the `netlify.toml` proxy then isn't used. See DEPLOYMENT_GUIDE.

## Not committed
`.env`, `data/`, `*.db`, keys, tokens, private data. See `.gitignore`.
