# PlacementPilot

An AI-powered, multi-institution campus placement and opportunity intelligence platform built with React 19 + Vite 6 + Tailwind CSS v4, FastAPI + Pydantic + SQLAlchemy 2.0 + psycopg v3 + Alembic, PostgreSQL (Neon in production), Groq LLM inference (`openai/gpt-oss-20b`), PyMuPDF notice extraction, Jooble live job search (plus an optional, currently unwired `RemotiveJobProvider`), transactional email delivery (Brevo / Resend / SMTP), and deterministic Python eligibility evaluation.

---

## Architecture Overview

PlacementPilot separates **LLM decision-making** from **Python execution, authorization, and business rules**. On each iteration, the LLM proposes a single strict JSON decision (`call_tool` or `final_answer`); Python validates the JSON, enforces the registered-tool allow-list, executes tools via `StepExecutor`, collects observations, computes eligibility deterministically, and persists results in PostgreSQL.

```text
React 19 + Vite 6 + Tailwind CSS v4 SPA (route & module code splitting via React.lazy/Suspense)
  Public LandingPage + AuthScreens + StudentPortal + OfficerPortal
  Modules: OpportunitiesHub · NoticeIntelligenceHub · ChatWorkspace · HomePage (Agent Run Inspector)
  API Client: agentApi.js (in-memory JWT, HttpOnly refresh cookie, CSRF header, bounded timeouts, AbortController)
        │
        ▼  REST JSON (/api/auth/*, /api/students/*, /api/officer/*, /api/notices/*, /api/opportunities/unified, /api/chat, ...)
FastAPI Backend (backend/app/api/routes/)
        │
        ├─ Auth & Multi-Tenant RBAC (Argon2id, short-lived JWT, rotating refresh cookies, CSRF, email OTP)
        ├─ Notice Intelligence (PyMuPDF + deterministic regex extractor + bounded 10 MB upload + review versioning)
        ├─ Unified Opportunities & Deterministic Eligibility Engine (Python rules across CGPA/scale, branch, degree, backlogs)
        └─ PlacementPilotAgent ──► LLMAgentController (Groq LLM)  [or DeterministicPlanner fallback]
             ├─ DecisionPromptBuilder  (<UNTRUSTED_DATA_JSON> with \u003c/\u003e escaping)
             ├─ LLMDecisionParser      (RFC 8259 JSON, no duplicate keys, no NaN/Infinity, mandatory allow-list)
             └─ StepExecutor + ToolRegistry
                  ├─ search_live_jobs         (Jooble REST API — live listings)
                  ├─ filter_recent_jobs       (deterministic follow-up stipend/company/location filter)
                  ├─ get_placement_status     (PostgreSQL real aggregate status)
                  ├─ list_applications        (PostgreSQL application tracker)
                  ├─ upsert_application       (PostgreSQL create/update application status)
                  ├─ list_saved_opportunities (PostgreSQL saved opportunities)
                  ├─ save_opportunity         (PostgreSQL save & deduplicate opportunity)
                  ├─ check_eligibility        (deterministic Python rules + unknown/unverified detection)
                  └─ get_placement_overview   (clearly labeled sample demo opportunity)
        │
        ▼
PostgreSQL (SQLAlchemy 2.0 + psycopg v3 + Alembic)
  Tables: institutions, users, institution_memberships, officer_invitations,
          refresh_sessions, password_reset_tokens, student_profiles,
          notice_documents, placement_notices, notice_versions,
          notice_eligibility_evaluations, action_tasks, applications,
          application_status_events, saved_opportunities, job_search_runs,
          discovered_opportunities, institution_announcements,
          conversations, chat_messages, agent_runs
```

---

## Live Data vs. Demo Data

