# SmashUp — AI-Powered Company Intelligence Platform

SmashUp is evolving into an AI-powered Company Intelligence Platform built with **Django**, **Django REST Framework**, **Celery + RabbitMQ**, **PostgreSQL**, and **React**.

---

## Architecture & Diagrams
- [System Architecture](diagrams/System-architecture.md)
- [Company Enrichment Workflow](diagrams/comapany-enrichment.md)
- [Database ERD](diagrams/database-erd.md)

---

## Local Setup

### 1. RabbitMQ (Optional for local async Celery worker)
If you want background Celery workers locally without Docker, install and start RabbitMQ directly on your machine (or skip this step for now — `/api/companies/enrich/` falls back to running inline when RabbitMQ is offline):
```bash
sudo apt install rabbitmq-server
sudo systemctl start rabbitmq-server
```
Default local RabbitMQ URL is `amqp://guest:guest@localhost:5672//` (or configure your custom user/vhost in `backend/.env`).

### 2. Configure Environment Variables
Copy the example environment file and fill in your own credentials (never commit `backend/.env`):
```bash
cp backend/.env.example backend/.env
```

Required / optional variables in `backend/.env`:
- `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` — PostgreSQL connection
- `SECRET_KEY` — Django secret key
- `CELERY_BROKER_URL` — RabbitMQ AMQP URL (`amqp://smashup:smashup@localhost:5672/smashup`)
- `LOGO_DEV_PUBLISHABLE_KEY` — **Logo.dev Publishable Key (`pk_...`)** for Layer 1 logo resolution
- `BRANDFETCH_CLIENT_ID` — *(Optional)* Brandfetch Client ID for Layer 4 alternative logo fallback
- `FASTAPI_ENRICHMENT_URL` — *(Optional)* FastAPI AI enrichment service endpoint

### 3. Run Backend Migrations, Server, and Worker
```bash
cd backend
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver
```
In another terminal (for async Celery jobs):
```bash
cd backend
.venv/bin/celery -A config worker -l info
```

### 4. Run Frontend
```bash
cd frontend/smashup-frontend
npm install
npm run dev
```
Build for Django static serving:
```bash
npm run build
```

---

## Reliable Company Logo Resolver

The logo resolver lives in `backend/companies/services/logo_resolver.py` and runs independently of core company profile validation so a missing logo never fails an enrichment job.

### Fallback Hierarchy
1. **Layer 1 — `LOGO_DEV` (Primary):** Uses `https://img.logo.dev/{domain}?token={LOGO_DEV_PUBLISHABLE_KEY}&fallback=404`.
   - *Free tier:* Logo.dev Community Plan provides 500,000 CDN requests/month ($0, no credit card; rate-limited with `429` if exceeded).
   - *Attribution:* Exempt for student/personal non-commercial projects; commercial apps must display a visible link (`Logos provided by Logo.dev`). The UI displays a subtle attribution link when `logo_source` is `LOGO_DEV`.
2. **Layer 2 — `OFFICIAL_WEBSITE`:** Safely fetches the verified company homepage with SSRF protections (blocks private/loopback/link-local IPs, enforces timeouts and byte limits) and inspects logo `<img>` elements, `apple-touch-icon`, `og:image`, and `<link rel="icon">`, resolving relative URLs.
3. **Layer 3 — `FAVICON`:** Checks `/favicon.ico` on the official site, then Google's favicon service (`https://www.google.com/s2/favicons`).
4. **Layer 4 — `ALTERNATIVE_PROVIDER` (Optional):** Brandfetch Logo CDN (1M free renders/month, no attribution required) — used only if `BRANDFETCH_CLIENT_ID` is configured.
5. **Layer 5 — `GENERATED` (Final Fallback):** Derives uppercase initials from the company name (`Google -> G`, `Open AI -> OA`) and renders a clean avatar in React (`CompanyLogo.jsx`) with `onError` fallback.

### Running Tests
```bash
cd backend
.venv/bin/python manage.py test
```
