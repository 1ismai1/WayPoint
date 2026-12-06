# Local Zero-Cost AI Job Auto-Applier Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a 100% locally hosted, \$0-API-cost job discovery, evaluation, and Two-Tier hybrid browser auto-fill web application tailored for 4-month and 8-month Embedded/Firmware/Silicon/Hardware co-ops, with a portfolio-ready React UI and built-in Demo Mode.

**Architecture:** `career-ops-hq/career-ops` acts as the core career engine (`portals.yml`/`scan.mjs`, A–H rubric, `profile.yml`/`cv.md`, Playwright `generate-pdf.mjs`, `verify-cv-facts.mjs`), driven by a thin Python 3.12 (`uv`) FastAPI + SQLite (WAL) backend using Pure Ollama (`qwen4:35b-a3b` batched for scoring/drafting, `qwen3:8b` for browser actions). A single managed Chromium instance (`--remote-debugging-port=9222`) runs Tier 1 deterministic Playwright (first-class multi-tenant Workday, Greenhouse, Lever, Ashby, AMD iCIMS, Tesla, plus automatic login via `keyring`) and cleanly disconnects before Tier 2 `browser-use==1.0.9` fills remaining questions while a code-level Submit blocker halts before final submission.

**Tech Stack:** Python 3.12 (`uv`), FastAPI, SQLAlchemy + SQLite (`WAL`), APScheduler, Playwright (`playwright`), `browser-use==1.0.9`, `keyring`, `winotify`, Node.js `v24.14.1` (`career-ops`), Ollama (`localhost:11434`), React + Vite + TypeScript + Tailwind CSS.

**Spec:** `docs/superpowers/specs/2026-12-06-ai-auto-applier-design.md`

---

## Global Constraints

- **Host & Hardware:** Windows 11 Desktop, NVIDIA RTX 5060 Ti (16 GB VRAM), AMD Ryzen 5 9600X, 32 GB DDR5 RAM; no Docker, no ApplyKit, no WeasyPrint/GTK DLLs.
- **Runtimes:** Node.js `v24.14.1` (`career-ops` and `frontend/`); Python `3.12` pinned via `uv` (`backend/.python-version` = `3.12`, never system Python `3.14.4`).
- **Pure Ollama (`http://localhost:11434`):** Zero cloud LLM endpoints; `OLLAMA_REASONING_MODEL=qwen4:35b-a3b` (overrideable to `hf.co/unsloth/Qwen4-35B-A3B-GGUF:UD-Q3_K_XL` / `:UD-IQ4_XS`) with `num_ctx=12288`; `OLLAMA_AGENT_MODEL=qwen3:8b` (`temperature=0.0`); `OLLAMA_KEEP_ALIVE=5m` configured and verified; batch all `Qwen4` scoring/drafting before running `qwen3:8b` browser sessions.
- **Gatekeeper Rules:** Defense contractors, `12`/`16`-month co-ops, and explicit security-clearance/citizenship-locked JDs $\rightarrow$ `REJECTED`; `4`/`8`-month & `fit_score >= 70` $\rightarrow$ `READY_FOR_REVIEW`; `TERM_UNKNOWN` or non-rejected `< 70` $\rightarrow$ stays in `SCOUTED`.
- **Two-Tier Browser & Guardrails:** Managed visible Chromium (`headless=False`, `--remote-debugging-port=9222`, `--user-data-dir=./browser_profile`) with `asyncio.Lock` single-tab lock; Playwright disconnects CDP handle cleanly before `browser-use==1.0.9` attaches; Submit buttons blocked in code (controller + DOM layer); automatic ATS sign-in via Windows Credential Manager (`keyring`), pausing in `NEEDS_HUMAN_AUTH` **only** for Email OTP/MFA or CAPTCHA (never bypass); zero passwords in Tier 2 LLM prompts, SSE streams, logs, or git.
- **Self-Learning & Resumes:** Default to main verified single-column PDF in `./resumes/`; capture manual interventions on `Mark as Submitted` into SQLite `learned_answers`; on-demand `career-ops` tailored PDFs gated by `verify-cv-facts.mjs` with automatic static fallback on mismatch.
- **Portfolio Frontend:** React + Vite + TypeScript + Tailwind matching `ui-mockup-v3.html` — locked 4-color palette (`#3C1642` dominant Deep Plum, `#FFFFFF`/`#F4F8F8` White, `#086375` Deep Ocean Teal, `#1DD3B0` Vibrant Mint; zero `#AFFC41` or `#B2FF9E`; pure white `Company — Role` titles on plum) + built-in sanitized **Demo Mode**.

---

## Review Focus

1. **Malformed, tracking-wrapped, or JS-redirect aggregator URLs failing `HEAD` unwrapping** (Task 3: `test_unwrap_url_handles_redirect_chain_and_invalid_schemes`).
2. **Stale/closed Chromium `:9222` process or stuck `asyncio.Lock` across sequential runs** (Task 5: `test_browser_manager_recovers_dead_cdp_and_releases_lock_on_error`).
3. **Malformed, markdown-fenced, or missing-key `Qwen4` JSON outputs during Stage 2 gatekeeping** (Task 3: `test_gatekeeper_parses_fenced_json_and_defaults_unknown_term`).
4. **ATS password or personal PII leakage into Tier 2 `browser-use` prompts, SSE events, Demo Mode, or git** (Task 2 & Task 6: `test_tier2_context_excludes_credentials_and_sse_redacts_secrets`).
5. **Ambiguous Workday `bottom-navigation-next-button` (Next step vs. final Review Submit) & closed-tab fallback during `capture_user_interventions`** (Task 5: `test_workday_next_allowed_on_step_1_blocked_on_review_step` and `test_dom_readback_handles_closed_tab_gracefully`).