- **Live job listings (`search_live_jobs`):** Fetched live from the regional Jooble REST API (`in.jooble.org` by default), normalized into consistent job cards with `is_live_result: true`, retrieval timestamps (`checked_at`), source links, and `eligibility_verified: false`.
- **PostgreSQL user records (`get_placement_status`, `list_applications`, `list_saved_opportunities`):** Always reflect real persisted database rows (`is_live_database: true`). Empty tables report zero records instead of fabricating data.
- **Sample demonstration opportunity (`get_placement_overview`):** Clearly marked `is_sample_data: true` (`ApexGrid Systems (Sample Demo)`). Used only when explicitly testing the sample opportunity — never presented as live placement statistics.
- **Deterministic eligibility (`check_eligibility`):** Always computed in Python across CGPA, normalized branch aliases (`EE`, `ECE`, `CSE`, `IT`, etc.), active backlogs, and optional degree/graduation year. Distinguishes `eligible`, `not_eligible`, and `unknown` (when live listings lack verified campus cutoffs).

---

## Prerequisites

- **Python** 3.9+
- **Node.js** 20+ (with `npm`)
- **PostgreSQL** 14+

---

## Configuration & Setup

1. Copy `.env.example` to `.env` in the project root (never commit `.env`):

   ```powershell
   Copy-Item .env.example .env
   ```

2. Configure `.env` (placeholder names only — see `.env.example` for the full template):
   - **Database & CORS:** `DATABASE_URL` (`postgresql+psycopg://...`; `postgres://` and `postgresql://` URLs are normalized automatically), `CORS_ORIGINS`
   - **Frontend:** `VITE_API_BASE_URL` (`http://127.0.0.1:8000` locally; `/` or empty for same-origin Vercel rewrites)
   - **Groq LLM:** `GROQ_API_KEY` (leave empty for deterministic fallback mode), `GROQ_MODEL=openai/gpt-oss-20b`, `GROQ_TEMPERATURE`, `GROQ_MAX_TOKENS`
   - **Job Search (Optional):** `JOOBLE_API_KEY`, `JOOBLE_API_BASE_URL=https://in.jooble.org/api`
   - **Authentication & Sessions:** `AUTH_SECRET_KEY` (required random >=32-char secret in production), `JWT_ACCESS_TOKEN_EXPIRE_MINUTES`, `REFRESH_TOKEN_EXPIRE_DAYS`, `COOKIE_SECURE`, `COOKIE_SAMESITE`, `AUTH_RATE_LIMIT_MAX_ATTEMPTS`, `AUTH_RATE_LIMIT_WINDOW_SECONDS`
   - **Transactional Email:** `EMAIL_PROVIDER` (`brevo | resend | smtp | auto | mock`), `EMAIL_FROM`, `BREVO_API_KEY` (HTTPS API recommended on Render Free), `RESEND_API_KEY`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USE_TLS`, `SMTP_USERNAME`, `SMTP_PASSWORD`

3. Install backend dependencies:

   ```powershell
   cd backend
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

4. Apply PostgreSQL migrations (from the **project root**):

   ```powershell
   .\backend\.venv\Scripts\alembic.exe upgrade head
   .\backend\.venv\Scripts\alembic.exe current
   ```

5. Install frontend dependencies:

   ```powershell
   cd frontend
   npm install
   ```

---

## Running the Application

**Backend (Terminal 1):**

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --reload
```

- API base: `http://127.0.0.1:8000`
- Swagger UI: `http://127.0.0.1:8000/docs`

**Frontend (Terminal 2):**

```powershell
cd frontend
npm run dev
```

- Open `http://localhost:5173` (or `http://127.0.0.1:5173`).

---

## Evaluator Access — Placement Officer Demo vs. Real Institution Onboarding

PlacementPilot enforces strict multi-tenant RBAC and **never** allows arbitrary public registration with the `PLACEMENT_OFFICER` or `INSTITUTION_ADMIN` role. To make the Officer Portal independently testable for assignment evaluation without weakening production security, two clearly separated access paths are provided:

### Path 1: Placement Officer Demo Access (Assignment Evaluation)

Provision the pre-configured Demo Placement Officer account and clearly labeled `[Sample Demo]` institutional data strictly inside the isolated `PP-DEMO` demo institution (idempotent — preserves all existing PostgreSQL data):

