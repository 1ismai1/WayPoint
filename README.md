# WayPoint — Local-First AI Auto Applier

WayPoint is a local-first job discovery, Gatekeeper evaluation, CV tailoring, and two-tier browser auto-fill workbench built for Embedded Systems, Firmware, and Hardware/Silicon Engineering co-op pipelines. All LLM inference runs strictly on loopback Ollama (`http://localhost:11434`), and every final job application **Submit** action is hard-blocked in code so a human always reviews and clicks Submit.

---

## Verified Local Runtime Baseline (Windows 11)

- **OS & Hardware:** Windows 11 Desktop, NVIDIA RTX 5060 Ti (16 GB VRAM), AMD Ryzen 5 9600X, 32 GB DDR5 RAM (no Docker required)
- **Python:** `3.12` managed via `uv` (`c:\WayPoint\backend\.venv\Scripts\python.exe`)
- **Node.js:** `v24.14.1` (powers `career-ops/` scripts and `frontend/` Vite + React UI)
- **Ollama:** `v0.40.21` listening on `http://localhost:11434` with `OLLAMA_KEEP_ALIVE=5m` and two pulled models:
  - `qwen4:35b-a3b` (36 GB — Gatekeeper A–H scoring, Answer Bank drafting, CV tailoring)
  - `qwen3:8b` (5.6 GB — Tier 2 `browser-use==1.0.9` agent fallback)

---

## Quick Start (Windows 11 PowerShell)

### 1. Pull Local Ollama Models

Ensure Ollama is running locally with a 5-minute keep-alive TTL:

```powershell
$env:OLLAMA_KEEP_ALIVE = "5m"
ollama pull qwen4:35b-a3b
ollama pull qwen3:8b
ollama list
```

### 2. Configure `career-ops/` and Candidate Profile

`career-ops/` and private candidate files (`backend/.env`, `backend/app/data/profile.local.json`, `*.db`, `resumes/*.pdf`) are git-ignored. Seed templates live in `backend/app/data/`.

```powershell
# Copy seed files into git-ignored career-ops/ (clone/place career-ops at c:\WayPoint\career-ops first)
New-Item -ItemType Directory -Force -Path career-ops\config | Out-Null
Copy-Item backend\app\data\career_ops_seed\cv.md career-ops\cv.md
Copy-Item backend\app\data\career_ops_seed\portals.yml career-ops\portals.yml
Copy-Item backend\app\data\career_ops_seed\profile.yml career-ops\config\profile.yml

# Create local candidate profile and backend .env
Copy-Item backend\app\data\profile.example.json backend\app\data\profile.local.json
Copy-Item backend\.env.example backend\.env
```

> **Path note:** `backend/.env.example` uses CWD-relative paths (`./auto_applier.db`, `../resumes`, `../career-ops`) intended for launching `uvicorn` from `c:\WayPoint\backend`. If you launch from the repo root, use absolute paths or omit those overrides so `backend/app/config.py` resolves `BACKEND_DIR` / `REPO_ROOT` defaults automatically.

Place your base resume PDF inside `resumes/` (matching `default_resume_filename` in `backend/app/data/profile.local.json`).

### 3. Install & Start the Backend (`:8000`)

```powershell
cd c:\WayPoint\backend
uv sync --python 3.12
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### 4. Install & Start the Frontend (`:3000`)

In a second PowerShell window:

```powershell
cd c:\WayPoint\frontend
npm install
npm run dev
```

Open `http://127.0.0.1:3000`. Vite proxies `/api/*` requests to `http://127.0.0.1:8000`.

### 5. Demo Mode (Offline Portfolio Preview)

If the FastAPI backend on `:8000` is unreachable (or when toggling **Demo Mode** in the top bar), `frontend/src/App.tsx` automatically loads deterministic sample postings, rubric scores, simulated CDP live-stream logs, and an OTP pause/resume showcase from `frontend/src/data/demoData.ts` so the entire UI can be explored without running Ollama or Chromium.

---

## Verification Suites

### Offline Backend Suite (Unit + Offline E2E)

Runs all unit tests plus `test_e2e_offline_stage_evaluate_fill_guardrail_submit_and_ledger` against an isolated SQLite WAL DB, local HTTP fixture server, and ephemeral Chromium CDP (live Ollama tests skip by default):

```powershell
cd c:\WayPoint\backend
.\.venv\Scripts\python.exe -m pytest -v
```

### Live Local E2E Suite (`@pytest.mark.live_local`)

Exercises real `http://localhost:11434` (`qwen4:35b-a3b` Gatekeeper + `qwen3:8b` via `browser-use==1.0.9`) and real Chromium CDP fill + Submit guardrail enforcement:

```powershell
cd c:\WayPoint\backend
.\.venv\Scripts\python.exe -m pytest -m live_local -v -s
```

### Frontend Unit Tests & Production Build

```powershell
cd c:\WayPoint\frontend
npm test -- --run
npm run build
```

---

## Security & Secret Hygiene

- `backend/app/config.py` and `backend/app/services/llm_client.py` reject any non-loopback `ollama_base_url` (`localhost` / `127.0.0.1` only).
- ATS account passwords are stored in Windows Credential Manager via `keyring` (`backend/app/services/credential_store.py`), never returned by `/api/credentials`, stripped by `ProfileStore.to_llm_context()` and `tier2_browser_use.sanitize_for_llm()`, and scrubbed from SSE streams by `_redact_payload()` in `backend/app/services/auto_apply/orchestrator.py`.
- `backend/app/services/auto_apply/guardrails.py` and `tier2_browser_use.py` enforce both Python-level (`GuardedController`, `assert_click_allowed`) and capture-phase DOM-level (`_DOM_SUBMIT_GUARD_JS`) Submit blocking until teardown, leaving the page in `AWAITING_SUBMIT` for human verification.