---

## File Structure Map

```text
c:\AI Auto Applier\
├── .gitignore                          # Excludes .env, *.db*, browser_profile/, profile.local.json, resumes/*.pdf (except .gitkeep), node_modules/, .venv/
├── README.md                           # Local setup & run instructions
├── ARCHITECTURE.md                     # Post-build 1-page overview, trade-offs, 2 real bug stories, 5-Q interview cheat sheet (Task 9)
├── resumes/                            # User's main single-column PDF + generated/verified outputs
├── career-ops/                         # Cloned career-ops-hq/career-ops engine + profile.yml, cv.md, portals.yml
├── backend/
│   ├── .python-version                 # "3.12"
│   ├── pyproject.toml                  # uv project (fastapi, uvicorn, sqlalchemy, alembic, apscheduler, playwright, browser-use==1.0.9, keyring, winotify, python-jobspy, httpx, pytest)
│   ├── .env.example                    # Local Ollama & CDP config template
│   ├── app/
│   │   ├── main.py                     # FastAPI app, lifespan (WAL init, APScheduler, Chromium cleanup), CORS
│   │   ├── config.py                   # Pydantic Settings (Ollama URL/models, keep-alive, fit threshold=70, CDP port)
│   │   ├── db/
│   │   │   ├── session.py              # SQLite engine with WAL + busy_timeout=5000
│   │   │   └── models.py               # Job, LearnedAnswer, DaemonState SQLAlchemy models & JobStatus enum
│   │   ├── services/
│   │   │   ├── profile_store.py        # profile.local.json loader/saver (gitignored) + Resume path resolver
│   │   │   ├── memory_store.py         # learned_answers CRUD & fuzzy/normalized lookup
│   │   │   ├── credential_store.py     # Windows Credential Manager (keyring) + .env fallback (never exposed to LLM/SSE)
│   │   │   ├── url_utils.py            # HTTP redirect unwrapper (with Playwright fallback) + tracking-param stripper
│   │   │   ├── ats_detector.py         # ATS classifier (workday, greenhouse, lever, ashby, amd_icims, tesla_custom, generic)
│   │   │   ├── llm_client.py           # Pure Ollama OpenAI-compatible client (localhost:11434/v1, zero cloud fallback)
│   │   │   ├── gatekeeper.py           # Two-stage dealbreaker filter + A-H rubric scoring + Answer Bank generator
│   │   │   ├── career_ops_bridge.py    # Node v24 subprocess bridge (scan.mjs, Qwen4 patch + generate-pdf.mjs + verify-cv-facts.mjs, one-way applications.md export)
│   │   │   ├── auto_apply/
│   │   │   │   ├── browser_manager.py  # Managed Chromium (:9222, persistent profile, asyncio.Lock, recovery)
│   │   │   │   ├── guardrails.py       # Shared Submit-button matcher & OTP/CAPTCHA detector
│   │   │   │   ├── tier1_playwright.py # Deterministic fast-filler (Workday wizard, Greenhouse, Lever, Ashby, AMD iCIMS, Tesla, auto-login, DOM readback)
│   │   │   │   ├── tier2_browser_use.py# browser-use==1.0.9 + qwen3:8b + code-enforced Submit controller blocker
│   │   │   │   └── orchestrator.py     # Tier 1 -> clean CDP disconnect -> Tier 2 coordinator + SSE bus + winotify toast
│   │   │   └── daemon/
│   │   │       ├── scout.py            # 45m±10m APScheduler scout (career-ops scan.mjs + ATS JSON feeds + opt-in JobSpy)
│   │   │       └── worker.py           # Qwen4-before-8B VRAM batcher + Live vs. AFK mode runner
│   │   └── api/
│   │       ├── jobs.py                 # /api/jobs, stage-url, generate-pdf, promote/reject
│   │       ├── auto_apply.py           # /api/auto-apply/{id}, resume, mark-submitted, SSE /events
│   │       ├── profile.py              # /api/profile, /api/learned-answers, /api/credentials (write-only status)
│   │       └── daemon.py               # /api/daemon/status, toggle, scan-now
│   └── tests/                          # Unit, fixture-HTML Playwright, guardrail, API, and local E2E verification tests
└── frontend/                           # React + Vite + TypeScript + Tailwind (Deep Plum #3C1642 editorial UI + Demo Mode)
```

---

### Task 1: Repo Bootstrap, Python 3.12 (`uv`), Ollama Env & `career-ops` Setup

**Files:**
- Create: `.gitignore`
- Create: `backend/.python-version`, `backend/pyproject.toml`, `backend/.env.example`, `backend/app/__init__.py`, `backend/app/config.py`
- Create: `resumes/.gitkeep`
- Setup: `career-ops/` (cloned `career-ops-hq/career-ops` with `config/profile.yml`, `cv.md`, `portals.yml`)
- Test: `backend/tests/test_config_and_env.py`

**Interfaces:**
- Produces: `Settings` (`backend/app/config.py` with `ollama_base_url: str`, `ollama_reasoning_model: str`, `ollama_agent_model: str`, `ollama_keep_alive: str`, `fit_score_threshold: int = 70`, `cdp_port: int = 9222`, `sqlite_path: Path`, `resumes_dir: Path`, `career_ops_dir: Path`).

