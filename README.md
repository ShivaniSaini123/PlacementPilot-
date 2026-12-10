# PlacementPilot

An AI-powered conversational job, internship, and campus placement assistant powered by a custom security-hardened Python agent engine, Groq LLM reasoning, Jooble live job search, deterministic Python eligibility evaluation, PostgreSQL persistence, and a React + Tailwind CSS chat interface.

---

## Architecture Overview

PlacementPilot separates **LLM decision-making** from **Python execution, authorization, and business rules**. On each iteration, the LLM proposes a single strict JSON decision (`call_tool` or `final_answer`); Python validates the JSON, enforces the registered-tool allow-list, executes tools via `StepExecutor`, collects observations, computes eligibility deterministically, and persists results in PostgreSQL.

```text
React Chat UI (HomePage + ChatWorkspace + JobCard + EligibilityCard)
        │
        ▼  REST JSON (/api/chat, /api/profile, /api/agent/run, /api/agent/runs)
FastAPI Backend (backend/app/api/routes/)
        │
        ▼
PlacementPilotAgent ──► LLMAgentController (Groq LLM)  [or DeterministicPlanner fallback]
        │
        ├─ DecisionPromptBuilder  (<UNTRUSTED_DATA_JSON> with \u003c/\u003e escaping)
        ├─ LLMDecisionParser      (RFC 8259 JSON, no duplicate keys, no NaN/Infinity, mandatory allow-list)
        ├─ StepExecutor + ToolRegistry
        │    ├─ search_live_jobs         (Jooble REST API — live listings)
        │    ├─ filter_recent_jobs       (deterministic follow-up stipend/company/location filter)
        │    ├─ get_placement_status     (PostgreSQL real aggregate status)
        │    ├─ list_applications        (PostgreSQL application tracker)
        │    ├─ upsert_application       (PostgreSQL create/update application status)
        │    ├─ list_saved_opportunities (PostgreSQL saved opportunities)
        │    ├─ save_opportunity         (PostgreSQL save & deduplicate opportunity)
        │    ├─ check_eligibility        (deterministic Python rules + unknown/unverified detection)
        │    └─ get_placement_overview   (clearly labeled sample demo opportunity)
        │
        ▼
PostgreSQL (SQLAlchemy 2.0 + psycopg + Alembic)
  Tables: agent_runs, student_profiles, saved_opportunities, applications, conversations, chat_messages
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

2. Configure `.env`:
   - `DATABASE_URL=postgresql+psycopg://postgres:<password>@localhost:5432/placementpilot`
   - `GROQ_API_KEY=<your_groq_key>` (leave empty for deterministic fallback mode)
   - `GROQ_MODEL=openai/gpt-oss-120b`
   - `JOOBLE_API_KEY=<your_regional_jooble_key>` (enables `search_live_jobs`)
   - `JOOBLE_API_BASE_URL=https://in.jooble.org/api`
   - `CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173`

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

## Running Tests & Production Build

**Backend tests (fully offline, isolated in-memory SQLite DB — never touches PostgreSQL or external APIs):**

```powershell
cd backend
.\.venv\Scripts\pytest.exe -q
```

**Frontend production build:**

```powershell
cd frontend
npm run build
```

---

## API Endpoints

- `GET /health` — Backend health check.
- `POST /api/chat` — Conversational placement assistant with multi-turn memory, live Jooble search, PostgreSQL tools, and deterministic eligibility evaluation.
- `GET /api/chat` — List saved chat conversations.
- `GET /api/chat/{conversation_id}` — Fetch full message history for a conversation.
- `DELETE /api/chat/{conversation_id}` — Delete a conversation session (preserves `agent_runs`).
- `GET /api/profile` / `PUT /api/profile` — Read or update the persisted student profile.
- `POST /api/agent/run` — Direct single-goal agent execution endpoint (preserved for backwards compatibility).
- `GET /api/agent/runs` / `GET /api/agent/runs/{run_id}` — Inspect persisted agent run history.

---

## Current Limitations

- **External job aggregator cutoffs:** Live off-campus listings from aggregators like Jooble/Remotive rarely include structured campus CGPA/branch tables, so eligibility on live listings is honestly reported as `unknown` / `needs_clarification` unless structured criteria are verified.
- **OCR for scanned PDFs:** Text-based PDFs and pasted notices are extracted natively; image-only scanned PDFs depend on an optional OCR runtime when installed.
