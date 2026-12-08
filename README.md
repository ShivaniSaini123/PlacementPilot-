# PlacementPilot

An Agentic AI-powered campus placement operations platform that helps students parse placement notices and PDFs, evaluate eligibility against deterministic rules with supporting evidence, plan preparation checklists, and track application deadlines — powered by a custom transparent agentic execution engine.

> **Current status:** Phase 1 — Project Initialization (modular React + Vite + Tailwind CSS frontend and FastAPI backend foundation).

---

## Architecture Overview

PlacementPilot uses a decoupled full-stack architecture so each layer can evolve independently:

```text
PlacementPilot/
├── frontend/                   # React + Vite + Tailwind CSS v4 (JavaScript)
│   ├── index.html
│   ├── package.json
│   ├── vite.config.js
│   └── src/
│       ├── assets/             # Static assets (future)
│       ├── components/         # Reusable UI components (future)
│       ├── hooks/              # Custom React hooks (future)
│       ├── pages/              # Route-level views
│       │   └── HomePage.jsx
│       ├── services/           # API client helpers (future)
│       ├── App.jsx
│       ├── index.css
│       └── main.jsx
├── backend/                    # Python + FastAPI + Pydantic
│   ├── app/
│   │   ├── main.py             # FastAPI app factory and CORS configuration
│   │   ├── api/                # HTTP routers and route handlers
│   │   │   ├── router.py
│   │   │   └── routes/
│   │   │       └── health.py
│   │   ├── agents/             # Agent loop & LangGraph state orchestration (future)
│   │   ├── tools/              # Custom agent tools & tool registry (future)
│   │   ├── models/             # Domain & database document models (future)
│   │   ├── schemas/            # Pydantic request/response contracts
│   │   │   └── health.py
│   │   ├── services/           # PDF parsing, deterministic rules & business logic (future)
│   │   ├── database/           # MongoDB Atlas connection & repositories (future)
│   │   └── core/               # Typed configuration loaded from environment
│   │       └── config.py
│   ├── tests/
│   │   └── test_health.py
│   └── requirements.txt
├── .env.example                # Environment variable template (no secrets)
├── .gitignore
└── README.md
```

---

## Tech Stack

- **Frontend:** React, Vite, JavaScript, Tailwind CSS v4 (`@tailwindcss/vite`)
- **Backend:** Python, FastAPI, Pydantic, Uvicorn
- **Testing:** Pytest
- **Planned for Later Phases:** Custom Python Agent Loop + LangGraph, Groq API (modular provider interface, optional Ollama), MongoDB Atlas, PyMuPDF

---

## Prerequisites

- **Python** 3.9 or higher
- **Node.js** 20 or higher (with `npm`)
- **Git**

---

## Environment Configuration

Copy `.env.example` to `.env` when you need custom local settings:

```powershell
Copy-Item .env.example .env
```

Never commit `.env` or real API keys.

---

## Running the Backend

1. Open a terminal in the `backend/` directory:

   ```powershell
   cd backend
   ```

2. Create and activate a Python virtual environment:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

   *(On macOS/Linux: `source .venv/bin/activate`)*

3. Install dependencies:

   ```powershell
   pip install -r requirements.txt
   ```

4. Start the FastAPI development server:

   ```powershell
   uvicorn app.main:app --reload
   ```

5. Verify the health endpoint at `http://127.0.0.1:8000/health`:

   ```json
   {
     "status": "ok",
     "service": "PlacementPilot",
     "version": "0.1.0",
     "environment": "development"
   }
   ```

6. Run backend tests:

   ```powershell
   pytest
   ```

---

## Running the Frontend

1. Open a terminal in the `frontend/` directory:

   ```powershell
   cd frontend
   ```

2. Install dependencies:

   ```powershell
   npm install
   ```

3. Start the Vite development server:

   ```powershell
   npm run dev
   ```

4. Open the URL printed by Vite (default: `http://localhost:5173`).