- [ ] **Step 1: Initialize git and install `uv` + Python 3.12 if missing**

Run: `git init "c:\AI Auto Applier"; winget install --id=astral-sh.uv -e --accept-source-agreements --accept-package-agreements` (or verify `uv --version` if already on PATH), then set `OLLAMA_KEEP_ALIVE=5m` in Windows User env (`[Environment]::SetEnvironmentVariable('OLLAMA_KEEP_ALIVE', '5m', 'User')`).
Expected: `git status` succeeds, `uv --version` prints version, and `uv python install 3.12` succeeds.

- [ ] **Step 2: Write the failing test `backend/tests/test_config_and_env.py`**

```python
from app.config import Settings

def test_settings_enforce_local_ollama_and_threshold_70():
    s = Settings(_env_file=None)
    assert s.ollama_base_url.startswith("http://localhost:11434")
    assert s.fit_score_threshold == 70
    assert s.ollama_reasoning_model == "qwen4:35b-a3b"
    assert s.ollama_agent_model == "qwen3:8b"
    assert s.ollama_keep_alive == "5m"
    assert s.cdp_port == 9222
```

- [ ] **Step 3: Run test to verify it fails**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_config_and_env.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app'` or missing `pyproject.toml`).

- [ ] **Step 4: Create `.gitignore`, `backend/.python-version`, `backend/pyproject.toml`, `backend/.env.example`, and `backend/app/config.py`**

Create `.gitignore` ignoring `backend/.env`, `backend/*.db*`, `backend/app/data/profile.local.json`, `browser_profile/`, `resumes/*.pdf`, `career-ops/node_modules/`, `frontend/node_modules/`, `.venv/`. Create `backend/pyproject.toml` pinned to `requires-python = ">=3.12,<3.13"` with `fastapi`, `uvicorn[standard]`, `sqlalchemy`, `alembic`, `pydantic-settings`, `apscheduler`, `playwright`, `browser-use==1.0.9`, `langchain-openai`, `httpx`, `keyring`, `winotify`, `python-jobspy`, `pytest`, `pytest-asyncio`. Implement `Settings(BaseSettings)` in `backend/app/config.py` with validator rejecting non-loopback `ollama_base_url` unless explicitly local. Run `uv sync` and `uv run playwright install chromium`.

- [ ] **Step 5: Clone and seed `career-ops/`**