```powershell
.\backend\.venv\Scripts\python.exe backend/scripts/bootstrap_institution.py seed-demo-officer
```

*(Optional: override the demo password via `DEMO_OFFICER_PASSWORD` or `--officer-password`, and pass `--reset-password` if updating an existing demo officer password.)*

Then open PlacementPilot in your browser, click **"Continue as Placement Officer (Demo)"** on the landing page or `/login` page (route `/officer-demo`), and sign in with the documented evaluation credentials:

- **Institution Code:** `PP-DEMO`
- **Email:** `demo.officer@placementpilot.demo`
- **Password:** `DemoOfficer#2026`

> **Security note:** Demo credentials are **never** hardcoded or displayed in frontend JavaScript, and authentication uses the exact same Argon2id verification, short-lived JWT, HttpOnly refresh cookie rotation, CSRF protection, and tenant isolation as production accounts. The demo officer belongs exclusively to `PP-DEMO` and cannot access any other institution's records.

**What you can evaluate in the Demo Officer Portal (`/officer/dashboard`):**
- **Overview & Placement Analytics:** Real-time per-drive eligibility counts and application stage distribution across synthetic `(Sample Demo)` students (`CSE`, `ECE`, `EE`, `Mechanical`).
- **Placement Notices & Opportunities Management:** Review the pending draft notice (`[Sample Demo] Aurora FinTech Labs — Backend Intern (Pending Officer Review)`), classify its `opportunity_type` (`ON_CAMPUS` / `POOL_CAMPUS` / `OFF_CAMPUS` / `UNKNOWN`), approve & publish it, or archive notices.
- **Students & Applications / Interview Management:** Filter synthetic `(Sample Demo)` students by branch, CGPA, and backlogs; inspect applications across `Applied`, `Online Assessment`, `Shortlisted`, `Interview Scheduled`, and `Offered` stages.
- **Announcements & Officer Invitations:** Publish campus announcements and test generating/revoking one-time institutional officer invitations under **Institution Settings → Officer Invitations**.

### Path 2: Real Institution Officer Registration (Production Workflow)

For actual institutional deployments:
1. **First Institutional Officer:** Provisioned by a trusted PlacementPilot platform administrator via the server bootstrap utility, which generates a one-time, email-bound, institution-bound, expiring invitation token (stored only as a SHA-256 hash):
   ```powershell
   .\backend\.venv\Scripts\python.exe backend/scripts/bootstrap_institution.py create-institution --name "Your Campus Name" --code "CAMPUS-CODE" --invite-officer "tpo@campus.edu"
   ```
   Or for an existing institution:
   ```powershell
   .\backend\.venv\Scripts\python.exe backend/scripts/bootstrap_institution.py invite-officer --code "CAMPUS-CODE" --email "tpo@campus.edu" --expires-days 7
   ```
2. **Activation:** The invited officer opens **First-Time Institutional Officer Activation** (`/officer-invite`), enters the one-time token, full name, and strong password, and activates their account.
3. **Additional Officers:** Existing active Placement Officers invite colleagues directly from **Officer Portal → Institution Settings → Officer Invitations**.
4. **Returning Officers & Students:** Both roles sign in through the shared `/login` page (and recover forgotten passwords through the unified 3-step email OTP flow at `/forgot-password`).

---

## Deployment Architecture

- **Frontend (Vercel):** Static Vite SPA build configured with `frontend/vercel.json`, proxying `/api/:path*` and `/health` to the Render FastAPI origin ahead of the `/(.*)` → `/index.html` SPA fallback so HttpOnly refresh cookies and `pp_csrf_token` work same-origin.
- **Backend (Render):** FastAPI service (`uvicorn app.main:app`) with `pool_pre_ping=True`, `pool_recycle=300`, and automatic `postgresql+psycopg://` DSN normalization preserving SSL query parameters.
- **Database (Neon PostgreSQL):** Managed PostgreSQL database migrated via Alembic (`alembic upgrade head`).
- **Transactional Email (Brevo HTTPS API):** Outbound HTTPS on port 443 (`EMAIL_PROVIDER=brevo`), avoiding Render Free's outbound SMTP restrictions.