Run: `git clone https://github.com/career-ops-hq/career-ops.git "c:\AI Auto Applier\career-ops"; cd "c:\AI Auto Applier\career-ops"; npm install`
Populate `career-ops/config/profile.yml`, `career-ops/cv.md` (with candidate's STM32 Dual-A/B OTA Bootloader, Bare-Metal IMU Logger + Altium PCB Shield, stack, GitHub, Portfolio), and `career-ops/portals.yml` (NVIDIA, AMD, Rivian, Tesla, Synopsys, Celestica, Intel, Qualcomm, Apple, QNX). Add `career-ops/` to `.gitignore` or keep only config files tracked.

- [ ] **Step 6: Run test to verify it passes & commit**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_config_and_env.py -v`
Expected: PASS.
Commit: `git add .gitignore backend/.python-version backend/pyproject.toml backend/.env.example backend/app/__init__.py backend/app/config.py backend/tests/test_config_and_env.py resumes/.gitkeep; git commit -m "chore: bootstrap python 3.12 uv backend, config, and career-ops"`

---

### Task 2: SQLite (WAL) Database, State Machine, Profile Store, Intervention Memory & `keyring`

**Files:**
- Create: `backend/app/db/__init__.py`, `backend/app/db/session.py`, `backend/app/db/models.py`
- Create: `backend/app/services/profile_store.py`, `backend/app/services/memory_store.py`, `backend/app/services/credential_store.py`
- Create: `backend/app/data/profile.example.json`
- Test: `backend/tests/test_db_and_stores.py`

**Interfaces:**
- Consumes: `Settings` (`app/config.py`).
- Produces:
  - `JobStatus(str, Enum)`: `SCOUTED`, `REJECTED`, `READY_FOR_REVIEW`, `FILLING`, `NEEDS_HUMAN_AUTH`, `AWAITING_SUBMIT`, `SUBMITTED`, `SKIPPED`, `INTERVIEW`.
  - `Job`, `LearnedAnswer`, `DaemonState` ORM models + `init_db(db_path: Path) -> sessionmaker`.
  - `ProfileStore.load() -> CandidateProfile`, `ProfileStore.save(profile: CandidateProfile) -> None`, `ProfileStore.resolve_resume_path(preferred: str | None) -> Path`, `ProfileStore.to_llm_context() -> dict`.
  - `MemoryStore.record_answer(question_text: str, field_type: str, answer: str, ats_scope: str = "*") -> LearnedAnswer`, `MemoryStore.lookup_best(question_text: str, ats_scope: str) -> str | None`, `MemoryStore.list_all() -> list[LearnedAnswer]`, `MemoryStore.delete(answer_id: int) -> bool`.
  - `CredentialStore.set_credentials(scope: str, email: str, password: str) -> None`, `CredentialStore.get_credentials(scope: str) -> tuple[str, str] | None`, `CredentialStore.has_credentials(scope: str) -> bool`.

- [ ] **Step 1: Write the failing tests in `backend/tests/test_db_and_stores.py`**

Include tests verifying:
1. `test_sqlite_wal_and_job_state_machine`: `PRAGMA journal_mode` returns `"wal"`, concurrent read/write sessions do not lock, and invalid `JobStatus` transitions raise `ValueError`.
2. `test_profile_store_loads_compliance_and_resolves_single_resume`: saves/reloads citizenship, work auth, sponsorship, EEO fields into `profile.local.json`, and resolves default main PDF in `resumes/` while rejecting path traversal (`../`).
3. `test_memory_store_records_and_recalls_learned_answer`: recording `"Are you legally authorized to work in Canada?"` normalizes key and recalls `"Yes"` on punctuation/case variants.
4. `test_credential_store_isolates_secrets_from_llm_context`: (`Review Focus #4`) mocks/uses `keyring` backend to store `"secret-pass"`, confirms `get_credentials("nvidia.wd5.myworkdayjobs.com")` falls back to `"default"` scope when tenant override absent, and asserts `ProfileStore.to_llm_context()` never contains password fields.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_db_and_stores.py -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `db/session.py`, `db/models.py`, `profile_store.py`, `memory_store.py`, and `credential_store.py`**

Configure SQLAlchemy `connect` event listener setting `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON;`. Enforce explicit valid status transitions on `Job.transition_to(target: JobStatus)`. Implement `CredentialStore` using `keyring` (`service="careerops_auto_applier"`) with optional `ATS_DEFAULT_EMAIL`/`ATS_DEFAULT_PASSWORD` `.env` fallback, and ensure `ProfileStore.to_llm_context()` strips credentials completely.

- [ ] **Step 4: Run tests to verify they pass & commit**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_db_and_stores.py -v`
Expected: PASS (4 passed).
Commit: `git add backend/app/db backend/app/services/profile_store.py backend/app/services/memory_store.py backend/app/services/credential_store.py backend/app/data/profile.example.json backend/tests/test_db_and_stores.py; git commit -m "feat: add SQLite WAL models, compliance profile store, learned memory, and keyring store"`

---

### Task 3: URL Canonicalizer, ATS Detector, Pure Ollama Client & Two-Stage Gatekeeper

**Files:**
- Create: `backend/app/services/url_utils.py`, `backend/app/services/ats_detector.py`, `backend/app/services/llm_client.py`, `backend/app/services/gatekeeper.py`
- Test: `backend/tests/test_url_ats_and_gatekeeper.py`

**Interfaces:**
- Consumes: `Settings`, `ProfileStore`.
- Produces:
  - `unwrap_and_canonicalize(url: str, playwright_fallback: Callable[[str], Awaitable[str]] | None = None) -> str`
  - `detect_ats(url: str) -> ATSType` (`"workday" | "greenhouse" | "lever" | "ashby" | "amd_icims" | "tesla_custom" | "generic"`)
  - `OllamaClient.chat_json(prompt: str, system: str, model: str | None = None, schema_hint: str | None = None) -> dict`
  - `Gatekeeper.evaluate(job_title: str, company: str, jd_text: str) -> GatekeeperResult` (with `decision: Literal["REJECTED", "READY_FOR_REVIEW", "SCOUTED"]`, `term_months: Literal["4", "8", "12", "16", "unknown"]`, `term_unknown: bool`, `fit_score: int`, `career_ops_tier: int`, `reject_reason: str | None`, `rubric: list[dict]`, `matched_keywords: list[str]`, `missing_keywords: list[str]`, `drafted_answers: list[dict]`) and `Gatekeeper.refresh_answer_bank(profile: CandidateProfile) -> dict[str, str]`.

- [ ] **Step 1: Write the failing tests in `backend/tests/test_url_ats_and_gatekeeper.py`**

Include tests covering:
1. `test_unwrap_url_handles_redirect_chain_and_invalid_schemes`: (`Review Focus #1`) rejects non-`http(s)` schemes (`javascript:`, `file://`), strips `utm_*`/`gh_src`/`ref` params, follows HTTP `302` chains to `nvidia.wd5.myworkdayjobs.com`, and falls back to `playwright_fallback` when HTTP response is a JS-redirect stub.
2. `test_detect_ats_covers_workday_tenants_icims_tesla_and_standard_boards`: verifies `nvidia.wd5.myworkdayjobs.com`, `rivian.wd1.myworkdayjobs.com`, `careers.amd.com`, `tesla.com/careers/search/job/...`, `boards.greenhouse.io`, `jobs.lever.co`, `jobs.ashbyhq.com`, and unknown host -> `"generic"`.
3. `test_ollama_client_rejects_non_local_urls_and_uses_no_cloud_keys`: ensures `OllamaClient` raises `ValueError` if configured outside `localhost`/`127.0.0.1`.
4. `test_gatekeeper_stage1_rejects_defense_and_12_16_month_without_llm`: calls `evaluate()` with mocked LLM that would assert if invoked; verifies `L3Harris` and `"Firmware Co-op (16-Month)"` return `REJECTED` with 0 LLM calls.
5. `test_gatekeeper_parses_fenced_json_and_defaults_unknown_term`: (`Review Focus #3`) feeds mocked `Qwen4` fenced ` ```json ... ``` ` output with omitted `term_months` and confirms graceful parse into `SCOUTED` with `term_unknown=True`; tests `fit_score=74` + `term_months="4"` -> `READY_FOR_REVIEW`, `fit_score=65` + `term_months="4"` -> `SCOUTED`, and `clearance_or_citizenship_required=True` -> `REJECTED`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_url_ats_and_gatekeeper.py -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `url_utils.py`, `ats_detector.py`, `llm_client.py`, and `gatekeeper.py`**

Implement URL unwrapping (`httpx.AsyncClient(follow_redirects=True, timeout=8.0)` with scheme validation and optional Playwright fallback), ATS host/path classifier, local-only Ollama OpenAI-compatible client (`num_ctx=12288`, `keep_alive=settings.ollama_keep_alive`), and two-stage Gatekeeper (Stage 1 defense/12-16mo regex; Stage 2 `Qwen4` evaluation using `career-ops` A–H rubric criteria and strict Pydantic JSON validation with fenced-JSON stripping).

- [ ] **Step 4: Run tests to verify they pass & commit**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_url_ats_and_gatekeeper.py -v`
Expected: PASS (5 passed).
Commit: `git add backend/app/services/url_utils.py backend/app/services/ats_detector.py backend/app/services/llm_client.py backend/app/services/gatekeeper.py backend/tests/test_url_ats_and_gatekeeper.py; git commit -m "feat: add URL unwrapper, multi-tenant Workday ATS detector, local Ollama client, and two-stage gatekeeper"`

---

### Task 4: `career-ops` Subprocess Bridge (Scan, Tailored PDF + Fact Gate, Ledger Export)

**Files:**
- Create: `backend/app/services/career_ops_bridge.py`
- Test: `backend/tests/test_career_ops_bridge.py`

**Interfaces:**
- Consumes: `Settings`, `OllamaClient`, `ProfileStore`.
- Produces:
  - `CareerOpsBridge.run_scan() -> list[ScannedPosting]` (invokes `node scan.mjs` in `career-ops/`, parses output JSON/TSV).
  - `CareerOpsBridge.generate_tailored_pdf(job_id: str, company: str, jd_text: str) -> TailoredPdfResult` (returns `pdf_path: Path`, `used_fallback: bool`, `fact_check_passed: bool`, `diff_report: str | None`).
  - `CareerOpsBridge.export_applications_ledger(jobs: list[Job]) -> Path` (one-way write to `career-ops/applications.md`).

- [ ] **Step 1: Write the failing tests in `backend/tests/test_career_ops_bridge.py`**

Include tests verifying:
1. `test_generate_tailored_pdf_passes_fact_check_and_returns_tailored_path`: mocks `OllamaClient` reorder patch + `subprocess` `generate-pdf.mjs` & `verify-cv-facts.mjs` (exit 0) -> returns tailored PDF path with `used_fallback=False`, `fact_check_passed=True`.
2. `test_generate_tailored_pdf_falls_back_to_static_when_verify_facts_fails`: when `verify-cv-facts.mjs` exits non-zero with `"Unverified metric: 99% speedup"`, asserts `fact_check_passed=False`, `used_fallback=True`, `pdf_path` equals `ProfileStore.resolve_resume_path(None)`, and `diff_report` contains the flagged error.
3. `test_export_applications_ledger_writes_deterministic_markdown_table`: writes `SUBMITTED`/`INTERVIEW`/`SKIPPED` jobs to a temp `applications.md` without crashing on special markdown characters (`|`).

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_career_ops_bridge.py -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Inspect `career-ops/scan.mjs`, `generate-pdf.mjs`, and `verify-cv-facts.mjs` CLI args and implement `career_ops_bridge.py`**

Read the exact CLI flags/IO of those 3 scripts in `career-ops/` first so subprocess arguments and paths match `career-ops` verbatim. Implement `CareerOpsBridge` enforcing the `Qwen4` reorder-only patch prompt, running `node` via `asyncio.create_subprocess_exec` with timeout, validating via `verify-cv-facts.mjs`, and falling back to the verified static PDF on any failure.

- [ ] **Step 4: Run tests to verify they pass & commit**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_career_ops_bridge.py -v`
Expected: PASS (3 passed).
Commit: `git add backend/app/services/career_ops_bridge.py backend/tests/test_career_ops_bridge.py; git commit -m "feat: add career-ops Node bridge for scanning, fact-checked PDF generation, and ledger export"`

---

### Task 5: Managed Chromium (`:9222`), Code Guardrails & Tier 1 Playwright Fast-Filler

**Files:**
- Create: `backend/app/services/auto_apply/__init__.py`, `backend/app/services/auto_apply/browser_manager.py`, `backend/app/services/auto_apply/guardrails.py`, `backend/app/services/auto_apply/tier1_playwright.py`
- Create: `backend/tests/fixtures/` (`workday_mock.html`, `greenhouse_mock.html`, `icims_mock.html`, `otp_gate_mock.html`)
- Test: `backend/tests/test_tier1_and_guardrails.py`

**Interfaces:**
- Consumes: `Settings`, `ATSType`, `ProfileStore`, `MemoryStore`, `CredentialStore`.
- Produces:
  - `BrowserManager.acquire_session() -> AsyncContextManager[str]` (ensures single Chromium subprocess on `--remote-debugging-port=9222` with `--user-data-dir=./browser_profile`, acquires `asyncio.Lock`, restarts Chromium if `/json/version` unreachable, returns `cdp_url`).
  - `is_submit_control(label: str, automation_id: str | None = None, step_name: str | None = None) -> bool` & `detect_otp_or_captcha(page: Page) -> str | None` (`"otp" | "captcha" | None`).
  - `Tier1Result` (`filled_count: int`, `remaining_fields: list[dict]`, `reached_review_step: bool`, `auth_pause_reason: str | None`, `elapsed_ms: int`).
  - `Tier1PlaywrightFiller.fill(cdp_url: str, job_url: str, ats_type: ATSType, resume_path: Path, profile: CandidateProfile, tenant_host: str) -> Tier1Result` (always calls `await browser.close()` on the Playwright CDP client handle in `finally:` so Chromium stays open for Tier 2).
  - `capture_user_interventions(cdp_url: str, job_url_prefix: str, memory_store: MemoryStore, ats_scope: str) -> list[LearnedAnswer]` (reads visible form labels/values from the matching Chromium tab before closing/advancing on `Mark as Submitted`, gracefully returning `[]` if tab was closed).

- [ ] **Step 1: Write local HTML fixtures and failing tests in `backend/tests/test_tier1_and_guardrails.py`**

Create realistic local HTML fixtures (`workday_mock.html` with `data-automation-id` multi-step wizard + Review step, `greenhouse_mock.html`, `icims_mock.html` with `#icims_content_iframe`, `otp_gate_mock.html`). Write tests:
1. `test_browser_manager_recovers_dead_cdp_and_releases_lock_on_error`: (`Review Focus #2`) verifies lock release on exception and Chromium relaunch when CDP check fails.
2. `test_tier1_greenhouse_fills_fields_and_uploads_pdf_under_3s`: runs Playwright against `greenhouse_mock.html`, checks filled values, uploaded filename, `elapsed_ms < 3000`, and verifies Chromium remains alive after Playwright CDP disconnect.
3. `test_workday_next_allowed_on_step_1_blocked_on_review_step`: (`Review Focus #5`) verifies `bottom-navigation-next-button` advances `My Information -> Review` and hard-blocks (`reached_review_step=True`, does not click Submit) on the `Review` step.
4. `test_tier1_auto_signs_in_with_keyring_and_pauses_only_on_otp_or_captcha`: verifies Sign-In form fills automatically from `CredentialStore`, while `otp_gate_mock.html` returns `auth_pause_reason="otp"` cleanly without bypassing.
5. `test_dom_readback_handles_closed_tab_gracefully`: (`Review Focus #5`) captures newly typed compliance/screening answers into `MemoryStore` when tab is open, and returns `[]` without raising when tab is already closed.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_tier1_and_guardrails.py -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `browser_manager.py`, `guardrails.py`, and `tier1_playwright.py`**

Launch Chromium via `subprocess.Popen` using Playwright's downloaded Chromium executable (`--remote-debugging-port=9222`, `--user-data-dir=...`, `--no-first-run`) rather than `launch_persistent_context` so CDP port `9222` is guaranteed open. Implement Workday `data-automation-id` step handler, Greenhouse/Lever/Ashby/AMD iCIMS (`frame_locator("#icims_content_iframe")`), Tesla handlers, compliance + `MemoryStore` matching, credential auto-login, OTP/CAPTCHA detection, and `capture_user_interventions`.

- [ ] **Step 4: Run tests to verify they pass & commit**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_tier1_and_guardrails.py -v`
Expected: PASS (5 passed).
Commit: `git add backend/app/services/auto_apply backend/tests/fixtures backend/tests/test_tier1_and_guardrails.py; git commit -m "feat: add managed Chromium CDP lifecycle, Submit guardrails, and Tier 1 Playwright fast-filler"`

---

### Task 6: Tier 2 `browser-use==1.0.9` Fallback, Orchestrator, SSE Event Bus & Windows Toast

**Files:**
- Create: `backend/app/services/auto_apply/tier2_browser_use.py`, `backend/app/services/auto_apply/orchestrator.py`
- Test: `backend/tests/test_tier2_and_orchestrator.py`

**Interfaces:**
- Consumes: `Settings`, `BrowserManager`, `Tier1PlaywrightFiller`, `is_submit_control`, `ProfileStore`, `MemoryStore`, `ProfileStore.to_llm_context()`.
- Produces:
  - `SubmitGuardrailTriggered(Exception)`
  - `Tier2BrowserUseRunner.run(cdp_url: str, remaining_fields: list[dict], profile_context: dict, learned_answers: dict[str, str], drafted_answers: list[dict]) -> Tier2Result`
  - `AutoApplyOrchestrator.run_job(job_id: int, db_session_factory: sessionmaker) -> JobStatus`
  - `AutoApplyOrchestrator.subscribe_events() -> AsyncIterator[dict]` (SSE event stream).

- [ ] **Step 1: Write the failing tests in `backend/tests/test_tier2_and_orchestrator.py`**

Include tests verifying:
1. `test_tier2_skipped_when_tier1_reaches_review_with_zero_remaining_fields`: orchestrator sets `AWAITING_SUBMIT`, emits SSE steps, fires toast, and invokes Tier 2 `0` times.
2. `test_tier2_controller_blocks_submit_click_and_raises_guardrail`: tests the custom `browser-use` controller/DOM guard against a mocked page button labeled `"Submit Application"` -> blocks click and transitions job to `AWAITING_SUBMIT`.
3. `test_tier2_context_excludes_credentials_and_sse_redacts_secrets`: (`Review Focus #4`) inspects prompt string passed to `Agent(...)` and all emitted SSE payloads to assert zero ATS password/credential strings appear.
4. `test_orchestrator_halts_in_needs_human_auth_and_resumes_after_signin`: when Tier 1 returns `auth_pause_reason="otp"`, transitions job to `NEEDS_HUMAN_AUTH` and sends toast; calling resume transitions back to `FILLING` and completes Tier 1 -> Tier 2.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_tier2_and_orchestrator.py -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `tier2_browser_use.py` and `orchestrator.py`**

Verify exact `browser-use==1.0.9` imports (`Agent`, `Browser`, `BrowserConfig`, `Controller`, `ChatOpenAI`) via `.venv` inspection before finalizing. Register a custom `Controller` wrapper / pre-click hook that inspects target element text/aria-label/`data-automation-id`/`type="submit"` via `is_submit_control(...)` and raises `SubmitGuardrailTriggered` before any click occurs. Configure `use_vision=False`, `max_actions_per_step=5`, `temperature=0.0`, and `http://localhost:11434/v1`. Wrap `winotify.Notification` in a safe helper (no crash if Windows toast service unavailable in headless test runner).

- [ ] **Step 4: Run tests to verify they pass & commit**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_tier2_and_orchestrator.py -v`
Expected: PASS (4 passed).
Commit: `git add backend/app/services/auto_apply/tier2_browser_use.py backend/app/services/auto_apply/orchestrator.py backend/tests/test_tier2_and_orchestrator.py; git commit -m "feat: add browser-use Tier 2 fallback with code-enforced Submit blocker and SSE orchestrator"`

---

### Task 7: APScheduler Autopilot Daemon (VRAM-Batched) & FastAPI REST/SSE API

**Files:**
- Create: `backend/app/services/daemon/__init__.py`, `backend/app/services/daemon/scout.py`, `backend/app/services/daemon/worker.py`
- Create: `backend/app/api/__init__.py`, `backend/app/api/jobs.py`, `backend/app/api/auto_apply.py`, `backend/app/api/profile.py`, `backend/app/api/daemon.py`
- Create: `backend/app/main.py`
- Test: `backend/tests/test_daemon_and_api.py`

**Interfaces:**
- Consumes: `CareerOpsBridge`, `Gatekeeper`, `AutoApplyOrchestrator`, `url_utils`, `ats_detector`, `ProfileStore`, `MemoryStore`, `CredentialStore`.
- Produces:
  - `ScoutService.run_cycle(enable_jobspy: bool = False) -> ScoutSummary` (45m ±10m jitter in APScheduler; polls `career-ops/scan.mjs`, Greenhouse/Lever/Ashby JSON endpoints, and opt-in `JobSpy`; deduplicates unwrapped URLs).
  - `AutopilotWorker.run_batch_and_dispatch() -> None` (completes all `Qwen4` scoring/Answer-Bank batching *before* invoking any Tier 2 `qwen3:8b` Live-Mode auto-fill; never auto-opens tabs in AFK mode).
  - FastAPI endpoints: `/api/jobs`, `/api/jobs/stage-url`, `/api/jobs/{id}`, `/api/jobs/{id}/generate-pdf`, `/api/auto-apply/{id}`, `/api/auto-apply/{id}/resume`, `/api/auto-apply/{id}/mark-submitted`, `/api/auto-apply/events` (SSE), `/api/profile`, `/api/learned-answers`, `/api/credentials`, `/api/daemon/status`, `/api/daemon/toggle`, `/api/daemon/scan-now`.

- [ ] **Step 1: Write the failing tests in `backend/tests/test_daemon_and_api.py`**

Using FastAPI `TestClient`, verify:
1. `test_stage_url_canonicalizes_deduplicates_and_runs_gatekeeper`: posting a Greenhouse/Workday URL stages it (or returns existing job on duplicate tracking URL).
2. `test_vram_batch_order_finishes_all_qwen4_scoring_before_browser_fill`: mocks `Gatekeeper.evaluate` and `AutoApplyOrchestrator.run_job` with a call log across 3 scouted jobs; asserts all 3 `Qwen4` evaluations finish before the first browser fill starts, and AFK mode dispatches `0` browser fills.
3. `test_mark_submitted_triggers_dom_readback_and_one_way_ledger_export`: verifies `SUBMITTED` status transition persists learned answers and updates `career-ops/applications.md`.
4. `test_credentials_endpoint_never_returns_stored_passwords`: `PUT /api/credentials` stores password via `keyring`, `GET /api/credentials` returns only `{ "scope": "...", "configured": True, "email": "..." }`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_daemon_and_api.py -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `scout.py`, `worker.py`, `api/*.py`, and `main.py`**

Wire APScheduler (`AsyncIOScheduler`) inside FastAPI `lifespan`, enforcing 45-minute interval with `jitter=600` (±10 min), SQLite WAL initialization, CORS for `http://localhost:3000`, and `jobspy_enabled` toggle persisted in `DaemonState`.

- [ ] **Step 4: Run tests to verify they pass & commit**

Run: `cd "c:\AI Auto Applier\backend"; uv run pytest tests/test_daemon_and_api.py -v`
Expected: PASS (4 passed).
Commit: `git add backend/app/services/daemon backend/app/api backend/app/main.py backend/tests/test_daemon_and_api.py; git commit -m "feat: add APScheduler VRAM-batched autopilot daemon and FastAPI REST/SSE endpoints"`

---

### Task 8: Portfolio React + Vite + Tailwind Frontend (Locked Deep Plum UI + Demo Mode)

**Files:**
- Create: `frontend/package.json`, `frontend/vite.config.ts`, `frontend/index.html`, `frontend/src/index.css`, `frontend/src/main.tsx`, `frontend/src/App.tsx`
- Create: `frontend/src/types.ts`, `frontend/src/api/client.ts`, `frontend/src/data/demoData.ts`
- Create: `frontend/src/components/Sidebar.tsx`, `frontend/src/components/TopBar.tsx`, `frontend/src/components/QuickLinkComposer.tsx`, `frontend/src/components/ReviewQueueView.tsx`, `frontend/src/components/LiveCdpStage.tsx`, `frontend/src/components/KanbanView.tsx`, `frontend/src/components/ScoutRulesView.tsx`, `frontend/src/components/ProfileMemoryModal.tsx`
- Test: `frontend/src/__tests__/app.test.tsx` (Vitest + React Testing Library)

**Interfaces:**
- Consumes: Backend REST & SSE `/api/*` endpoints (Task 7), falling back cleanly to `demoData.ts` when `demoMode` is toggled ON or backend is unreachable (for static portfolio hosting).
- Produces: Complete 3-view editorial UI on `http://localhost:3000` matching `ui-mockup-v3.html`.

- [ ] **Step 1: Scaffold Vite React TypeScript + Tailwind + Vitest and write failing UI tests (`frontend/src/__tests__/app.test.tsx`)**

Write tests verifying:
1. Switching between `[01] Review Queue`, `[02] Pipeline Kanban`, and `[03] Scout & Rules` renders each view cleanly.
2. In Demo Mode, submitting a Workday URL in `QuickLinkComposer` stages a job, clicking `RUN AUTO-FILL ->` steps through `Tier 1 -> CDP -> Guardrail`, and `MARK SUBMITTED` moves it to `Submitted` on Kanban.
3. `ProfileMemoryModal` opens to manage PII/compliance fields, `keyring` credential status, and memorized `learned_answers`.
4. Color & contrast invariant check: `#AFFC41` and `#B2FF9E` do not exist in `frontend/src/`, and `Company — Role` heading uses pure white (`text-white`) on Deep Plum (`#3C1642`).

- [ ] **Step 2: Run frontend tests to verify they fail**

Run: `cd "c:\AI Auto Applier\frontend"; npm test -- --run`
Expected: FAIL (missing components).

- [ ] **Step 3: Implement the locked `ui-mockup-v3.html` design system and components**

Use the exact locked palette (`#3C1642` dominant Deep Plum textured sidebar/header/composer bar/selected queue rows/stage backdrop, `#FFFFFF` & `#F4F8F8` surfaces with `1px #DCE6E8` hairlines, `#086375` Deep Ocean Teal active nav & GPU widget, `#1DD3B0` Vibrant Mint micro-eyebrows/dots/bars/guardrail tags; **pure white `Company — Role` headings on plum**; zero `#AFFC41`/`#B2FF9E`). Connect live SSE `/api/auto-apply/events` in Live mode and replay deterministic trace in Demo Mode.

- [ ] **Step 4: Run tests & production build to verify they pass & commit**

Run: `cd "c:\AI Auto Applier\frontend"; npm test -- --run; npm run build`
Expected: All Vitest tests PASS and `npm run build` outputs clean `dist/` bundle with zero TypeScript errors.
Commit: `git add frontend; git commit -m "feat: build Deep Plum editorial React/Vite portfolio UI with live SSE and Demo Mode"`

---

### Task 9: End-to-End Local Verification Suite & Post-Build `ARCHITECTURE.md`

**Files:**
- Create: `README.md`, `ARCHITECTURE.md`
- Create: `backend/tests/test_e2e_verification.py`

**Interfaces:**
- Consumes: All backend services (`Task 1–7`) and built frontend (`Task 8`).
- Produces: Executable local verification suite + portfolio-ready `ARCHITECTURE.md`.

- [ ] **Step 1: Write local E2E verification script/tests (`backend/tests/test_e2e_verification.py`)**

Tests gated cleanly so unit/offline CI checks run fast, and `@pytest.mark.live_local` checks verify live Ollama (`http://localhost:11434`, `qwen4:35b-a3b` & `qwen3:8b`, `OLLAMA_KEEP_ALIVE=5m` VRAM check via `nvidia-smi` / `ollama ps`) and live Chromium CDP against local fixture server (`< 3s` Tier 1 fill + Tier 2 `browser-use` answer + code Submit blocker halt).

- [ ] **Step 2: Run full backend + frontend verification**

Run:
1. `cd "c:\AI Auto Applier\backend"; uv run pytest -v` (all unit & fixture-integration tests pass).
2. `cd "c:\AI Auto Applier\backend"; uv run pytest -m live_local -v -s` (with local Ollama running — confirm zero cloud calls, real `qwen4:35b-a3b` Gatekeeper JSON, real `qwen3:8b` Tier 2 fill on local fixture, Submit button untouched).
3. `cd "c:\AI Auto Applier\frontend"; npm test -- --run; npm run build` (pass).

- [ ] **Step 3: Write `README.md` and post-build `ARCHITECTURE.md`**

`ARCHITECTURE.md` must document:
1. 1-page system overview & data flow mapped to **actual verified file paths** in the repo.
2. Key engineering trade-offs (Tier 1 vs. Tier 2 latency/cost, Pure Ollama 16 GB VRAM batching & `5m` keep-alive, `career-ops` + Answer Bank vs. fine-tuning, AFK pre-staging vs. Live mode).
3. Two **real** `Problem -> Root Cause -> Fix` bug stories encountered and resolved during Tasks 1–9 (recorded directly from actual build/test logs — never invented).
4. 5 likely technical interview questions + crisp, owner-level answers citing measured timings from Step 2.

- [ ] **Step 4: Final verification & commit**

Confirm working tree is clean of secrets (`git status`, verify no `.env`, `profile.local.json`, or `*.db` tracked).
Commit: `git add README.md ARCHITECTURE.md backend/tests/test_e2e_verification.py; git commit -m "docs: add E2E verification suite, README, and post-build ARCHITECTURE.md"`