---

## Running Tests & Production Build

**Backend tests (fully offline, isolated in-memory SQLite DB — never touches PostgreSQL or external APIs):**

```powershell
# From project root
.\backend\.venv\Scripts\python.exe -m pytest backend/tests -q

# Or from backend/
.\.venv\Scripts\pytest.exe -q
```

**Frontend unit tests (Node.js 20 built-in test runner, zero extra dependencies):**

```powershell
npm --prefix frontend test
```

**Frontend production build:**

```powershell
npm --prefix frontend run build
```

---

## API Endpoints

- `GET /health` — Backend health check.
- `POST/GET /api/auth/*` — Student signup with email OTP, pending signup cancellation, profile completion, shared student/officer login, silent refresh, logout, password change, unified OTP password reset, account deactivation, and officer invitation acceptance.
- `GET /api/institutions` — List active institutions for student registration.
- `GET /api/students/dashboard` · `PUT /api/students/me` · `GET/PUT /api/profile` — Student dashboard summary and academic profile management (recalculates eligibility on update).
- `POST/GET/PUT /api/notices/*` — Bounded PDF/TXT/text upload, listing, detail, manual review/approval/publishing, deterministic eligibility evaluation, and action-plan generation.
- `GET /api/opportunities/unified` · `GET /api/jobs/history` · `GET /api/jobs/discovered` — Unified personalized feed combining published campus drives and discovered off-campus openings with search history.
- `GET/POST/DELETE /api/saved-opportunities` — Manage saved opportunities.
- `GET/POST /api/applications` · `POST /api/applications/{id}/events` — Application tracking and append-only status timeline events.
- `GET/POST/PATCH/DELETE /api/tasks` — Placement preparation action checklist tasks.
- `GET /api/announcements` — Institution-scoped campus announcements.
- `GET/POST /api/officer/*` — Placement Officer dashboard, student directory & eligibility inspection, notice listing/archival, applications, announcements, and one-time officer invitations.
- `POST/GET/DELETE /api/chat` — Conversational placement assistant with multi-turn memory, live Jooble search, PostgreSQL tools, and deterministic eligibility evaluation.
- `POST /api/agent/run` · `GET /api/agent/runs` · `GET /api/agent/runs/{run_id}` — Direct single-goal agent execution and run history inspector.

---

## Current Limitations

- **External job aggregator cutoffs:** Live off-campus listings from aggregators like Jooble/Remotive rarely include structured campus CGPA/branch tables, so eligibility on live listings is honestly reported as `unknown` / `needs_clarification` unless structured criteria are verified.
- **OCR for scanned PDFs:** Text-based PDFs and pasted notices are extracted natively; image-only scanned PDFs depend on an optional OCR runtime when installed.
- **Ephemeral local upload storage:** Uploaded notice files are stored on local disk (`uploads/notices/`), which does not persist across Render restarts or ephemeral container redeployments without external object storage (e.g., S3/Cloudinary/R2).
- **Single-process deduplication locks:** In-process locks prevent duplicate application inserts and duplicate notice uploads within one worker process only; multi-worker deployments require database uniqueness constraints via Alembic migrations.
- **Multi-provider job search not wired live:** Live chat/agent routes remain Jooble-only (`JoobleJobSearchTool`). `MultiProviderJobSearchService` currently uses a per-request `ThreadPoolExecutor` and should be converted to a bounded shared executor before wiring into live multi-user routes.
- **Chat idempotency keys:** `POST /api/chat` does not yet accept client idempotency keys to suppress duplicate messages on client retries.
- **Browser/mobile E2E testing:** Frontend automated tests currently cover pure route-guard helpers and API client timeout/abort behavior (`node --test`); automated headless browser and mobile viewport E2E checks are not yet configured.
